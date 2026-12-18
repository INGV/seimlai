"""Compute waveform-based differential travel times for HypoDD.

Correlate P- and S-wave windows from nearby events on the CPU or a supported
GPU and write accepted measurements to dt.cc.
"""

import argparse
from collections import Counter, defaultdict
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import obspy
import torch
from pyproj import Proj
from scipy import fft
from scipy.spatial import cKDTree
from tqdm import tqdm

from ._cc_input import _channel_code, _matching_waveform_paths, parse_travel_dat


COMPONENTS = ("E", "N", "Z")
FS = 100.0


def read_catalog(path):
    catalog = parse_travel_dat(path)
    # The original parser retains coordinates and picks, but not depth.
    with path.open() as handle:
        for line in handle:
            if line.startswith("#"):
                fields = line.split()
                catalog[int(fields[-1])]["depth"] = float(fields[9])
    return catalog


def fill_missing_phases(catalog, vp_vs):
    """Infer the missing phase only where the other phase was observed."""
    picks = {}
    predicted = 0
    for event_id, event in catalog.items():
        by_station = defaultdict(dict)
        for pick in event["picks"]:
            by_station[pick["sta"]][pick["phase"]] = pick["tt"]
        for station, phases in by_station.items():
            if "P" not in phases:
                phases["P"] = phases["S"] / vp_vs
                predicted += 1
            if "S" not in phases:
                phases["S"] = phases["P"] * vp_vs
                predicted += 1
            for phase, tt in phases.items():
                picks[event_id, station, phase] = tt
    return picks, predicted


def nearest_pairs(catalog, geography, radius, max_neighbors):
    ids = list(sorted(catalog))
    if len(ids) < 2:
        return []
    lat0 = (geography["minlatitude"] + geography["maxlatitude"]) / 2
    lon0 = (geography["minlongitude"] + geography["maxlongitude"]) / 2
    projection = Proj(proj="aeqd", lon_0=lon0, lat_0=lat0, units="km")
    coordinates = np.array([
        (*projection(catalog[event]["lon"], catalog[event]["lat"]), catalog[event]["depth"])
        for event in ids
    ])
    if max_neighbors < 1:
        raise ValueError("cc_dd.max_neighbors must be positive")
    tree = cKDTree(coordinates)
    count = min(max_neighbors + 1, len(ids))
    _, rows = tree.query(coordinates, k=count, distance_upper_bound=radius)
    pairs = set()
    for i, row in enumerate(rows):
        neighbors = [j for j in row if j != i and j < len(ids)]
        for j in neighbors[:max_neighbors]:
            pairs.add((min(ids[i], ids[j]), max(ids[i], ids[j])))
    return sorted(pairs)


def template_requests(catalog, picks, ctx):
    """Group waveform cuts by file so station components are filtered once."""
    config = ctx.raw.cc_dd
    network = str(config.get("network", "*")).upper()
    requests = defaultdict(list)
    for index, ((event_id, station, phase), travel) in enumerate(picks.items()):
        origin = catalog[event_id]["ot"]
        time = origin + travel
        before = config[f"{phase.lower()}_win_before"]
        after = config[f"{phase.lower()}_win_after"]
        start, end = time - before, time + after
        if phase == "P":
            s_arrival = origin + picks[event_id, station, "S"]
            end = min(end, s_arrival - config["s_win_before"])

        channels = {axis: _matching_waveform_paths(ctx.paths.root_dir, network, station, time, "??" + axis)
                    for axis in COMPONENTS}
        # Pick an instrument from Z when possible. Keep E/N from that instrument.
        if not any(channels.values()):
            continue
        reference = next(paths[0] for paths in (channels[c] for c in ("Z", "E", "N")) if paths)
        family = _channel_code(reference)[:2]
        for channel, axis in enumerate(COMPONENTS):
            path = next((p for p in channels[axis] if _channel_code(p)[:2] == family), None)
            if path:
                requests[path].append((index, channel, start, end, origin, before))
    return requests


