"""Read a local SDS archive as waves become available to the replay clock."""

from collections import defaultdict
from fnmatch import fnmatchcase
from functools import lru_cache
from hashlib import sha256

from obspy import Stream, UTCDateTime, read, read_inventory


class ArchiveReplay:
    def __init__(self, path, start, end, stations, profile, evaluation_start):
        self.path = path
        self.paths = defaultdict(list)
        self.channels = defaultdict(list)
        self.groups = defaultdict(list)
        self.profile = profile
        self.gap_start = evaluation_start + 900
        self.earliest = start
        self.latest = end
        self.start = UTCDateTime(start)
        self.end = UTCDateTime(end)
        dates = set()
        day = UTCDateTime(self.start.date)
        while day <= self.end:
            dates.add((f"{day.year:04d}", f"{day.julday:03d}"))
            day += 86400
        for path in sorted((self.path / "waveforms").glob("*/*/*/*/*")):
            parts = path.name.split(".")
            if len(parts) != 7 or parts[4] != "D" or tuple(parts[-2:]) not in dates:
                continue
            net, sta, _, channel = parts[:4]
            if (
                self.matches(net, stations["network"])
                and self.matches(sta, stations["stations_list"])
                and self.matches(channel, stations["channel"])
            ):
                self.paths[".".join(parts[:4])].append(path)
        self.metadata_files = set()
        for path in sorted((self.path / "inventory").glob("*.xml")):
            net, _, station = path.stem.partition(".")
            site = f"{net}.{station}"
            if not any(key.startswith(site + ".") for key in self.paths):
                continue
            self.metadata_files.add(path)
            inventory = read_inventory(str(path))
            for network in inventory:
                for station in network:
                    for channel in station:
                        key = f"{network.code}.{station.code}.{channel.location_code}.{channel.code}"
                        if key in self.paths:
                            self.channels[key].append(channel)
                            group = key[:-1]
                            if group not in self.groups[site]:
                                self.groups[site].append(group)
        priority = {"HH": 0, "EH": 1, "BH": 2}
        for groups in self.groups.values():
            groups.sort(key=lambda key: (priority.get(key[-2:], 3), key))
        if not self.groups:
            raise ValueError(f"No matching MiniSEED and StationXML streams in {self.path}")

    @staticmethod
    def matches(value, selector):
        patterns = selector.split(",") if isinstance(selector, str) else selector
        return any(fnmatchcase(value, pattern.strip()) for pattern in patterns)

    def fingerprint(self):
        files = self.metadata_files | {path for paths in self.paths.values() for path in paths}
        digest = sha256()
        for path in sorted(files):
            stat = path.stat()
            digest.update(f"{path.relative_to(self.path)}:{stat.st_size}:{stat.st_mtime_ns}\n".encode())
            if path in self.metadata_files:
                digest.update(path.read_bytes())
        return digest.hexdigest()

    def delivery_groups(self):
        groups = defaultdict(list)
        for site in sorted(self.groups):
            value = int.from_bytes(sha256(site.encode()).digest()[:2])
            delay = 0
            if self.profile == "disrupted":
                delay = {0: 20, 1: 45}.get(value % 10, 0)
            groups[delay].append(site)
        return dict(groups)

    @lru_cache(maxsize=384)
    def _read_chunk(self, key, chunk):
        start = UTCDateTime(max(self.earliest, chunk * 600))
        end = UTCDateTime(min(self.latest, (chunk + 1) * 600))
        stream = Stream()
        for path in self.paths[key]:
            stream += read(str(path), format="MSEED", starttime=start, endtime=end)
        return stream

    def window(self, group, start, end):
        """Return a trimmed copy, without exposing the archive after this window."""
        site = group.rsplit(".", 2)[0]
        if self.profile == "disrupted" and start < self.gap_start + 90 and end > self.gap_start:
            if sha256(site.encode()).digest()[2] % 10 < 2:
                return Stream()
        stream = Stream()
        for component in "ZNE12":
            key = group + component
            if key not in self.channels:
                continue
            for chunk in range(int(start // 600), int((end - 1e-6) // 600) + 1):
                cached = self._read_chunk(key, chunk)
                stream += cached.select(id=key).slice(
                    UTCDateTime(start), UTCDateTime(end - 1e-6), nearest_sample=False
                ).copy()
        return stream

    def metadata(self, key, timestamp):
        time = UTCDateTime(timestamp)
        candidates = (
            channel for channel in self.channels.get(key, ())
            if (channel.start_date is None or channel.start_date <= time)
            and (channel.end_date is None or time < channel.end_date)
        )
        return max(candidates, key=lambda channel: float(channel.start_date)
                   if channel.start_date is not None else -float("inf"), default=None)
