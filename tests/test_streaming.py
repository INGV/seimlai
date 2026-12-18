import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from obspy import Trace, UTCDateTime

from Interface.backend.services.config_service import _update_yaml_values
from seimlai.cc_dd import write_with_gpu_retry
from seimlai.context import load_config, validate_config
from seimlai.hypodd import finished_without_cluster
from seimlai.streaming.__main__ import deadlines, live_deadlines
from seimlai.streaming.live import available_parts, merge_coverage
from seimlai.streaming.relocation import eligible_clusters
from seimlai.streaming.state import SessionState


class ReplayStateTest(unittest.TestCase):
    def test_live_holdback_and_late_data_have_separate_deadlines(self):
        settings = {"picking_step_seconds": 10, "association_interval_seconds": 10}
        schedule = list(live_deadlines(100, 160, 35, 40, settings, [0, 10, 60], 120, 0))
        self.assertIn((215, 0, 95, 0), schedule)
        self.assertIn((275, 0, 95, 60), schedule)
        self.assertIn((220, 1, 100, 0), schedule)
        self.assertEqual(schedule, sorted(schedule))

    def test_fdsn_overlapping_packets_keep_only_uncovered_samples(self):
        trace = Trace(np.arange(20, dtype=np.int32), {
            "network": "IV", "station": "NRCA", "channel": "HHZ",
            "starttime": UTCDateTime(100), "sampling_rate": 10,
        })
        covered = merge_coverage([(100.0, 100.3), (100.3, 100.5), (101.0, 101.5)], 0.05)
        parts = list(available_parts(trace, covered))
        self.assertEqual([part.data.tolist() for part in parts], [list(range(5, 10)), list(range(15, 20))])
        self.assertFalse(list(available_parts(trace, [(100, 102)])))

    def test_relocation_uses_shared_observations_and_rejects_stale_members(self):
        station = {"stream": "IV.NRCA..HH", "site": "IV.NRCA", "phase": "p",
                   "time": 110, "prob": 0.9, "latitude": 42.8, "longitude": 13.1}
        baseline = {"origin": 100, "latitude": 42.8, "longitude": 13.1, "depth_km": 10}
        events = [
            {"event_id": index, "revision": 1, "solution": {**baseline, "latitude": latitude}, "picks": [station]}
            for index, latitude in enumerate((42.8, 42.81, 43.1), 1)
        ]
        config = {
            "ph2dt": {"min_links": 1, "min_observations": 1, "max_observations": 2, "min_weight": 0,
                      "max_dist_km": 100, "max_sep_km": 3},
            "relocation": {"obsct": 1, "ipha": 3, "max_dist_km": 100},
        }
        self.assertEqual(eligible_clusters(events, config), [events[:2]])
        events[1]["picks"] = [{**station, "epoch": "2016-10-29"}]
        self.assertEqual(eligible_clusters(events, config), [])
        with tempfile.TemporaryDirectory() as directory:
            state = SessionState(Path(directory) / "state.sqlite")
            try:
                with state.db:
                    state.db.executemany("INSERT INTO events VALUES (?, 1, 100, 1)", [(1,), (2,)])
                    state.db.executemany("INSERT INTO revisions VALUES (?, 1, '{}', 100, 101)", [(1,), (2,)])
                self.assertTrue(state.begin_relocation("pair", events[:2]))
                with state.db:
                    state.db.execute("UPDATE events SET revision = 2 WHERE event_id = 2")
                self.assertEqual(state.finish_relocation("pair", {1: baseline, 2: baseline}, 130, 1), "stale")
                self.assertEqual(state.relocation_latest(), {})
                with state.db:
                    state.db.execute("UPDATE events SET revision = 1 WHERE event_id = 2")
                self.assertTrue(state.begin_relocation("collapsed", events[:2]))
                self.assertEqual(state.finish_relocation("collapsed", {}, 135, 1), "quality_rejected")
            finally:
                state.db.close()

    def test_empty_hypodd_output_needs_an_explicit_completed_solver_result(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "hypoDD.reloc"
            path.touch()
            log = path.with_name("hypoDD.stdout")
            log.write_text("Cluster has less than 2 events.\n")
            self.assertFalse(finished_without_cluster(path))
            log.write_text("Cluster has less than 2 events.\nProgram hypoDD finished.\n")
            self.assertTrue(finished_without_cluster(path))

    def test_revision_and_job_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite"
            state = SessionState(path)
            arrivals = [
                {"stream": site + "..HH", "site": site, "time": time, "phase": phase}
                for site, time, phase in (("XX.A", 10, "p"), ("XX.A", 11, "s"), ("XX.B", 12, "p"))
            ]
            state.record_window(30, 0, arrivals, 0.1)
            state.record_window(40, 0, [{**arrivals[0], "time": 10.02}], 0.1)
            picks = state.picks_between(0, 29)
            self.assertEqual(len(picks), 3)
            candidate = {"origin": 9, "latitude": 42.8, "longitude": 13.1,
                         "depth_km": 10, "magnitude": None, "pick_ids": [1, 2]}
            state.record_tick(30, picks, [candidate], 180, (1, 1), 0.2, 31)
            first = state.claim_job()
            state.record_tick(40, picks, [{**candidate, "pick_ids": [1, 2, 3]}], 180, (1, 1), 0.2, 41)
            state.finish_job(first, "done", {"origin": 9}, 42, 0.3)
            self.assertEqual(state.db.execute("SELECT status FROM hypoellipse_jobs WHERE revision = 1").fetchone()[0],
                             "stale")
            current = state.claim_job()
            self.assertEqual((current["event_id"], current["revision"]), (1, 2))
            state.db.close()

            state = SessionState(path)
            try:
                state.recover_jobs()
                self.assertEqual(state.claim_job()["revision"], 2)
                self.assertTrue(state.tick_done(40))
                catalog = path.with_name("catalog.csv")
                state.export_catalog(catalog, 0, 60)
                with catalog.open(newline="") as file:
                    row, = csv.DictReader(file)
                self.assertEqual((row["event_id"], row["revision"], row["method"]), ("1", "2", "GaMMA"))
            finally:
                state.db.close()

    def test_late_window_is_processed_after_ordinary_window(self):
        settings = {"picking_step_seconds": 10, "association_interval_seconds": 10}
        schedule = list(deadlines(100, 160, 35, 40, settings, [0, 20]))
        self.assertIn((95, 0, 95, 0), schedule)
        self.assertIn((115, 0, 95, 20), schedule)
        self.assertEqual(schedule, sorted(schedule))
        self.assertLess(schedule.index((115, 0, 95, 20)), schedule.index((120, 1, 120, 0)))

    def test_streaming_configuration_and_legacy_gpu_values(self):
        path = Path(__file__).resolve().parents[1] / "user_configuration" / "config.default.yaml"
        data = load_config(path)
        data["streaming"] = {"association_interval_seconds": 10}
        text = _update_yaml_values(path.read_text(), data)
        self.assertIn("association_interval_seconds: 10", text)
        for mode in ("auto", True, False):
            data["cc_dd"]["use_gpu"] = mode
            validate_config(data)
        for mode in ("false", 1, None):
            data["cc_dd"]["use_gpu"] = mode
            with self.assertRaisesRegex(ValueError, "cc_dd.use_gpu"):
                validate_config(data)

    def test_cc_auto_retries_and_uses_cpu_after_gpu_memory_exhaustion(self):
        config = {"use_gpu": "auto", "gpu_batch_size": 8}
        with patch("seimlai.cc_dd.write_measurements", side_effect=[
            torch.OutOfMemoryError("first"), torch.OutOfMemoryError("second"), {"written_pairs": 1},
        ]) as writer, patch("torch.cuda.empty_cache"):
            result = write_with_gpu_retry(Path("dt.cc"), [], {}, None, None, config, 1.73, torch.device("cuda"))
        self.assertEqual(result, {"written_pairs": 1})
        self.assertEqual(writer.call_args_list[1].args[5]["gpu_batch_size"], 4)
        self.assertEqual(len(writer.call_args_list[2].args), 7)
        self.assertEqual(config["gpu_batch_size"], 8)
