"""Adapters from replay observations to the existing scientific stages."""

import math
import os
import time
from copy import deepcopy
from dataclasses import replace

import pandas as pd
from obspy import Stream, UTCDateTime
from pyproj.enums import TransformDirection


class Picker:
    def __init__(self, ctx, source, step, use_amplitude):
        self.ctx = ctx
        self.source = source
        self.model = ctx.phasenet_model
        self.step = step
        self.use_amplitude = use_amplitude
        self.usable_sites = ()
        rate = self.model.sampling_rate
        blinding = max(self.model.default_args.get("blinding", (0, 0))) / rate
        self.duration = max(math.ceil(self.model.in_samples / rate + 4.9),
                            math.ceil(step + 2 * blinding + 4))

    def __call__(self, end, sites):
        from threadpoolctl import threadpool_limits

        from seimlai.phase_picking import get_peak_amplitude, preprocess_stream_for_picking

        # ObsPy applies small linear solves per trace. Native BLAS workers
        # compete with PyTorch and GaMMA when many traces arrive together.
        with threadpool_limits(limits=1, user_api="blas"):
            return self._pick(end, sites, get_peak_amplitude, preprocess_stream_for_picking)

    def _pick(self, end, sites, get_peak_amplitude, preprocess_stream_for_picking):
        model = self.ctx.raw.model
        phase = self.ctx.raw.phase_picking
        signals = Stream()
        groups = {}
        amplitudes = {}
        start = end - self.duration
        center = (start + end) / 2
        for site in sites:
            for group in self.source.groups[site]:
                stream = self.source.window(group, start, end)
                metadata = self.source.metadata(group + "Z", center)
                if metadata is None:
                    continue
                processed = preprocess_stream_for_picking(
                    stream, [], fmin=phase["bandpass_freq_min"],
                    fmax=phase["bandpass_freq_max"],
                    min_duration_sec=self.model.in_samples / self.model.sampling_rate - 0.02,
                )
                components = {
                    tr.stats.channel[-1] for tr in processed
                    if tr.stats.starttime <= UTCDateTime(start) + 1.01 * tr.stats.delta
                    and tr.stats.endtime >= UTCDateTime(end) - 1.01 * tr.stats.delta
                }
                if {"Z", "N", "E"} <= components or {"Z", "1", "2"} <= components:
                    signals += processed
                    groups[site] = group, metadata
                    if self.use_amplitude:
                        try:
                            calibrated = stream.copy().merge(method=1, fill_value=None).split().detrend("linear")
                            for trace in calibrated:
                                channel = self.source.metadata(trace.id, trace.stats.starttime)
                                if channel is None or channel.response is None or (
                                    channel.end_date is not None and channel.end_date <= trace.stats.endtime
                                ):
                                    break
                                trace.stats.response = channel.response
                            else:
                                nyquist = min(tr.stats.sampling_rate / 2 for tr in calibrated)
                                amplitudes[site] = calibrated.remove_response(
                                    output="VEL", pre_filt=[0.1, 0.5, 0.8 * nyquist, 0.9 * nyquist],
                                    water_level=60,
                                )
                        except (ValueError, KeyError) as exc:
                            print(f"{site}: response unavailable for this window ({exc})", flush=True)
                    break
        self.usable_sites = tuple(groups)
        if not signals:
            return []
        classified = self.model.classify(
            signals, strict=True, batch_size=model["batch_size"],
            P_threshold=model["p_threshold"], S_threshold=model["s_threshold"],
        )
        picks = []
        for pick in classified.picks:
            timestamp = float(pick.peak_time)
            if not center - self.step / 2 <= timestamp < center + self.step / 2:
                continue
            site = ".".join(pick.trace_id.split(".")[:2])
            group, metadata = groups[site]
            amp = get_peak_amplitude(pick.peak_time, amplitudes[site], []) if site in amplitudes else None
            if amp is not None and (not math.isfinite(amp) or amp <= 0):
                amp = None
            picks.append({
                "site": site, "stream": group, "time": timestamp, "phase": pick.phase.lower(),
                "prob": float(pick.peak_value), "amp": amp,
                "latitude": metadata.latitude, "longitude": metadata.longitude,
                "elevation": metadata.elevation - metadata.depth,
                "epoch": str(metadata.start_date) if metadata.start_date is not None else None,
            })
        return sorted(picks, key=lambda pick: (pick["time"], pick["stream"], pick["phase"]))


def association_worker_directory(directory):
    # GaMMA creates its eikonal work directory relative to the process cwd.
    os.chdir(directory)


