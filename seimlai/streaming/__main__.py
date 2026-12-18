"""Replay a local SeiMLAI waveform archive."""

import argparse
import fcntl
import heapq
import itertools
import json
import math
import multiprocessing
import shutil
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import yaml
from obspy import UTCDateTime

from seimlai.context import STREAMING_DEFAULTS, build_context, load_config
from seimlai.hypodd import HYPODD_CONFIGURATION_DIR, HYPODD_INCLUDE_NAME, PH2DT_INCLUDE_NAME
from seimlai.hypoellipse_check import HYPOELLIPSE_CONFIGURATION_DIR, MODEL_NAME, PARAMETERS_NAME
from seimlai.streaming.science import Picker, association_worker_directory, locate_gamma, locate_hypoellipse
from seimlai.streaming.source import ArchiveReplay
from seimlai.streaming.live import FdsnLive
from seimlai.streaming.relocation import RelocationQueue
from seimlai.streaming.state import SessionState


def parse_args(argv=None, mode="replay"):
    realtime = mode == "realtime"
    parser = argparse.ArgumentParser(description="Poll station waveforms and locate events continuously." if realtime else __doc__)
    parser.add_argument("--config", type=Path, default=Path("user_configuration/config.yaml"))
    parser.add_argument("--session", type=Path, help="Session output directory")
    parser.add_argument("--resume", action="store_true", help="Resume the specified session")
    parser.add_argument("--start", required=not realtime, help="Start of evaluation, UTC")
    parser.add_argument("--end", required=not realtime, help="End of evaluation (exclusive), UTC")
    parser.add_argument("--warmup-seconds", type=int, default=300)
    if realtime:
        parser.add_argument("--fdsn", default="https://webservices.ingv.it", help="Base URL of the FDSN provider")
        parser.add_argument("--inventory", type=Path, help="Use a local StationXML inventory")
        parser.add_argument("--acquisition-lag-seconds", type=int, default=120,
                            help="Initial holdback for the provider's delivery lag")
        parser.set_defaults(archive=None, profile=None, speed=1)
    else:
        parser.add_argument("--archive", type=Path, help="Directory holding waveforms/ and inventory/")
        parser.add_argument("--speed", type=float, default=1, help="Replay rate, or 0 for an unpaced run")
        parser.add_argument("--profile", choices=("ideal", "disrupted"), default="ideal")
        parser.set_defaults(acquisition_lag_seconds=0)
    parser.add_argument("--cpu", action="store_true", help="Run the same picker on CPU for verification")
    parser.add_argument("--no-amplitudes", action="store_true", help="Use arrival times only in GaMMA")
    parser.add_argument("--gamma-only", action="store_true", help="Stop at preliminary GaMMA locations")
    parser.add_argument("--hypodd", action="store_true", help="Relocate eligible absolute event clusters with HypoDD")
    args = parser.parse_args(argv)
    args.mode = mode
    if not math.isfinite(args.speed) or args.speed < 0 or args.warmup_seconds < 0:
        parser.error("Replay speed and warmup must be non-negative.")
    if args.resume and args.session is None:
        parser.error("--resume requires --session.")
    if args.acquisition_lag_seconds < 0:
        parser.error("Acquisition lag must be non-negative.")
    if args.hypodd and args.gamma_only:
        parser.error("--hypodd requires HypoEllipse output.")
    if realtime and args.resume and args.session and (args.session / "manifest.yaml").is_file():
        old = yaml.safe_load((args.session / "manifest.yaml").read_text())
        args.start = args.start if args.start is not None else old["start"]
        args.end = args.end if args.end is not None else old["end"]
    try:
        start = float(UTCDateTime(args.start)) if args.start is not None else float(int(time.time()))
        end = float(UTCDateTime(args.end)) if args.end is not None else None
    except (ValueError, TypeError) as exc:
        parser.error(f"Invalid UTC replay interval: {exc}")
    if not start.is_integer() or end is not None and (start >= end or not end.is_integer()):
        parser.error("Use an increasing interval with whole-second UTC endpoints.")
    args.start, args.end = int(start), int(end) if end is not None else None
    return args


def model_fingerprint(model):
    digest = sha256()
    for key, tensor in model.state_dict().items():
        digest.update(key.encode())
        digest.update(tensor.detach().cpu().contiguous().numpy().tobytes())
    return digest.hexdigest()