def build_templates(catalog, picks, ctx, samples):
    config = ctx.raw.cc_dd
    requests = template_requests(catalog, picks, ctx)
    data = np.zeros((len(picks), len(COMPONENTS), samples), dtype=np.float32)
    travel = np.full(data.shape[:2], np.nan)
    minimum = samples // 4
    for path, cuts in tqdm(requests.items(), desc="Filter and cut daily traces"):
        stream = obspy.read(path)
        stream.merge(fill_value="latest")
        if len(stream) != 1:
            raise ValueError(f"Expected a single merged trace: {path}")
        trace = stream[0]
        if trace.stats.sampling_rate != FS:
            if trace.stats.sampling_rate % FS == 0:
                trace.decimate(int(trace.stats.sampling_rate // FS))
            else:
                trace.resample(FS)
        trace.filter("bandpass", freqmin=config["freq_min"], freqmax=config["freq_max"],
                     corners=4, zerophase=True)
        for index, axis, start, end, origin, before in cuts:
            first = max(0, round((start - trace.stats.starttime) * FS))
            last = max(0, round((end - trace.stats.starttime) * FS))
            segment = trace.data[first:min(last, first + samples)]
            if len(segment) < minimum or not np.isfinite(segment).all():
                continue
            if not np.any(segment != segment[0]):
                continue
            data[index, axis, :len(segment)] = segment
            travel[index, axis] = trace.stats.starttime - origin + first / FS + before
    print(f"Templates with usable waveforms: {int(np.isfinite(travel).any(axis=1).sum())} / {len(picks)}")
    return data, travel


def normalized_fft(data, fft_size):
    centered = data - data.mean(axis=-1, keepdims=True)
    norm = np.linalg.norm(centered, axis=-1, keepdims=True)
    np.divide(centered, norm, out=centered, where=norm != 0)
    return fft.rfft(centered, n=fft_size, axis=-1)


def correlation_curves(first, second, samples, fft_size):
    raw = fft.irfft(first * np.conj(second), n=fft_size, axis=-1)
    center = samples // 2
    return np.concatenate((raw[..., -center:], raw[..., :samples - center]), axis=-1)


def gpu_batch_size(config, device):
    value = config.get("gpu_batch_size", "auto")
    if str(value).lower() == "auto":
        # Direct grouped convolution on MPS needs smaller batches than CUDA FFTs.
        return 64 if device.type == "mps" else 2048
    try:
        size = int(value)
    except (TypeError, ValueError):
        raise ValueError("cc_dd.gpu_batch_size must be 'auto' or a positive integer.") from None
    if isinstance(value, bool) or size <= 0 or (not isinstance(value, str) and size != value):
        raise ValueError("cc_dd.gpu_batch_size must be 'auto' or a positive integer.")
    return size


def normalized_tensor(windows, device):
    values = torch.as_tensor(windows, dtype=torch.float32, device=device)
    centered = values - values.mean(dim=-1, keepdim=True)
    norm = torch.linalg.vector_norm(centered, dim=-1, keepdim=True)
    return centered / torch.where(norm > 0, norm, torch.ones_like(norm))


def direct_correlation_curves(first, second):
    """Compute signed correlations using real-valued grouped convolution."""
    samples = first.shape[-1]
    center = samples // 2
    padded = torch.nn.functional.pad(first.flatten(0, 1),
                                     (center, samples - center - 1))
    kernels = second.flatten(0, 1).unsqueeze(1)
    return torch.nn.functional.conv1d(
        padded.unsqueeze(0), kernels, groups=kernels.shape[0]
    ).reshape(first.shape)


@torch.inference_mode()
def gpu_correlation_curves(first, second, device, fft_size):
    """Match the CPU normalization and signed lag range on CUDA or MPS."""
    first = normalized_tensor(first, device)
    second = normalized_tensor(second, device)
    samples = first.shape[-1]
    center = samples // 2

    if device.type == "mps":
        # Real-valued grouped correlation avoids needing complex FFT support on MPS.
        curves = direct_correlation_curves(first, second)
    else:
        first_spectra = torch.fft.rfft(first, n=fft_size)
        second_spectra = torch.fft.rfft(second, n=fft_size)
        raw = torch.fft.irfft(first_spectra * second_spectra.conj(), n=fft_size)
        curves = torch.cat((raw[..., fft_size - center:], raw[..., :samples - center]), dim=-1)

    return curves.cpu().numpy()


def component_peaks(curves, travel_delta):
    """Find the best component by the separation of its two leading peaks."""
    values = np.abs(curves)
    count = values.shape[-1]
    best = values.argmax(axis=-1)
    c1 = np.take_along_axis(values, best[..., None], axis=-1)[..., 0]
    neighbor_l = np.pad(values[..., :-1], ((0, 0), (0, 0), (1, 0)))
    neighbor_r = np.pad(values[..., 1:], ((0, 0), (0, 0), (0, 1)))
    local = (values >= neighbor_l) & (values >= neighbor_r)
    np.put_along_axis(local, best[..., None], False, axis=-1)
    c2 = np.max(np.where(local, values, 0), axis=-1)
    weight = (0.1 + 3 * (c1 - c2)) * c1**2
    weight = np.where(np.isfinite(travel_delta), weight, -1)

    index = np.argmax(weight, axis=1)
    batch = np.arange(len(index))
    peak = best[batch, index]
    chosen = values[batch, index]
    y0 = chosen[batch, peak]
    left = chosen[batch, np.maximum(peak - 1, 0)]
    right = chosen[batch, np.minimum(peak + 1, count - 1)]
    curvature = left + right - 2 * y0
    offset = np.divide(0.5 * (left - right), curvature, out=np.zeros_like(y0), where=curvature < 0)
    offset = np.round(np.clip(offset, -1, 1), 2)
    cc = y0 + 0.5 * ((right - left) * offset + curvature * offset**2)
    lag = (peak + offset - count // 2) / FS
    differential = travel_delta[batch, index] + lag
    polarity = np.sign(curves[batch, index, peak]).astype(int)
    return cc, weight[batch, index], lag, differential, polarity


def jobs_for_pairs(pairs, keys):
    for a, b in pairs:
        for station, phase in sorted(keys[a].keys() & keys[b].keys()):
            yield a, b, station, phase, keys[a][station, phase], keys[b][station, phase]


def write_measurements(output, pairs, keys, data, travel, config, vp_vs, device=None):
    dt_limits = {
        "P": float(config.get("p_max_abs_dt_seconds", 3.0)),
        "S": float(config.get("s_max_abs_dt_seconds", 3.0 * vp_vs)),
    }
    samples = data.shape[-1]
    fft_size = fft.next_fast_len(2 * samples - 1, real=True)
    spectra = normalized_fft(data, fft_size) if device is None else None
    batch_size = 2048 if device is None else gpu_batch_size(config, device)
    minimum = int(config["min_readings_per_pair"])
    counter = Counter()
    jobs = jobs_for_pairs(pairs, keys)
    pair, observations = None, []

    def store_pair(handle, pair, observations):
        if len(observations) < minimum:
            return
        handle.write(f"# {pair[0]} {pair[1]} 0.0\n")
        for station, phase, delay, weight in observations:
            handle.write(f"{station:<5} {delay:10.4f} {weight:7.4f} {phase}\n")
        counter["written_pairs"] += 1
        counter["written_observations"] += len(observations)

    with output.open("w") as handle, tqdm(desc="Station/phase correlations", unit="obs") as progress:
        while batch := list(islice(jobs, batch_size)):
            first = [job[4] for job in batch]
            second = [job[5] for job in batch]
            if device is None:
                curves = correlation_curves(spectra[first], spectra[second], samples, fft_size)
            else:
                curves = gpu_correlation_curves(data[first], data[second], device, fft_size)
            results = component_peaks(curves, travel[first] - travel[second])
            for job, (cc, weight, lag, dd, polarity) in zip(batch, zip(*results)):
                a, b, station, phase, _, _ = job
                if pair != (a, b):
                    if pair is not None:
                        store_pair(handle, pair, observations)
                    pair, observations = (a, b), []
                lag_max = config[f"{phase.lower()}_max_lag"]
                dt_max = dt_limits[phase]
                if weight < 0 or cc < config["cc_threshold"] or abs(lag) > lag_max or abs(dd) > dt_max:
                    continue
                observations.append((station, phase, dd, weight))
                counter["individual_pass"] += 1
                counter["negative_peak_pass"] += polarity < 0
            progress.update(len(batch))
        if pair is not None:
            store_pair(handle, pair, observations)
    return counter


def run(ctx):
    """Generate alternative differential times from the prepared SEIMLAI input."""
    output = Path(ctx.paths.dd_dtcc_file)
    if output.exists():
        raise FileExistsError(f"Existing output: {output}")
    config = ctx.raw.cc_dd
    device = None
    device_name = "CPU"
    mode = config["use_gpu"]
    if mode is not False:
        device, device_name = ctx.device
        if device.type not in {"cuda", "mps"}:
            if mode is True:
                raise RuntimeError(
                    "cc_dd.use_gpu is true, but PyTorch cannot access a CUDA or Apple MPS GPU. "
                    "Check the environment and GPU allocation, or set cc_dd.use_gpu: false."
                )
            device, device_name = None, "CPU"
    print(f"Cross-correlation device: {device_name}", flush=True)
    catalog = read_catalog(ctx.paths.dd_output_file)
    vp_vs = float(ctx.raw.hypodd["velocity_model"]["vp_vs_ratio"])
    picks, predicted = fill_missing_phases(catalog, vp_vs)
    print(f"{len(catalog)} events, {len(picks) - predicted} observed picks, {predicted} inferred phases")
    pairs = nearest_pairs(catalog, ctx.raw.geography, float(config["max_dist_km_cc"]),
                          int(config.get("max_neighbors", 50)))
    if not pairs:
        raise ValueError("No nearby event pairs to correlate")
    print(f"{len(pairs)} candidate event pairs in 3D")
    samples = max(round(FS * (config[f"{p}_win_before"] + config[f"{p}_win_after"])) for p in ("p", "s"))
    data, travel = build_templates(catalog, picks, ctx, samples)
    keys = defaultdict(dict)
    for index, (event, station, phase) in enumerate(picks):
        keys[event][station, phase] = index
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".cc", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        if device is None:
            diagnostic = write_measurements(temporary, pairs, keys, data, travel, config, vp_vs)
        else:
            diagnostic = write_with_gpu_retry(temporary, pairs, keys, data, travel, config, vp_vs, device)
        if not diagnostic["written_pairs"]:
            raise ValueError("No pairs passed CC quality control")
        output.hardlink_to(temporary)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"CC info: {dict(diagnostic)}", flush=True)


def write_with_gpu_retry(output, pairs, keys, data, travel, config, vp_vs, device):
    settings = dict(config)
    for attempt in range(2):
        try:
            return write_measurements(output, pairs, keys, data, travel, settings, vp_vs, device)
        except RuntimeError as exc:
            exhausted = isinstance(exc, torch.OutOfMemoryError) or (
                device.type == "mps" and "mps backend out of memory" in str(exc).lower()
            )
            if not exhausted or attempt == 1 and config["use_gpu"] is True:
                raise
        if device.type == "cuda":
            torch.cuda.empty_cache()
        else:
            torch.mps.empty_cache()
        if attempt == 0:
            settings["gpu_batch_size"] = max(1, gpu_batch_size(settings, device) // 2)
            print(f"GPU memory exhausted. Retrying with batch size {settings['gpu_batch_size']}.", flush=True)
    print("GPU memory exhausted after retry. Recomputing cross-correlation on CPU.", flush=True)
    return write_measurements(output, pairs, keys, data, travel, config, vp_vs)

def main():
    from .context import build_context

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("user_configuration/config.yaml"))
    parser.add_argument("--prepare", action="store_true", help="Regenerate CC input from HypoEllipse")
    parser.add_argument("--relocate", action="store_true", help="Run the existing Docker HypoDD stage")
    args = parser.parse_args()
    ctx = build_context(args.config)
    if ctx.raw.hypodd["relocation"]["idat"] not in (1, 3):
        parser.error("Configure a CC-enabled HypoDD run (IDAT 1 or 3)")
    if Path(ctx.paths.dd_dtcc_file).exists():
        parser.error("dt.cc already exists. Use a separate working directory or case name.")
    if args.prepare:
        from . import relative_relocation

        relative_relocation.run(ctx)
    run(ctx)
    if args.relocate:
        from . import hypodd

        hypodd.run(ctx)


if __name__ == "__main__":
    main()
