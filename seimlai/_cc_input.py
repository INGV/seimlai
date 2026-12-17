"""Read prepared events and locate waveform files for cross-correlation."""

import os
from glob import glob

import obspy


def parse_travel_dat(filepath):
    """Read ``travel.dat`` and return origin times, locations and picks."""
    catalog = {}
    current_id = None
    with open(filepath, "r") as f_in:
        for line in f_in:
            if not line.strip():
                continue
            if line.startswith("#"):
                fields = line.split()
                event_id = int(fields[-1])
                catalog[event_id] = {
                    "ot": obspy.UTCDateTime(
                        int(fields[1]), int(fields[2]), int(fields[3]),
                        int(fields[4]), int(fields[5]),
                    ) + float(fields[6]),
                    "lat": float(fields[7]),
                    "lon": float(fields[8]),
                    "picks": [],
                }
                current_id = event_id
            elif current_id is not None:
                fields = line.split()
                if len(fields) >= 4:
                    phase = fields[3].upper()
                    if phase in {"P", "S"}:
                        catalog[current_id]["picks"].append({
                            "sta": fields[0], "tt": float(fields[1]), "phase": phase,
                        })
    return catalog


def _waveform_priority(path):
    channel = os.path.basename(os.path.dirname(path)).removesuffix(".D")
    return ({"HH": 0, "EH": 1, "BH": 2}.get(channel[:2], 3), path)


def _matching_waveform_paths(root_dir, network, station, pick_time, channel_pattern):
    year = str(pick_time.year)
    jday = pick_time.strftime("%j")
    pattern = os.path.join(
        root_dir, year, network, station, f"{channel_pattern}.D",
        f"{network}.{station}..{channel_pattern}.D.{year}.{jday}",
    )
    return sorted(glob(pattern), key=_waveform_priority)


def _channel_code(path):
    return os.path.basename(os.path.dirname(path)).removesuffix(".D")