def save_manifest(args, ctx, source, settings, picker, directory):
    config = load_config(ctx.config_path)
    config["streaming"] = settings
    config["gamma"]["use_amplitude"] = picker.use_amplitude
    hypo_config = ctx.config_path.parent / "hypoellipse"
    if not hypo_config.is_dir():
        hypo_config = HYPOELLIPSE_CONFIGURATION_DIR
    hypo_files = () if args.gamma_only else tuple(hypo_config / name for name in (MODEL_NAME, PARAMETERS_NAME))
    hypodd_config = ctx.config_path.parent / "hypodd"
    if not hypodd_config.is_dir():
        hypodd_config = HYPODD_CONFIGURATION_DIR
    hypodd_files = tuple(hypodd_config / name for name in (PH2DT_INCLUDE_NAME, HYPODD_INCLUDE_NAME, "Dockerfile"))
    installed = ("seisbench", "torch", "obspy", "GMMA")
    code = sha256()
    for path in sorted(Path(__file__).resolve().parents[1].rglob("*.py")):
        code.update(path.read_bytes())
    manifest = {
        "mode": args.mode, "source": str(source.path), "source_fingerprint": source.fingerprint(),
        "start": args.start, "end": args.end, "speed": args.speed, "profile": args.profile,
        "warmup_seconds": args.warmup_seconds, "picking_window_seconds": picker.duration,
        "acquisition_lag_seconds": args.acquisition_lag_seconds,
        "gamma_only": args.gamma_only, "hypodd": args.hypodd, "picker_device": ctx.device[0].type,
        "configuration": config, "packages": {name: version(name) for name in installed},
        "code_sha256": code.hexdigest(), "picker_weights_sha256": model_fingerprint(picker.model),
        "hypoellipse_files": {path.name: sha256(path.read_bytes()).hexdigest() for path in hypo_files},
        "hypodd_files": {path.name: sha256(path.read_bytes()).hexdigest() for path in hypodd_files},
    }
    manifest_path = directory / "manifest.yaml"
    settings_path = directory / "settings" / "config.yaml"
    if manifest_path.exists():
        if not args.resume:
            raise ValueError(f"{directory} already contains a session. Use --resume to reopen it.")
        if yaml.safe_load(manifest_path.read_text()) != manifest:
            raise ValueError("The replay parameters, config, code, model, or input files differ from the session manifest.")
    else:
        if args.resume:
            raise ValueError(f"No session manifest in {directory}.")
        runtime = settings_path.parent / "hypoellipse"
        runtime.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(yaml.safe_dump(config, sort_keys=False))
        for path in hypo_files:
            shutil.copyfile(path, runtime / path.name)
        runtime = settings_path.parent / "hypodd"
        runtime.mkdir(exist_ok=True)
        for path in hypodd_files:
            shutil.copyfile(path, runtime / path.name)
        temporary = manifest_path.with_suffix(".tmp")
        temporary.write_text(yaml.safe_dump(manifest, sort_keys=False))
        temporary.replace(manifest_path)
    return replace(ctx, config_path=settings_path)


