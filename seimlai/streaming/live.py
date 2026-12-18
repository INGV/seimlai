"""Poll FDSN dataselect and retain a restartable journal of observed samples."""

import json
import threading
import time
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from obspy import Stream, UTCDateTime, read, read_inventory

from seimlai.streaming.source import ArchiveReplay


def fdsn_request(base, service, parameters=None, data=None):
    endpoint = f"{base}/fdsnws/{service}/1/query"
    if parameters:
        endpoint += "?" + urlencode(parameters)
    headers = {"Content-Type": "text/plain"} if data is not None else {}
    with urlopen(Request(endpoint, data=data, headers=headers), timeout=12) as response:
        return response.read()


def persist(path, contents):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(contents)
    temporary.replace(path)


def available_parts(trace, covered):
    """Return sample-aligned segments whose samples have yet to be journaled."""
    cursor = float(trace.stats.starttime)
    delta = trace.stats.delta
    end = cursor + trace.stats.npts * delta
    for lower, upper in covered:
        if upper <= cursor + delta / 2:
            continue
        if lower >= end - delta / 2:
            break
        if lower > cursor + delta / 2:
            yield trace.slice(UTCDateTime(cursor), UTCDateTime(lower - delta), nearest_sample=True)
        cursor = max(cursor, upper)
    if cursor < end - delta / 2:
        yield trace.slice(UTCDateTime(cursor), UTCDateTime(end - delta), nearest_sample=True)


def merge_coverage(intervals, tolerance):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1] + tolerance:
            merged[-1] = merged[-1][0], max(end, merged[-1][1])
        else:
            merged.append((start, end))
    return merged


