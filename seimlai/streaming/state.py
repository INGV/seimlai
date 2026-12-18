"""Persist replay progress, event identity, and location jobs per session."""

import csv
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile


class SessionState:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS windows (
                ends INTEGER, delay INTEGER, picks INTEGER, elapsed REAL, PRIMARY KEY (ends, delay)
            );
            CREATE TABLE IF NOT EXISTS picks (
                pick_id INTEGER PRIMARY KEY, stream TEXT, phase TEXT, time REAL, data TEXT
            );
            CREATE INDEX IF NOT EXISTS picks_time ON picks(time);
            CREATE INDEX IF NOT EXISTS picks_identity ON picks(stream, phase, time);
            CREATE TABLE IF NOT EXISTS window_sites (
                ends INTEGER, site TEXT, PRIMARY KEY (ends, site)
            );
            CREATE TABLE IF NOT EXISTS ticks (
                time INTEGER PRIMARY KEY, picks INTEGER, elapsed REAL, published REAL
            );
            CREATE TABLE IF NOT EXISTS events (
                event_id INTEGER PRIMARY KEY, revision INTEGER, origin REAL, active INTEGER DEFAULT 1
            );
            CREATE INDEX IF NOT EXISTS event_origin ON events(origin);
            CREATE TABLE IF NOT EXISTS revisions (
                event_id INTEGER REFERENCES events, revision INTEGER, data TEXT, observed INTEGER,
                published REAL, PRIMARY KEY (event_id, revision)
            );
            CREATE TABLE IF NOT EXISTS event_changes (
                tick INTEGER, kind TEXT, parents TEXT, children TEXT
            );
            CREATE TABLE IF NOT EXISTS hypoellipse_jobs (
                event_id INTEGER, revision INTEGER, status TEXT, data TEXT, published REAL, elapsed REAL,
                PRIMARY KEY (event_id, revision),
                FOREIGN KEY (event_id, revision) REFERENCES revisions
            );
            CREATE TABLE IF NOT EXISTS runs (
                run_id INTEGER PRIMARY KEY, started REAL, complete INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS relocation_jobs (
                job_id TEXT PRIMARY KEY, status TEXT, detail TEXT, published REAL, elapsed REAL
            );
            CREATE TABLE IF NOT EXISTS relocation_members (
                job_id TEXT REFERENCES relocation_jobs, event_id INTEGER, revision INTEGER,
                PRIMARY KEY (job_id, event_id),
                FOREIGN KEY (event_id, revision) REFERENCES revisions
            );
            CREATE TABLE IF NOT EXISTS relocation_solutions (
                job_id TEXT, event_id INTEGER, data TEXT, PRIMARY KEY (job_id, event_id),
                FOREIGN KEY (job_id, event_id) REFERENCES relocation_members
            );
        """)

    def begin_run(self, wall_time):
        with self.db:
            return self.db.execute("INSERT INTO runs(started) VALUES (?)", (wall_time,)).lastrowid

    def complete_run(self, run_id):
        with self.db:
            self.db.execute("UPDATE runs SET complete = 1 WHERE run_id = ?", (run_id,))

    def window_done(self, end, delay):
        return self.db.execute("SELECT 1 FROM windows WHERE ends = ? AND delay = ?", (end, delay)).fetchone()

    def tick_done(self, tick):
        return self.db.execute("SELECT 1 FROM ticks WHERE time = ?", (tick,)).fetchone()

    def last_progress(self):
        return self.db.execute("""
            SELECT MAX(time) FROM (
                SELECT MAX(ends + delay) AS time FROM windows UNION ALL SELECT MAX(time) FROM ticks
            )
        """).fetchone()[0]

    def covered_sites(self, end):
        return {row[0] for row in self.db.execute("SELECT site FROM window_sites WHERE ends = ?", (end,))}

    def record_window(self, end, delay, picks, elapsed, usable_sites=()):
        with self.db:
            for pick in picks:
                # A peak can shift slightly when the same arrival falls on a window boundary.
                existing = self.db.execute("""
                    SELECT pick_id FROM picks
                    WHERE stream = ? AND phase = ? AND time BETWEEN ? AND ?
                    ORDER BY ABS(time - ?), pick_id LIMIT 1
                """, (pick["stream"], pick["phase"], pick["time"] - 0.1,
                      pick["time"] + 0.1, pick["time"])).fetchone()
                if existing is None:
                    self.db.execute("INSERT INTO picks(stream, phase, time, data) VALUES (?, ?, ?, ?)",
                                    (pick["stream"], pick["phase"], pick["time"],
                                     json.dumps({**pick, "available_at": end + delay})))
            self.db.execute("INSERT INTO windows VALUES (?, ?, ?, ?)", (end, delay, len(picks), elapsed))
            self.db.executemany("INSERT OR IGNORE INTO window_sites VALUES (?, ?)",
                                ((end, site) for site in usable_sites))

    def picks_between(self, start, end):
        return [
            {"pick_id": row["pick_id"], **json.loads(row["data"])}
            for row in self.db.execute(
                "SELECT pick_id, data FROM picks WHERE time >= ? AND time < ? ORDER BY time, pick_id", (start, end)
            )
        ]

    def observations(self, event):
        return [
            json.loads(self.db.execute("SELECT data FROM picks WHERE pick_id = ?", (pick_id,)).fetchone()[0])
            for pick_id in event["pick_ids"]
        ]

    def record_tick(self, tick, picks, events, lookback, hypo_min, elapsed, publication):
        previous = {
            row["event_id"]: (row["revision"], json.loads(row["data"]))
            for row in self.db.execute("""
                SELECT e.event_id, e.revision, r.data FROM events AS e
                JOIN revisions AS r USING (event_id, revision)
                WHERE e.active AND e.origin >= ?
            """, (tick - lookback - 60,))
        }
        matches = defaultdict(dict)
        reverse = defaultdict(set)
        for index, event in enumerate(events):
            ids = set(event["pick_ids"])
            for event_id, (_, old) in previous.items():
                shared = len(ids.intersection(old["pick_ids"]))
                if shared >= 2 and abs(event["origin"] - old["origin"]) <= 5:
                    matches[index][event_id] = shared
                    reverse[event_id].add(index)

        with self.db:
            visited = set()
            for index in range(len(events)):
                if index in visited:
                    continue
                members = {index}
                parents = set(matches[index])
                queue = list(parents)
                for parent in queue:
                    for member in reverse[parent] - members:
                        members.add(member)
                        for related in matches[member].keys() - parents:
                            parents.add(related)
                            queue.append(related)
                visited.update(members)
                if len(members) > 1 and len(parents) > 1:
                    self._record_change(tick, "ambiguous", parents, [])
                elif len(members) == 1 and len(parents) > 1:
                    primary = min(parents, key=lambda parent: (-matches[index][parent], parent))
                    self._store_event(primary, events[index], previous, tick, publication, hypo_min)
                    for parent in parents - {primary}:
                        self.db.execute("UPDATE events SET active = 0 WHERE event_id = ?", (parent,))
                        self._supersede_pending(parent)
                    self._record_change(tick, "merge", parents, [primary])
                elif len(members) > 1:
                    parent = next(iter(parents))
                    primary = min(members, key=lambda member: (-matches[member][parent], member))
                    children = [
                        self._store_event(parent if member == primary else None, events[member], previous,
                                          tick, publication, hypo_min)
                        for member in sorted(members)
                    ]
                    self._record_change(tick, "split", parents, children)
                else:
                    self._store_event(next(iter(parents), None), events[index], previous,
                                      tick, publication, hypo_min)
            self.db.execute("INSERT INTO ticks VALUES (?, ?, ?, ?)", (tick, len(picks), elapsed, publication))

    def _record_change(self, tick, kind, parents, children):
        self.db.execute("INSERT INTO event_changes VALUES (?, ?, ?, ?)",
                        (tick, kind, json.dumps(sorted(parents)), json.dumps(sorted(children))))

    def _store_event(self, event_id, candidate, previous, tick, publication, hypo_min):
        if event_id is None:
            event_id = self.db.execute("INSERT INTO events(revision, origin) VALUES (1, ?)",
                                       (candidate["origin"],)).lastrowid
            revision = 1
        else:
            current, old = previous[event_id]
            if old["pick_ids"] == candidate["pick_ids"] and all(
                abs(old[key] - candidate[key]) < tolerance
                for key, tolerance in (("origin", 0.05), ("latitude", 0.0001),
                                       ("longitude", 0.0001), ("depth_km", 0.02))
            ):
                return event_id
            revision = current + 1
            self.db.execute("UPDATE events SET revision = ?, origin = ? WHERE event_id = ?",
                            (revision, candidate["origin"], event_id))
            self._supersede_pending(event_id)
        self.db.execute("INSERT INTO revisions VALUES (?, ?, ?, ?, ?)",
                        (event_id, revision, json.dumps(candidate), tick, publication))
        if hypo_min is not None:
            observations = self.observations(candidate)
            phases = Counter(phase for _, phase in {(pick["site"], pick["phase"]) for pick in observations})
            if phases["p"] >= hypo_min[0] and phases["s"] >= hypo_min[1]:
                self.db.execute("INSERT INTO hypoellipse_jobs(event_id, revision, status) VALUES (?, ?, 'pending')",
                                (event_id, revision))
        return event_id

    def _supersede_pending(self, event_id):
        self.db.execute("UPDATE hypoellipse_jobs SET status = 'superseded' WHERE event_id = ? AND status = 'pending'",
                        (event_id,))

    def recover_jobs(self, retry_failures=False):
        with self.db:
            statuses = ("running", "failed") if retry_failures else ("running", "running")
            self.db.execute("""
                UPDATE hypoellipse_jobs AS j SET status = CASE WHEN EXISTS (
                    SELECT 1 FROM events AS e
                    WHERE e.event_id = j.event_id AND e.revision = j.revision AND e.active
                ) THEN 'pending' ELSE 'superseded' END WHERE status IN (?, ?)
            """, statuses)

    def claim_job(self):
        job = self.db.execute("""
            SELECT j.event_id, j.revision, r.data FROM hypoellipse_jobs AS j
            JOIN revisions AS r USING (event_id, revision)
            WHERE j.status = 'pending' ORDER BY r.observed, j.event_id LIMIT 1
        """).fetchone()
        if job is not None:
            with self.db:
                self.db.execute("UPDATE hypoellipse_jobs SET status = 'running' WHERE event_id = ? AND revision = ?",
                                (job["event_id"], job["revision"]))
        return job

    def finish_job(self, job, status, result, publication, elapsed):
        with self.db:
            current = self.db.execute(
                "SELECT 1 FROM events WHERE event_id = ? AND revision = ? AND active",
                (job["event_id"], job["revision"]),
            ).fetchone()
            if current is None and status == "done":
                status = "stale"
            self.db.execute("""
                UPDATE hypoellipse_jobs SET status = ?, data = ?, published = ?, elapsed = ?
                WHERE event_id = ? AND revision = ?
            """, (status, json.dumps(result), publication, elapsed, job["event_id"], job["revision"]))

    def relocation_candidates(self, before):
        return [
            {"event_id": row["event_id"], "revision": row["revision"], "solution": json.loads(row["solution"]),
             "picks": self.observations(json.loads(row["picks"]))}
            for row in self.db.execute("""
                SELECT e.event_id, e.revision, h.data AS solution, r.data AS picks
                FROM events AS e JOIN revisions AS r USING (event_id, revision)
                JOIN hypoellipse_jobs AS h USING (event_id, revision)
                WHERE e.active AND h.status = 'done' AND e.origin < ?
                ORDER BY e.origin, e.event_id
            """, (before,))
        ]

    def begin_relocation(self, job_id, events, retry_failed=False):
        with self.db:
            row = self.db.execute("SELECT status FROM relocation_jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row:
                status = row[0]
                if status != "interrupted" and not (retry_failed and status == "failed"):
                    return False
                self.db.execute("UPDATE relocation_jobs SET status = 'running' WHERE job_id = ?", (job_id,))
            else:
                self.db.execute("INSERT INTO relocation_jobs(job_id, status) VALUES (?, 'running')", (job_id,))
                self.db.executemany("INSERT INTO relocation_members VALUES (?, ?, ?)", (
                    (job_id, event["event_id"], event["revision"]) for event in events
                ))
        return True

    def recover_relocations(self):
        with self.db:
            self.db.execute("UPDATE relocation_jobs SET status = 'interrupted' WHERE status = 'running'")

    def finish_relocation(self, job_id, results, published, elapsed, error=None):
        with self.db:
            changed = self.db.execute("""
                SELECT 1 FROM relocation_members AS m JOIN events AS e USING (event_id)
                WHERE m.job_id = ? AND (NOT e.active OR e.revision != m.revision) LIMIT 1
            """, (job_id,)).fetchone()
            if error is not None:
                status = "failed"
            elif changed:
                status = "stale"
            else:
                status = "done" if results else "quality_rejected"
            self.db.execute("""
                UPDATE relocation_jobs SET status = ?, detail = ?, published = ?, elapsed = ? WHERE job_id = ?
            """, (status, error, published, elapsed, job_id))
            self.db.executemany("INSERT INTO relocation_solutions VALUES (?, ?, ?)",
                                ((job_id, event_id, json.dumps(result)) for event_id, result in results.items()))
        return status

    def relocation_latest(self):
        solutions = {}
        for row in self.db.execute("""
            SELECT s.event_id, s.data, j.published FROM relocation_solutions AS s
            JOIN relocation_jobs AS j USING (job_id)
            WHERE j.status = 'done' AND NOT EXISTS (
                SELECT 1 FROM relocation_members AS m JOIN events AS e USING (event_id)
                WHERE m.job_id = j.job_id AND (NOT e.active OR e.revision != m.revision)
            )
            ORDER BY j.published, j.job_id
        """):
            solutions[row["event_id"]] = (json.loads(row["data"]), row["published"])
        return solutions

    def export_catalog(self, path, start, end):
        relocations = self.relocation_latest()
        rows = self.db.execute("""
            SELECT e.event_id, e.revision, r.data, r.published,
                   j.data AS hypo, j.published AS hypo_published
            FROM events AS e JOIN revisions AS r USING (event_id, revision)
            LEFT JOIN hypoellipse_jobs AS j ON j.event_id = e.event_id
                AND j.revision = e.revision AND j.status = 'done'
            WHERE e.active AND e.origin >= ? AND (? IS NULL OR e.origin < ?) ORDER BY e.origin, e.event_id
        """, (start, end, end))
        with NamedTemporaryFile(mode="w", newline="", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            try:
                writer = csv.writer(handle)
                writer.writerow(("event_id", "revision", "method", "origin_utc", "published_utc",
                                 "latitude", "longitude", "depth_km", "magnitude", "picks"))
                for row in rows:
                    gamma = json.loads(row["data"])
                    hypo = json.loads(row["hypo"]) if row["hypo"] else None
                    located = hypo is not None and "origin" in hypo
                    event = hypo if located else gamma
                    method = "HypoEllipse" if located else "GaMMA"
                    published = row["hypo_published"] if located else row["published"]
                    if row["event_id"] in relocations:
                        event, published = relocations[row["event_id"]]
                        method = "HypoDD"
                    writer.writerow((
                        row["event_id"], row["revision"], method,
                        datetime.fromtimestamp(event["origin"], timezone.utc).isoformat(),
                        datetime.fromtimestamp(published, timezone.utc).isoformat(),
                        event["latitude"], event["longitude"], event["depth_km"],
                        gamma["magnitude"], len(gamma["pick_ids"]),
                    ))
                handle.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
