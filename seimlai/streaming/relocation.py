"""Build versioned HypoDD jobs from eligible absolute event locations."""

import json
import math
import subprocess
import time
from collections import defaultdict
from dataclasses import replace
from hashlib import sha256

from obspy import UTCDateTime
from pyproj import Geod
from scipy.spatial import cKDTree


def station_key(pick):
    return pick["stream"], pick.get("epoch") or ""


def observations_by_station(event, phase_mode):
    observations = {}
    for pick in event["picks"]:
        phase = pick["phase"]
        if phase_mode == 1 and phase != "p" or phase_mode == 2 and phase != "s":
            continue
        if pick["time"] <= event["solution"]["origin"]:
            continue
        key = station_key(pick), phase
        if key not in observations or pick["prob"] > observations[key]["prob"]:
            observations[key] = pick
    return observations


def eligible_clusters(events, config):
    """Require nearby events connected by compatible, observed station-phase pairs."""
    ph2dt, relocation = config["ph2dt"], config["relocation"]
    threshold = max(ph2dt["min_links"], ph2dt["min_observations"], relocation["obsct"])
    if ph2dt["max_observations"] < threshold:
        return []
    geod = Geod(ellps="WGS84")
    readings = []
    for event in events:
        origin = event["solution"]
        selected = {}
        for key, pick in observations_by_station(event, relocation["ipha"]).items():
            distance = geod.inv(origin["longitude"], origin["latitude"],
                                pick["longitude"], pick["latitude"])[2] / 1000
            if distance <= min(ph2dt["max_dist_km"], relocation["max_dist_km"]):
                selected[key] = pick
        readings.append(selected)

    if len(events) < 2:
        return []
    positions = []
    for event in events:
        location = event["solution"]
        phi, theta = math.radians(location["latitude"]), math.radians(location["longitude"])
        radius = 6371 - location["depth_km"]
        positions.append((radius * math.cos(phi) * math.cos(theta),
                          radius * math.cos(phi) * math.sin(theta), radius * math.sin(phi)))
    links = defaultdict(set)
    for i, j in cKDTree(positions).query_pairs(ph2dt["max_sep_km"] * 1.02):
        first, second = events[i]["solution"], events[j]["solution"]
        surface = geod.inv(first["longitude"], first["latitude"],
                           second["longitude"], second["latitude"])[2] / 1000
        if math.hypot(surface, first["depth_km"] - second["depth_km"]) > ph2dt["max_sep_km"]:
            continue
        common = readings[i].keys() & readings[j].keys()
        shared = {
            (readings[i][key]["site"], key[1]) for key in common
            if min(readings[i][key]["prob"], readings[j][key]["prob"]) >= ph2dt["min_weight"]
        }
        if len(shared) >= threshold:
            links[i].add(j)
            links[j].add(i)

    groups = []
    while links:
        connected = [min(links)]
        for member in connected:
            for other in links.pop(member, set()):
                if other in links and other not in connected:
                    connected.append(other)
        if len(connected) > 1:
            groups.append([events[index] for index in sorted(connected)])
    return groups


def cluster_key(events):
    participants = sorted((event["event_id"], event["revision"]) for event in events)
    return sha256(json.dumps(participants).encode()).hexdigest()[:16]


def prepare_inputs(events, config, phase_path, station_path):
    stations = {}
    with phase_path.open("w", encoding="ascii") as phases:
        for event in events:
            location = event["solution"]
            origin = location["origin"]
            time = UTCDateTime(round(origin, 2), precision=2)
            seconds = time.second + time.microsecond / 1e6
            phases.write(f"# {time.year:04d} {time.month:02d} {time.day:02d} {time.hour:02d} "
                         f"{time.minute:02d} {seconds:05.2f} {location['latitude']:.6f} "
                         f"{location['longitude']:.6f} {location['depth_km']:.4f} "
                         f"0.0 {location['horizontal_error_km'] or 0:.3f} "
                         f"{location['vertical_error_km'] or 0:.3f} {location['rms']:.3f} {event['event_id']}\n")
            for (key, phase), pick in sorted(observations_by_station(event, config["relocation"]["ipha"]).items()):
                if key not in stations:
                    if len(stations) == 9999:
                        raise ValueError("A HypoDD job supports at most 9,999 distinct instruments.")
                    stations[key] = (f"R{len(stations) + 1:04d}", pick)
                alias, _ = stations[key]
                phases.write(f"{alias} {pick['time'] - round(origin, 2):.5f} {pick['prob']:.5f} {phase.upper()}\n")
    with station_path.open("w", encoding="ascii") as file:
        for alias, pick in stations.values():
            file.write(f"{alias} {pick['latitude']:.6f} {pick['longitude']:.6f} {pick['elevation']:.0f}\n")
    station_path.with_name("station_aliases.json").write_text(json.dumps({
        alias: {"stream": stream, "epoch": epoch} for (stream, epoch), (alias, _) in stations.items()
    }, indent=2))