def deadlines(start, end, duration, warmup, settings, delays):
    step = settings["picking_step_seconds"]
    interval = settings["association_interval_seconds"]
    end_of_windows = end + math.ceil(duration / 2) + step
    first_window = start - warmup + duration
    first_tick = start - (warmup // interval) * interval
    last_tick = end_of_windows + max(delays) + interval
    windows = [window_deadlines(first_window, end_of_windows, step, delay) for delay in delays]
    return heapq.merge(*windows, ((tick, 1, tick, 0) for tick in range(first_tick, last_tick + 1, interval)))


def window_deadlines(start, end, step, delay):
    for window in range(start, end + 1, step):
        yield window + delay, 0, window, delay


def live_deadlines(start, end, duration, warmup, settings, delays, lag, minimum):
    step = settings["picking_step_seconds"]
    interval = settings["association_interval_seconds"]
    first_window = start - warmup + duration
    first_tick = start - (warmup // interval) * interval
    first_window += max(0, math.ceil((minimum - first_window) / step)) * step
    first_tick += max(0, math.ceil((minimum - first_tick) / interval)) * interval
    tail = None if end is None else end + math.ceil(duration / 2) + step

    def windows(delay):
        series = itertools.count(first_window, step) if tail is None else range(first_window, tail + 1, step)
        return ((window + lag + delay, 0, window, delay) for window in series)

    tick_series = (itertools.count(first_tick, interval) if tail is None
                   else range(first_tick, tail + max(delays) + interval + 1, interval))
    ticks = ((tick + lag, 1, tick, 0) for tick in tick_series)
    return heapq.merge(*(windows(delay) for delay in delays), ticks)


def run_replay(args, ctx, source, picker, settings, directory, state):
    from seimlai.association import association_projection

    projection, gamma_config = association_projection(ctx, use_config_bounds=True)
    gamma_config["use_amplitude"] = picker.use_amplitude
    lookback = settings["association_lookback_seconds"]
    live = args.mode == "realtime"
    if live:
        late = settings["late_data_seconds"]
        step = settings["picking_step_seconds"]
        delays = {delay: list(source.groups) for delay in sorted({0, min(step, late), late})}
        retain = args.acquisition_lag_seconds + late + picker.duration + args.warmup_seconds + step
        source.start_polling(retain, step, args.warmup_seconds, args.acquisition_lag_seconds)
        source.first_poll.wait(timeout=12)
        source.check()
        minimum = int(time.time()) - retain + picker.duration
        schedule = live_deadlines(args.start, args.end, picker.duration, args.warmup_seconds, settings,
                                  delays, args.acquisition_lag_seconds, minimum)
    else:
        delays = {delay: sites for delay, sites in source.delivery_groups().items()
                  if delay <= settings["late_data_seconds"]}
        schedule = deadlines(args.start, args.end, picker.duration, args.warmup_seconds, settings, delays)
    if not delays:
        raise ValueError("No sites are available within the configured late-data horizon.")
    hypo_min = None if args.gamma_only else (int(ctx.raw.hypoellipse["h71_min_p"]), int(ctx.raw.hypoellipse["h71_min_s"]))
    first = state.last_progress()
    clock_epoch = args.start - args.warmup_seconds if first is None else first
    wall_epoch = time.monotonic()
    state.recover_jobs(retry_failures=args.resume)
    running = None
    docker_ready = None
    docker_retry_at = -math.inf
    output = directory / "catalog.csv"
    state.export_catalog(output, args.start, args.end)

    def publication(tick):
        if live:
            return time.time()
        if args.speed == 1:
            return max(tick, clock_epoch + time.monotonic() - wall_epoch)
        return tick

    with (
        ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                            initializer=association_worker_directory, initargs=(directory,)) as associator,
        ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as localizer,
        ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as relocator,
    ):
        relocation = RelocationQueue(relocator, ctx, directory, state, retry_failed=args.resume) if args.hypodd else None
        relocation_due = -math.inf

        def service_relocation(tick, *, final=False):
            nonlocal relocation_due
            if relocation is None:
                return False
            if relocation.collect(publication(tick)):
                state.export_catalog(output, args.start, args.end)
            if final or tick >= relocation_due:
                relocation_due = tick + 120
                return relocation.queue(math.inf if final else tick - lookback)
            return relocation.running is not None

        def service_jobs(tick):
            nonlocal running, docker_ready, docker_retry_at
            if running is not None:
                job, future, started = running
                if not future.done():
                    return
                try:
                    result, elapsed = future.result()
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
                    print(f"HypoEllipse event {job['event_id']}/{job['revision']}: {exc}", flush=True)
                    result = {"error": str(exc)}
                    elapsed = time.monotonic() - started
                status = "failed" if "error" in result else "done"
                if status == "done" and not all(
                    0 <= result[key] <= ctx.raw.dd[limit]
                    for key, limit in (("rms", "max_rms"), ("gap", "max_gap"))
                ):
                    status = "quality_rejected"
                published = publication(tick)
                state.finish_job(job, status, result, published, elapsed)
                state.export_catalog(output, args.start, args.end)
                running = None
            if hypo_min is None or tick < docker_retry_at:
                return
            if not docker_ready:
                pending = state.db.execute("SELECT 1 FROM hypoellipse_jobs WHERE status = 'pending' LIMIT 1").fetchone()
                if pending is None:
                    return
                image = ctx.raw.hypoellipse_check["docker_image"]
                try:
                    probe = subprocess.run(["docker", "image", "inspect", image], capture_output=True,
                                           text=True, timeout=5, check=False)
                    docker_ready = probe.returncode == 0
                    error = probe.stderr.strip()
                except (OSError, subprocess.SubprocessError) as exc:
                    docker_ready = False
                    error = str(exc)
                if not docker_ready:
                    print(f"HypoEllipse jobs are pending: Docker image {image} is unavailable. {error}", file=sys.stderr)
                    docker_retry_at = tick + 120
                    return
            job = state.claim_job()
            if job is not None:
                event = json.loads(job["data"])
                target = directory / "hypoellipse" / f"EVT-{job['event_id']:06d}" / f"r{job['revision']:02d}"
                future = localizer.submit(locate_hypoellipse, ctx, target, event["origin"], state.observations(event))
                running = job, future, time.monotonic()

        last_due = clock_epoch
        for due, is_tick, timestamp, delay in schedule:
            if live:
                source.check()
            last_due = due
            done = state.tick_done(timestamp) if is_tick else state.window_done(timestamp, delay)
            if done:
                continue
            while args.speed:
                remaining = due - time.time() if live else (due - clock_epoch) / args.speed - (time.monotonic() - wall_epoch)
                if remaining <= 0:
                    break
                service_jobs(min(due, int(time.time())) if live else due)
                service_relocation(timestamp)
                if live:
                    source.check()
                time.sleep(min(remaining, 0.1))
            if is_tick:
                picks = state.picks_between(timestamp - lookback, timestamp)
                started = time.monotonic()
                events = associator.submit(locate_gamma, picks, projection, gamma_config).result() if picks else []
                state.record_tick(timestamp, picks, events, lookback, hypo_min,
                                  time.monotonic() - started, publication(timestamp))
                if events:
                    print(f"{UTCDateTime(timestamp)}  GaMMA: {len(picks)} picks, {len(events)} candidates", flush=True)
                    state.export_catalog(output, args.start, args.end)
            else:
                started = time.monotonic()
                sites = delays[delay]
                if live:
                    covered = state.covered_sites(timestamp)
                    sites = [site for site in sites if site not in covered]
                picks = picker(timestamp, sites) if sites else []
                state.record_window(timestamp, delay, picks, time.monotonic() - started,
                                    picker.usable_sites if live and sites else ())
            service_jobs(due)
            if is_tick:
                service_relocation(timestamp)
        service_jobs(last_due)
        while running:
            time.sleep(0.1)
            service_jobs(last_due)
        while service_relocation(last_due, final=True):
            time.sleep(0.1)

    failures = state.db.execute("""
        SELECT COUNT(*) FROM hypoellipse_jobs AS j JOIN events AS e USING (event_id, revision)
        WHERE e.active AND j.status IN ('failed', 'pending', 'running')
    """).fetchone()[0]
    print(f"{args.mode.capitalize()} catalog: {output}", flush=True)
    if failures:
        raise RuntimeError(f"{failures} current HypoEllipse jobs remain incomplete. Resume after checking Docker and the job logs.")
    if relocation is not None and relocation.failed:
        raise RuntimeError(f"{len(relocation.failed)} HypoDD cluster jobs failed. See the session job logs.")


def main(argv=None, mode="replay"):
    args = parse_args(argv, mode)
    try:
        ctx = build_context(args.config.resolve())
        if args.hypodd and ctx.raw.hypodd["relocation"]["idat"] != 2:
            raise ValueError("Streaming HypoDD requires hypodd.relocation.idat: 2 for catalog differential times.")
        archive = (args.archive or ctx.paths.root_dir.parent).resolve()
        session_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
        directory = (args.session or ctx.paths.output_base / mode / session_id).resolve()
        if directory.is_relative_to(archive) or archive.is_relative_to(directory):
            raise ValueError("Replay archives and session output must be separate directories.")
        if directory.exists() and not args.resume and any(directory.iterdir()):
            raise ValueError(f"Replay output directory is not empty: {directory}")
        if args.resume and not (directory / "manifest.yaml").is_file():
            raise ValueError(f"No session manifest in {directory}.")
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            settings = {**STREAMING_DEFAULTS, **(ctx.raw.streaming or {})}
            if args.cpu:
                import torch

                ctx.__dict__["device"] = (torch.device("cpu"), "CPU")
            if ctx.device[0].type in {"cpu", "mps"}:
                import torch

                torch.set_num_threads(int(ctx.raw.phase_picking["num_workers_cpu_mps"]))
            if mode == "realtime":
                source = FdsnLive(args.fdsn, directory, ctx, args.start, args.inventory)
            else:
                source = ArchiveReplay(archive, args.start - args.warmup_seconds, args.end + 600,
                                       ctx.raw.stations, args.profile, args.start)
            picker = Picker(ctx, source, settings["picking_step_seconds"],
                            ctx.raw.gamma["use_amplitude"] and not args.no_amplitudes)
            # Keep the optional tail local to this requested run and its model context.
            if mode == "replay":
                source.latest = args.end + math.ceil(picker.duration / 2) + picker.step
            ctx = save_manifest(args, ctx, source, settings, picker, directory)
            state = SessionState(directory / "state.sqlite")
            try:
                latest = state.db.execute("SELECT complete FROM runs ORDER BY run_id DESC LIMIT 1").fetchone()
                if latest is not None and latest["complete"]:
                    state.export_catalog(directory / "catalog.csv", args.start, args.end)
                    print(f"Replay already complete: {directory / 'catalog.csv'}", flush=True)
                else:
                    run_id = state.begin_run(time.time())
                    run_replay(args, ctx, source, picker, settings, directory, state)
                    state.complete_run(run_id)
            finally:
                if mode == "realtime" and hasattr(source, "worker"):
                    source.close()
                state.db.close()
    except KeyboardInterrupt:
        print(f"{mode.capitalize()} interrupted. Resume the session with --resume.", file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"{mode.capitalize()}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