def locate_gamma(picks, projection, config):
    from seimlai.association import associate_picks

    if len(picks) < config["min_picks_per_eq"]:
        return []
    settings = deepcopy(config)
    settings["ncpu"] = 1
    settings["use_amplitude"] = settings["use_amplitude"] and all(p["amp"] is not None for p in picks)
    observations = []
    stations = {}
    for pick in picks:
        station = f"{pick['stream']}@{pick['epoch'] or ''}"
        if station not in stations:
            x, y = projection.transform(pick["longitude"], pick["latitude"])
            stations[station] = {
                "id": station, "x(km)": x / 1000, "y(km)": y / 1000,
                "z(km)": -pick["elevation"] / 1000,
            }
        observations.append({"id": station, "timestamp": pd.Timestamp(pick["time"], unit="s", tz="UTC"),
                             "prob": pick["prob"], "amp": pick["amp"], "type": pick["phase"]})
    catalog, assignments = associate_picks(pd.DataFrame(observations), pd.DataFrame(stations.values()), settings)
    by_event = {}
    for index, event_index, _ in assignments:
        by_event.setdefault(event_index, []).append(picks[index]["pick_id"])
    events = []
    for candidate in catalog:
        lon, lat = projection.transform(candidate["x(km)"] * 1000, candidate["y(km)"] * 1000,
                                        direction=TransformDirection.INVERSE)
        event = {
            "origin": float(pd.Timestamp(candidate["time"], tz="UTC").timestamp()),
            "latitude": float(lat), "longitude": float(lon), "depth_km": float(candidate["z(km)"]),
            "magnitude": float(candidate["magnitude"]) if settings["use_amplitude"] else None,
            "sigma_time": float(candidate["sigma_time"]), "used_amplitude": settings["use_amplitude"],
            "pick_ids": sorted(by_event.get(candidate["event_index"], [])),
        }
        if event["pick_ids"] and all(math.isfinite(event[key]) for key in ("origin", "latitude", "longitude", "depth_km")):
            events.append(event)
    return sorted(events, key=lambda event: (event["origin"], event["pick_ids"]))


def locate_hypoellipse(ctx, directory, origin, observations):
    from seimlai.absolute_location_prep import convert_phs_file, write_phs, write_station_file
    from seimlai.hypoellipse_check import run
    from seimlai.location_filtering import parse_events

    started = time.monotonic()
    inputs = directory / "input"
    outputs = directory / "output"
    inputs.mkdir(parents=True, exist_ok=True)
    outputs.mkdir(exist_ok=True)
    stations = {}
    phases = []
    for pick in observations:
        site = pick["site"]
        if site not in stations:
            stations[site] = {
                "station": f"R{len(stations) + 1:04d}", "latitude": pick["latitude"],
                "longitude": pick["longitude"], "elevation": pick["elevation"],
            }
        phases.append({"id": stations[site]["station"], "timestamp": pd.Timestamp(pick["time"], unit="s"),
                       "prob": pick["prob"], "type": pick["phase"], "event_idx": 1})
    pd.DataFrame([{"site": site, **row} for site, row in stations.items()]).to_csv(
        directory / "station_ids.csv", index=False,
    )
    write_station_file(pd.DataFrame(stations.values()), inputs / "all.he")
    write_phs(pd.DataFrame(phases), pd.DataFrame([{"event_index": 1, "time": pd.Timestamp(origin, unit="s")}]), inputs)
    convert_phs_file(inputs / "out.phs", inputs / "out_conv.phs")
    printer = outputs / "location-1D.out"
    printer.unlink(missing_ok=True)
    paths = replace(
        ctx.paths, hypoellipse_dir=directory, hypoellipse_input_dir=inputs,
        hypoellipse_output_dir=outputs, location_1d_out_path=printer,
    )
    try:
        run(replace(ctx, paths=paths), check_docker=False, timeout=120)
    except SystemExit as exc:
        raise RuntimeError(f"HypoEllipse failed with exit status {exc.code}, see {outputs}") from exc
    events = parse_events(printer.read_text(errors="replace").splitlines())
    if len(events) != 1:
        raise RuntimeError(f"Expected one HypoEllipse solution, found {len(events)} in {printer}")
    event = events[0]
    solution = {
        "origin": float(UTCDateTime.strptime(event["IPOSTRINGA"], "%Y%m%d_%H%M%S.%f")),
        "latitude": event["LAT"], "longitude": event["LON"], "depth_km": event["DEPTH"],
        "rms": event["RMS_HE"], "gap": event["GAP"],
        "horizontal_error_km": event["SEH"] if math.isfinite(event["SEH"]) else None,
        "vertical_error_km": event["SEZ"] if math.isfinite(event["SEZ"]) else None,
    }
    return solution, time.monotonic() - started