def parse_relocations(path, expected):
    results = {}
    for line in path.read_text().splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        fields = line.split()
        if len(fields) < 17:
            raise ValueError("HypoDD produced a truncated relocation row.")
        event_id = int(fields[0])
        if event_id not in expected or event_id in results:
            raise ValueError(f"Unexpected or repeated HypoDD event ID {event_id}.")
        latitude, longitude, depth = map(float, fields[1:4])
        year, month, day, hour, minute = map(int, fields[10:15])
        origin = float(UTCDateTime(year, month, day, hour, minute)) + float(fields[15])
        if not all(map(math.isfinite, (latitude, longitude, depth, origin))):
            continue
        results[event_id] = {"origin": origin, "latitude": latitude, "longitude": longitude, "depth_km": depth}
    return results if len(results) >= 2 else {}


def locate_hypodd(ctx, directory, events):
    from seimlai.hypodd import _run, finished_without_cluster

    started = time.monotonic()
    result_path = directory / "hypodd" / "output" / "hypoDD.reloc"
    if finished_without_cluster(result_path):
        return {}, time.monotonic() - started
    sources = directory / "ph2dt" / "input"
    sources.mkdir(parents=True, exist_ok=True)
    paths = replace(
        ctx.paths, hypodd_dir=directory, dd_output_file=sources / "phase.dat",
        dd_station_file=sources / "station.dat", dd_dtcc_file=directory / "hypodd" / "input" / "dt.cc",
        hypodd_ph2dt_input_path=sources / "ph2dt.inp", hypodd_run_dir=directory / "ph2dt" / "output",
        hypodd_input_dir=directory / "hypodd" / "input", hypodd_output_dir=directory / "hypodd" / "output",
        hypodd_reloc_path=result_path,
    )
    prepare_inputs(events, ctx.raw.hypodd, paths.dd_output_file, paths.dd_station_file)
    try:
        _run(replace(ctx, paths=paths), plot=False, check_docker=False, allow_empty_relocation=True)
    except SystemExit as exc:
        raise RuntimeError(f"HypoDD preparation or final output failed. See {paths.hypodd_output_dir}.") from exc
    return parse_relocations(paths.hypodd_reloc_path, {event["event_id"] for event in events}), time.monotonic() - started


class RelocationQueue:
    def __init__(self, executor, ctx, directory, state, retry_failed=False):
        if ctx.raw.hypodd["relocation"]["idat"] != 2:
            raise ValueError("Streaming HypoDD requires hypodd.relocation.idat: 2 for catalog differential times.")
        self.executor = executor
        self.ctx = ctx
        self.directory = directory
        self.state = state
        self.retry_failed = retry_failed
        self.attempted = set()
        self.failed = set()
        self.running = None
        self.state.recover_relocations()

    def collect(self, publication):
        if self.running is None:
            return False
        job_id, future = self.running
        if not future.done():
            return False
        try:
            results, elapsed = future.result()
            status = self.state.finish_relocation(job_id, results, publication, elapsed)
            print(f"HypoDD {job_id}: {status}, {len(results)} solutions", flush=True)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            self.state.finish_relocation(job_id, {}, publication, None, str(exc))
            self.failed.add(job_id)
            print(f"HypoDD {job_id}: {exc}", flush=True)
        self.running = None
        return True

    def queue(self, before):
        if self.running is not None:
            return True
        for group in eligible_clusters(self.state.relocation_candidates(before), self.ctx.raw.hypodd):
            job_id = cluster_key(group)
            if job_id in self.attempted or not self.state.begin_relocation(job_id, group, self.retry_failed):
                continue
            self.attempted.add(job_id)
            target = self.directory / "hypodd" / job_id
            target.mkdir(parents=True, exist_ok=True)
            (target / "input_events.json").write_text(json.dumps(group, indent=2))
            self.running = job_id, self.executor.submit(locate_hypodd, self.ctx, target, group)
            return True
        return False


def main():
    """Relocate the eligible clusters in an existing, stopped session."""
    import argparse
    import fcntl
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    from pathlib import Path

    import yaml

    from seimlai.context import build_context
    from seimlai.streaming.state import SessionState

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("session", type=Path)
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()
    directory = args.session.resolve()
    try:
        manifest = yaml.safe_load((directory / "manifest.yaml").read_text())
        ctx = build_context(directory / "settings" / "config.yaml")
        with (directory / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            state = SessionState(directory / "state.sqlite")
            try:
                with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as executor:
                    work = RelocationQueue(executor, ctx, directory, state, args.retry_failed)
                    while work.queue(math.inf):
                        time.sleep(0.1)
                        if work.collect(time.time()):
                            state.export_catalog(directory / "catalog.csv", manifest["start"], manifest["end"])
                    if not work.attempted:
                        print("No new eligible HypoDD clusters.")
                    if work.failed:
                        raise RuntimeError(f"{len(work.failed)} HypoDD jobs failed. See the session job logs.")
            finally:
                state.db.close()
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"HypoDD session: {exc}\n")


if __name__ == "__main__":
    main()
