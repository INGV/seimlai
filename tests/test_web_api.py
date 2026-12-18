"""API contract checks with temporary workspaces; never execute seismic jobs."""

import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import yaml

from Interface.backend.services.catalog_watcher import EarthquakeItem
from Interface.backend.app import create_app


ROOT = Path(__file__).resolve().parents[1]


class WebAPITest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.previous_cwd = Path.cwd()
        self.addCleanup(os.chdir, self.previous_cwd)
        self.root = Path(self.temp.name)
        (self.root / "user_configuration").mkdir()
        (self.root / "case_studies").mkdir()
        self.path = self.root / "user_configuration/config.yaml"
        self.path.write_bytes((ROOT / "user_configuration/config.default.yaml").read_bytes())
        (self.path.parent / "config.default.yaml").write_bytes(self.path.read_bytes())
        for group, name, content in (
            ("hypoellipse", "grad.mod", "default model\n"),
            ("hypoellipse", "improved.cfg", "default parameters\n"),
            ("hypodd", "hypoDD.inc", "default hypoDD\n"),
            ("hypodd", "ph2dt.inc", "default ph2dt\n"),
            ("hypodd", "Dockerfile", "FROM default\n"),
        ):
            folder = self.path.parent / group
            folder.mkdir(exist_ok=True)
            (folder / name).write_text(content)
        os.chdir(self.root)
        # Polling is exercised separately by the existing watcher; keep API tests deterministic.
        self.watch = patch("Interface.backend.app.CatalogWatcher.start_watching")
        self.watch.start()
        self.addCleanup(self.watch.stop)
        self.app = create_app(str(self.path))
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def config(self):
        return self.client.get("/api/config").json()

    def test_startup_leaves_case_studies_empty(self):
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(list((self.root / "case_studies").iterdir()), [])
        self.assertEqual(self.app.state.config.config_path, self.path)
        self.assertEqual(self.path.read_bytes(), (ROOT / "user_configuration/config.default.yaml").read_bytes())

    def test_external_archive_keeps_case_files_and_outputs_local(self):
        from seimlai import download
        from seimlai.context import build_context, ensure_initial_directories
        from seimlai.main import STEPS, clean_archive, select_steps

        external = self.root / "external-data"
        archive = external / "archive"
        archive.mkdir(parents=True)
        (archive / "stations.csv").write_text("station metadata\n")
        request = self.config()
        request["data"]["case_study"]["personal_folder"] = str(external)
        saved = self.client.put("/api/config", json=request)
        self.assertEqual(saved.status_code, 200, saved.text)

        with TestClient(create_app(str(self.path))) as client:
            config = client.get("/api/config").json()["data"]["case_study"]
            self.assertEqual(config["personal_folder"], str(external))
            case_root = self.root.resolve() / "case_studies" / config["name"]
            local = case_root / "user_configuration/config.yaml"
            self.assertEqual(client.app.state.config.config_path, local.resolve())
            ctx = build_context(local)
            self.assertEqual(ctx.paths.root_dir, archive / "waveforms")
            self.assertEqual(ctx.paths.inventory_dir, archive / "inventory")
            self.assertEqual(ctx.paths.stations_csv_path, archive / "stations.csv")
            self.assertEqual(ctx.paths.output_base, case_root / "output")
            ensure_initial_directories(ctx)
            self.assertTrue(ctx.paths.output_base.is_dir())
            self.assertEqual(select_steps(STEPS, ctx, only_steps=["01"]), [])
            with patch.object(download, "_run") as run:
                download.run(ctx)
                run.assert_not_called()
            clean_archive(ctx)
            self.assertEqual(set(external.rglob("*")), {archive, archive / "stations.csv"})

    def test_config_save_preserves_comments_and_rejects_stale_edit(self):
        current = self.config()
        current["data"]["model"]["p_threshold"] = 0.6
        saved = self.client.put("/api/config", json=current)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertIn("#threshold decision for P-wave", self.path.read_text())
        self.assertEqual(saved.json()["data"]["model"]["p_threshold"], 0.6)
        self.assertNotEqual(saved.json()["version"], current["version"])
        self.assertEqual(self.client.put("/api/config", json=current).status_code, 409)

    def test_invalid_config_does_not_change_disk_or_memory(self):
        current = self.config()
        previous = self.path.read_bytes()
        for mutate in (
            lambda data: data["geography"].update(minlatitude=95),
            lambda data: data["model"].update(p_threshold=1.5),
            lambda data: data["model"].update(batch_size="oops"),
            lambda data: data.pop("dates"),
        ):
            request = copy.deepcopy(current)
            mutate(request["data"])
            response = self.client.put("/api/config", json=request)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(self.path.read_bytes(), previous)
            self.assertEqual(self.app.state.config.data, current["data"])

    def test_pipeline_modes_and_busy_guard(self):
        version = self.config()["version"]
        with patch.object(self.app.state.pipeline, "run_workflow_async", return_value=True) as run:
            self.assertEqual(self.client.post("/api/pipeline/run", json={"mode": "continue", "version": version}).status_code, 200)
            self.assertEqual(run.call_args.kwargs["from_step"], "04")
            self.client.post("/api/pipeline/run", json={"mode": "single", "step": "03", "version": version})
            self.assertEqual(run.call_args.kwargs["only_steps"], ["03"])
            self.assertEqual(self.client.post("/api/pipeline/run", json={"version": "stale"}).status_code, 409)
            self.assertEqual(run.call_count, 2)
        self.assertEqual(self.client.post("/api/pipeline/run", json={"mode": "utility", "command": "anything", "version": version}).status_code, 422)
        self.assertEqual(self.client.post("/api/pipeline/run", json={"step": "99", "version": version}).status_code, 422)
        current = self.config()
        self.app.state.pipeline.is_running = True
        self.assertEqual(self.client.post("/api/pipeline/run", json={"version": version}).status_code, 409)
        self.assertEqual(self.client.put("/api/config", json=current).status_code, 409)
        self.app.state.pipeline.is_running = False

    def test_catalog_selection_is_per_request_and_json_has_no_nan(self):
        watcher = self.app.state.watcher
        watcher.catalogs["hypodd"] = [EarthquakeItem("1", 42.5, 13.1, 7.2, float("nan"), None, "hypodd")]
        response = self.client.get("/api/catalogs/hypodd")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["events"][0]["magnitude"])
        self.assertEqual(watcher.active_source, "gamma")
        self.assertEqual(self.client.get("/api/catalogs/gamma").json()["events"], [])

    def test_streaming_catalog_displays_latest_revision_for_active_case(self):
        case = self.config()["data"]["case_study"]["name"]
        replay = self.root / "case_studies" / case / "output" / "replay"
        session = replay / "norcia"
        session.mkdir(parents=True)
        (session / "manifest.yaml").write_text("mode: replay\n")
        (session / "catalog.csv").write_text(
            "event_id,revision,method,origin_utc,published_utc,latitude,longitude,depth_km,magnitude,picks\n"
            "1,4,HypoDD,2016-10-29T06:00:00Z,2016-10-29T06:02:00Z,42.80,13.11,7.2,,12\n"
        )
        (replay / "outside").symlink_to(self.root, target_is_directory=True)
        self.assertEqual(self.client.get("/api/streaming").json(), [{"mode": "replay", "name": "norcia"}])
        catalog = self.client.get("/api/streaming/replay/norcia")
        self.assertEqual(catalog.status_code, 200, catalog.text)
        self.assertEqual(catalog.json()["events"][0]["revision"], 4)
        self.assertEqual(catalog.json()["events"][0]["source"], "HypoDD")
        self.assertEqual(self.client.get("/api/streaming/replay/outside").status_code, 404)

    def test_model_file_versioning_and_backup(self):
        saved = self.client.put("/api/config", json=self.config())
        self.assertEqual(saved.status_code, 200, saved.text)
        path = "/api/files/hypoellipse/grad.mod"
        current = self.client.get(path).json()
        current["content"] = "model one\n"
        result = self.client.put(path, json=current)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.client.put(path, json=current).status_code, 409)
        next_update = result.json()
        next_update["content"] = "model two\n"
        self.assertEqual(self.client.put(path, json=next_update).status_code, 200)
        local = self.app.state.config.config_path.parent
        self.assertEqual((local / "hypoellipse/grad.mod.bak").read_text(), "model one\n")
        self.assertEqual((self.path.parent / "hypoellipse/grad.mod").read_text(), "default model\n")
        self.assertEqual(self.client.get("/api/files/unknown/file").status_code, 404)
        self.assertEqual(self.client.get("/api/files/hypodd/.hidden").status_code, 404)

    def test_case_selection_and_dirty_version(self):
        current = self.config()
        target = self.root / "case_studies/other"
        target.mkdir(parents=True)
        response = self.client.post("/api/cases/select", json={"path": str(target), "version": current["version"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["case_study"]["name"], "other")
        self.assertEqual(yaml.safe_load(self.path.read_text())["case_study"]["personal_folder"], "case_studies/other")
        self.assertTrue((target / ".seimlai-config.yaml").exists())
        self.assertEqual(self.client.post("/api/cases/select", json={"path": str(self.root), "version": response.json()["version"]}).status_code, 404)

    def test_case_files_and_pipeline_follow_active_case(self):
        saved = self.client.put("/api/config", json=self.config())
        self.assertEqual(saved.status_code, 200, saved.text)
        first = self.app.state.config.config_path
        path = "/api/files/hypoellipse/grad.mod"
        original_file = self.client.get(path).json()
        update = {**original_file, "content": "first case model\n"}
        self.assertEqual(self.client.put(path, json=update).status_code, 200)
        target = self.root / "case_studies/other"
        target.mkdir(parents=True)
        selected = self.client.post("/api/cases/select", json={"path": str(target), "version": self.config()["version"]})
        self.assertEqual(selected.status_code, 200, selected.text)
        second = target.resolve() / "user_configuration/config.yaml"
        self.assertEqual(self.app.state.config.config_path, second)
        self.assertEqual(self.app.state.watcher.config_path, str(second))
        self.assertTrue((second.parent / "hypodd/Dockerfile").is_file())
        self.assertTrue((second.parent / "config.default.yaml").is_file())
        self.assertEqual(self.client.get(path).json()["content"], "default model\n")
        self.assertEqual(self.client.put(path, json=original_file).status_code, 409)
        with patch.object(self.app.state.pipeline, "run_workflow_async", return_value=True) as run:
            response = self.client.post("/api/pipeline/run", json={"version": selected.json()["version"]})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(run.call_args.args[0], str(second))
        response = self.client.post("/api/cases/select", json={"path": str(first.parent.parent), "version": self.config()["version"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(path).json()["content"], "first case model\n")

    def test_new_case_defaults_do_not_activate_until_saved(self):
        current = self.config()
        current["data"]["model"]["p_threshold"] = 0.7
        saved = self.client.put("/api/config", json=current)
        self.assertEqual(saved.status_code, 200, saved.text)
        defaults = self.client.get("/api/config/defaults").json()
        self.assertEqual(defaults["model"]["p_threshold"], 0.5)
        self.assertEqual(self.config()["data"]["model"]["p_threshold"], 0.7)
        request = {"data": defaults, "version": saved.json()["version"], "new_case": True}
        self.assertEqual(self.client.put("/api/config", json=request).status_code, 422)
        request["data"]["case_study"]["name"] = "new-study"
        result = self.client.put("/api/config", json=request)
        self.assertEqual(result.status_code, 200, result.text)
        local = self.root.resolve() / "case_studies/new-study/user_configuration"
        self.assertEqual(self.app.state.config.config_path, local / "config.yaml")
        self.assertEqual((local / "hypoellipse/grad.mod").read_text(), "default model\n")
        self.assertIn("#threshold decision for P-wave", (local / "config.yaml").read_text())
        with TestClient(create_app(str(self.path))) as client:
            self.assertEqual(client.app.state.config.config_path, local / "config.yaml")

    def test_select_case_prefers_local_config_and_preserves_files(self):
        target = self.root / "case_studies/local"
        local = target / "user_configuration"
        (local / "hypodd").mkdir(parents=True)
        data = self.config()["data"]
        data["case_study"]["name"] = "local"
        data["model"]["p_threshold"] = 0.8
        (local / "config.yaml").write_text(yaml.safe_dump(data))
        (local / "hypodd/hypoDD.inc").write_text("custom include\n")
        (target / ".seimlai-config.yaml").write_bytes(self.path.read_bytes())
        response = self.client.post("/api/cases/select", json={"path": str(target), "version": self.config()["version"]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["model"]["p_threshold"], 0.8)
        self.assertEqual((local / "hypodd/hypoDD.inc").read_text(), "custom include\n")
        self.assertTrue((local / "hypodd/ph2dt.inc").exists())

    def test_location_stages_read_case_templates_and_dockerfile(self):
        from seimlai.context import build_context
        from seimlai import hypodd, hypoellipse_check

        ctx = build_context(self.app.state.config.config_path)
        local = ctx.config_path.parent
        (local / "hypoellipse/grad.mod").write_text("case velocity model\n")
        input_dir = ctx.paths.hypoellipse_input_dir
        input_dir.mkdir(parents=True)
        (input_dir / hypoellipse_check.PHS_NAME).write_text("phases\n")
        (input_dir / hypoellipse_check.STATIONS_NAME).write_text("stations\n")
        with patch.object(hypoellipse_check, "_create_alias_inputs"), patch.object(hypoellipse_check, "_enable_printer_output"):
            hypoellipse_check._prepare_run_dir(ctx)
        self.assertEqual((input_dir / "grad.mod").read_text(), "case velocity model\n")
        for path in (ctx.paths.dd_output_file, ctx.paths.dd_station_file, ctx.paths.dd_dtcc_file):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("input\n")
        with patch.object(hypodd, "_require_file", wraps=hypodd._require_file) as require:
            hypodd._prepare_run_dirs(ctx)
        required_paths = {call.args[0] for call in require.call_args_list}
        for name in ("hypoDD.inc", "ph2dt.inc", "Dockerfile"):
            self.assertIn(local / "hypodd" / name, required_paths)
        dockerfile = local / "hypodd/Dockerfile"
        first_image = hypodd._derived_image_name("hypodd:test", "ph2dt", "include", dockerfile)
        dockerfile.write_text("FROM changed\n")
        second_image = hypodd._derived_image_name("hypodd:test", "ph2dt", "include", dockerfile)
        self.assertNotEqual(first_image, second_image)

    def test_websocket_and_cross_origin_write(self):
        with self.client.websocket_connect("/api/live") as socket:
            message = socket.receive_json()
            self.assertEqual(len(message["steps"]), 5)
            self.assertFalse(message["running"])
            json.dumps(message, allow_nan=False)
        response = self.client.post("/api/pipeline/stop", headers={"origin": "https://unrelated.example"})
        self.assertEqual(response.status_code, 403)

    def test_static_frontend_deep_links_do_not_hide_missing_api_routes(self):
        dist = self.root / "Interface/frontend/dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "cesium").mkdir()
        (dist / "index.html").write_text("<html>SeiMLAI frontend</html>")
        (dist / "cesium/worker.js").write_text("// Cesium worker")
        with TestClient(create_app(str(self.path), frontend_dir=dist)) as client:
            self.assertIn("SeiMLAI frontend", client.get("/app").text)
            self.assertEqual(client.get("/cesium/worker.js").status_code, 200)
            self.assertEqual(client.get("/api/not-an-endpoint").status_code, 404)


if __name__ == "__main__":
    unittest.main()