class FdsnLive:
    metadata = ArchiveReplay.metadata

    def __init__(self, base, directory, ctx, start, inventory=None):
        address = urlsplit(base)
        if address.scheme not in {"https", "http"} or not address.hostname or address.query or address.fragment:
            raise ValueError("--fdsn requires the base URL of a FDSN service.")
        if address.username or address.password:
            raise ValueError("Provide a FDSN base URL without embedded credentials.")
        self.base = base.rstrip("/")
        self.path = self.base
        self.directory = directory
        self.start = start
        self.incoming = directory / "waveforms"
        self.incoming.mkdir(exist_ok=True)
        self.inventory_path = directory / "stations.xml"
        stations = ctx.raw.stations
        if self.inventory_path.exists():
            contents = self.inventory_path.read_bytes()
        elif inventory is not None:
            contents = inventory.read_bytes()
        else:
            selectors = {
                key: value if isinstance(value, str) else ",".join(value)
                for key, value in (("network", stations["network"]), ("station", stations["stations_list"]),
                                   ("channel", stations["channel"]))
            }
            geography = {key: ctx.raw.geography[key] for key in
                         ("minlatitude", "maxlatitude", "minlongitude", "maxlongitude")}
            contents = fdsn_request(self.base, "station", {
                **selectors, **geography, "level": "response",
                "starttime": UTCDateTime(start).strftime("%Y-%m-%dT%H:%M:%S"),
            })
        if not contents:
            raise ValueError("The FDSN station service returned no channels for this selection.")
        self.channels = defaultdict(list)
        self.groups = defaultdict(list)
        inventory = read_inventory(BytesIO(contents))
        at = UTCDateTime(start)
        for network in inventory:
            for station in network:
                for channel in station:
                    if not (ArchiveReplay.matches(network.code, stations["network"])
                            and ArchiveReplay.matches(station.code, stations["stations_list"])
                            and ArchiveReplay.matches(channel.code, stations["channel"])):
                        continue
                    if channel.end_date is not None and channel.end_date <= at:
                        continue
                    site = f"{network.code}.{station.code}"
                    group = f"{site}.{channel.location_code}.{channel.code[:2]}"
                    key = f"{site}.{channel.location_code}.{channel.code}"
                    self.channels[key].append(channel)
                    if group not in self.groups[site]:
                        self.groups[site].append(group)
        family_order = {"HH": 0, "EH": 1, "BH": 2}
        for site in list(self.groups):
            groups = self.groups[site]
            groups[:] = [
                group for group in groups
                if all(group + component in self.channels for component in "ZNE")
                or all(group + component in self.channels for component in "Z12")
            ]
            groups.sort(key=lambda group: (family_order.get(group[-2:], 3), group))
            if not groups:
                del self.groups[site]
        prefixes = {group for groups in self.groups.values() for group in groups}
        self.seeds = sorted(key for key in self.channels if key[:-1] in prefixes)
        if not self.seeds:
            raise ValueError("No matching three-component stations in the live inventory.")
        if not self.inventory_path.exists():
            persist(self.inventory_path, contents)
        self.buffer = defaultdict(Stream)
        self.covered = defaultdict(list)
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.first_poll = threading.Event()
        self.failure = None

    def fingerprint(self):
        return sha256(self.inventory_path.read_bytes()).hexdigest()

    def deliver(self, traces):
        for trace in traces:
            self.buffer[trace.id] += trace
            start = float(trace.stats.starttime)
            end = start + trace.stats.npts * trace.stats.delta
            self.covered[trace.id] = merge_coverage(
                [*self.covered[trace.id], (start, end)], trace.stats.delta / 2,
            )

    def start_polling(self, retain, interval, warmup, lag):
        self.retain = retain
        self.interval = interval
        self.warmup = warmup
        self.lag = lag
        cutoff = time.time() - retain
        for path in sorted(self.incoming.glob("*.mseed")):
            if int(path.stem) / 1e9 >= cutoff:
                self.deliver(read(str(path), format="MSEED"))
        self.worker = threading.Thread(target=self._receive, name="fdsn-acquisition", daemon=True)
        self.worker.start()

    def close(self):
        self.stop.set()
        self.worker.join(timeout=13)

    def _receive(self):
        try:
            self.poll()
        except (OSError, RuntimeError, ValueError) as exc:
            self.failure = exc
        finally:
            self.first_poll.set()

    def check(self):
        if self.failure is not None:
            raise RuntimeError(f"FDSN acquisition stopped: {self.failure}") from self.failure

    def window(self, group, start, end):
        with self.lock:
            return Stream(
                trace
                for component in "ZNE12"
                for trace in self.buffer.get(group + component, Stream()).slice(
                    UTCDateTime(start), UTCDateTime(end) - 0.000001, nearest_sample=False,
                ).copy()
            )

    def query_batch(self, seeds, lower, upper):
        def date(value):
            return UTCDateTime(value).strftime("%Y-%m-%dT%H:%M:%S")

        with self.lock:
            # Resume at the oldest uncovered interval, with a second of overlap.
            rows = []
            for key in seeds:
                covered = self.covered.get(key, [])
                start = lower
                for left, right in covered:
                    if left > start + 0.001:
                        break
                    start = max(start, right)
                if start < upper:
                    net, sta, loc, channel = key.split(".")
                    rows.append(f"{net} {sta} {loc or '--'} {channel} {date(max(lower, start - 1))} {date(upper)}")
        if not rows:
            return
        payload = fdsn_request(self.base, "dataselect", data=("\n".join(rows) + "\n").encode())
        if not payload:
            return
        arrivals = read(BytesIO(payload), format="MSEED")
        with self.lock:
            fresh = Stream()
            coverage = dict(self.covered)
            for trace in arrivals:
                if trace.id not in self.channels:
                    continue
                for segment in available_parts(trace, coverage.get(trace.id, [])):
                    fresh += segment
                    start = float(segment.stats.starttime)
                    end = start + segment.stats.npts * segment.stats.delta
                    coverage[trace.id] = merge_coverage(
                        [*coverage.get(trace.id, []), (start, end)], segment.stats.delta / 2,
                    )
            if fresh:
                path = self.incoming / f"{time.time_ns()}.mseed"
                temporary = path.with_suffix(".tmp")
                fresh.write(str(temporary), format="MSEED")
                temporary.replace(path)
                self.deliver(fresh)

    def poll(self):
        retry = self.interval
        while not self.stop.is_set():
            now = time.time()
            limit = now - self.retain
            lower = max(self.start - self.warmup, limit)
            elapsed = time.monotonic()
            errors = []
            for index in range(0, len(self.seeds), 48):
                if self.stop.is_set():
                    return
                try:
                    self.query_batch(self.seeds[index:index + 48], lower, now - 1)
                except HTTPError as exc:
                    if exc.code != 404:
                        errors.append(str(exc))
                except (URLError, OSError, ValueError) as exc:
                    errors.append(str(exc))
            with self.lock:
                for key in list(self.buffer):
                    self.buffer[key] = self.buffer[key].trim(UTCDateTime(limit), nearest_sample=False)
                    self.covered[key] = [(max(a, limit), b) for a, b in self.covered[key] if b > limit]
                times = {
                    key: max((end for _, end in self.covered.get(key, [])), default=None)
                    for key in self.seeds
                }
            status = {
                "mode": "realtime", "source": self.base, "polled_at": str(UTCDateTime(now)), "errors": errors,
                "channels": {key: {"last_sample": str(UTCDateTime(value)) if value is not None else None,
                                   "age_seconds": round(now - value, 2) if value is not None else None}
                             for key, value in times.items()},
            }
            persist(self.directory / "acquisition.json", json.dumps(status, indent=2).encode())
            self.first_poll.set()
            retry = min(60, retry * 2) if errors else self.interval
            self.stop.wait(max(0, retry - (time.monotonic() - elapsed)))
