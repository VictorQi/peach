"""在独立账本和本地回环中核对诊断、手动反馈和导出回执。"""
from contextlib import ExitStack
import io
import json
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import zipfile

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from peach import (diagnostic_exports, error_reporting, feedback_github, feedback_r2, native_stream,
                   routes_api, routes_configuration, routes_feedback, scraping_diagnostics, settings_file,
                   startup_diagnostics, support_bundle, web_activity)
from peach.config import PeachSettings
from peach.routes_api import require_auth
from peach.settings_file import PeachConfig
from peach.web_contract import WebContract
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_diagnostics, native_calls
from support.native_stream import link_directory, playback_module, playback_sample

LOCAL = "http://127.0.0.1"
EXPORTS = "/api/diagnostics/exports"
SCRAPING = {"kind": "scraping", "codes": "DEMO-001"}


class DiagnosticExportTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = PeachConfig(self.root, self.root / "config.toml", present=True)
        self.contract = WebContract(fresh_ledger(self.root))
        self.addCleanup(self.contract.stop_background_jobs)
        self.exports = diagnostic_exports.DiagnosticExports(self.config, runs=self.contract.task_runs)
        app = FastAPI()
        app.state.web_contract = self.contract
        app.state.diagnostic_exports = self.exports
        app.dependency_overrides[require_auth] = lambda: {}
        app.include_router(routes_configuration.router)
        self.local = self.enterContext(TestClient(app, base_url=LOCAL, client=("127.0.0.1", 6001)))
        self.remote = self.enterContext(TestClient(app, base_url=LOCAL, client=("192.0.2.55", 6002)))

    def start(self):
        response = self.local.post(EXPORTS, json=SCRAPING)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["job_id"]

    def finish(self, status):
        thread = self.exports.job.thread
        thread.join(10)
        self.assertFalse(thread.is_alive())
        snapshot = self.local.get(EXPORTS).json()
        self.assertEqual(snapshot["status"], status, snapshot)
        with self.contract.read_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM task_run WHERE task_key='diagnostic-export' "
                                        "AND status IN ('running','pending')").fetchone()[0], 0)
        self.assertFalse(list(self.exports.root.glob("*.part")))
        return snapshot

    def test_the_download_window_ends_exactly_one_hour_after_completion(self):
        with patch.object(diagnostic_exports, "monotonic", return_value=100) as clock:
            identity = self.start()
            url = self.finish("complete")["download_url"]
            clock.return_value = 100 + 3599
            self.assertEqual(self.local.get(url).status_code, 200)
            clock.return_value = 100 + 3600
            self.assertEqual(self.local.get(url).status_code, 404)
            self.assertEqual(self.local.get(EXPORTS).json(), {"status": "idle"})
            self.assertFalse((self.exports.root / f"{identity}.zip").exists())

    def test_docker_allows_a_direct_private_download_but_rejects_forwarding(self):
        self.start()
        url = self.finish("complete")["download_url"]
        private = self.enterContext(TestClient(self.local.app, base_url=LOCAL, client=("192.168.1.12", 6003)))
        self.assertEqual(private.get(url).status_code, 403)
        with patch.dict("os.environ", {"PEACH_HEADLESS_MANAGED": "1"}):
            for header in ("Forwarded", "X-Forwarded-For"):
                with self.subTest(header=header):
                    self.assertEqual(private.get(url, headers={header: "192.168.1.13"}).status_code, 403)
            direct = private.get(url)
            self.assertEqual(direct.status_code, 200)
            self.assertEqual(direct.content, self.local.get(url).content)

    def test_only_the_current_complete_file_can_be_downloaded_by_the_host(self):
        first = self.start()
        ready = self.finish("complete")
        url = f"{EXPORTS}/{first}/download"
        self.assertEqual(ready["download_url"], url)
        self.assertEqual(self.remote.get(url).status_code, 403)
        self.assertEqual(self.remote.post(f"{EXPORTS}/{first}/cancel").status_code, 403)
        response = self.local.get(url)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("peach-scraping.zip", response.headers["content-disposition"])
        self.assertEqual(ready["bytes"], len(response.content))
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIn("manifest.json", archive.namelist())
        self.assertEqual(self.local.post(f"{EXPORTS}/{first}/cancel").json(), ready)
        second = self.start()
        self.assertNotEqual(first, second)
        self.finish("complete")
        self.assertEqual(self.local.get(url).status_code, 404)
        self.assertEqual(self.local.post(f"{EXPORTS}/{first}/cancel").status_code, 409)
        self.assertEqual(self.local.get(f"{EXPORTS}/{second}/download").status_code, 200)
        self.assertEqual([path.name for path in self.exports.root.iterdir()], [second + ".zip"])

    def test_duplicate_cancellation_is_idempotent_even_if_the_producer_returns_late(self):
        entered, release = Event(), Event()

        def paused(config, destination, **options):
            Path(destination).write_bytes(b"partial")
            entered.set()
            self.assertTrue(release.wait(10))

        with patch.object(scraping_diagnostics, "bundle_to", side_effect=paused), patch.object(
            self.exports.job, "stop", wraps=self.exports.job.stop,
        ) as stop:
            try:
                identity = self.start()
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.local.post(EXPORTS, json=SCRAPING).status_code, 400)
                url = f"{EXPORTS}/{identity}/cancel"
                for _ in range(2):
                    self.assertEqual(self.local.post(url).json()["status"], "cancelling")
                self.assertLessEqual(stop.call_count, 1)
            finally:
                release.set()
                self.exports.job.thread.join(10)
        self.finish("cancelled")
        self.assertEqual(self.local.get(f"{EXPORTS}/{identity}/download").status_code, 404)
        self.assertEqual(list(self.exports.root.iterdir()), [])
        self.start()
        self.finish("complete")

    def test_an_expired_or_replaced_file_is_not_available_and_unknown_files_are_preserved(self):
        first = self.start()
        ready = self.finish("complete")
        path = self.exports.root / f"{first}.zip"
        substitute = self.root / "other.zip"
        substitute.write_bytes(b"private")
        substitute.replace(path)
        self.assertEqual(self.local.get(ready["download_url"]).status_code, 404)
        self.assertNotIn("download_url", self.local.get(EXPORTS).json())
        second = self.start()
        current = self.finish("complete")
        self.assertEqual(path.read_bytes(), b"private")
        with patch.object(diagnostic_exports, "monotonic", return_value=10**15):
            self.assertEqual(self.local.get(current["download_url"]).status_code, 404)
            self.assertEqual(self.local.get(EXPORTS).json(), {"status": "idle"})
        self.assertFalse((self.exports.root / f"{second}.zip").exists())
        self.assertEqual(path.read_bytes(), b"private")

    def test_low_space_refuses_before_writing_and_failed_io_does_not_publish_a_partial_archive(self):
        with patch("shutil.disk_usage", return_value=SimpleNamespace(free=0)), patch.object(
            scraping_diagnostics, "bundle_to",
        ) as make_zip:
            identity = self.start()
            failure = self.finish("failed")
            self.assertEqual(failure["error_code"], "errors.jobs.freeSpaceLow")
            self.assertNotIn(str(self.root), str(failure))
            self.assertNotIn("diagnostic-exports", str(failure))
            with self.contract.read_connection() as db:
                row = db.execute("SELECT error,error_params,result_summary FROM task_run WHERE id=?",
                                 (failure["run_id"],)).fetchone()
                for value in row:
                    self.assertNotIn(str(self.root), str(value))
                    self.assertNotIn("diagnostic-exports", str(value))
            make_zip.assert_not_called()
            self.assertEqual(self.local.get(f"{EXPORTS}/{identity}/download").status_code, 404)

        def fail(config, destination, **options):
            Path(destination).write_bytes(b"incomplete")
            raise OSError(28, "synthetic write error", str(self.root / "private.zip"))

        with patch.object(scraping_diagnostics, "bundle_to", side_effect=fail):
            self.start()
            self.assertNotIn("private.zip", str(self.finish("failed")))
        self.assertEqual(list(self.exports.root.iterdir()), [])

    def test_linked_output_directory_cannot_publish_outside_the_generated_cache(self):
        self.exports.root.parent.mkdir(parents=True, exist_ok=True)
        outside = self.root / "elsewhere"
        outside.mkdir()
        link_directory(self.exports.root, outside)
        with patch.object(scraping_diagnostics, "bundle_to") as make_zip:
            self.start()
            self.finish("failed")
            make_zip.assert_not_called()
        self.assertFalse(list(outside.iterdir()))


    def test_download_checks_the_handle_after_routing_and_respects_range(self):
        identity = self.start()
        url = self.finish("complete")["download_url"]
        partial = self.local.get(url, headers={"Range": "bytes=0-1"})
        self.assertEqual((partial.status_code, partial.content), (206, b"PK"))
        self.assertEqual(partial.headers["cache-control"], "no-store")
        fresh = diagnostic_exports.DiagnosticExports(self.config)
        self.assertEqual(fresh.snapshot(), {"status": "idle"})
        with self.assertRaises(FileNotFoundError):
            fresh.download(identity)
        original = diagnostic_exports.ArchiveReader.open

        def replace(reader, header):
            other = self.root / "new.zip"
            other.write_bytes(b"private-fixture")
            other.replace(reader.path)
            return original(reader, header)

        with patch.object(diagnostic_exports.ArchiveReader, "open", replace):
            response = self.local.get(url)
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("private-fixture", response.text)

    def test_output_limit_includes_zip_metadata_and_never_publishes_a_partial_file(self):
        with patch.object(scraping_diagnostics, "ZIP_LIMIT", 64):
            identity = self.start()
            self.finish("failed")
            self.assertEqual(self.local.get(f"{EXPORTS}/{identity}/download").status_code, 404)
            self.assertEqual(list(self.exports.root.iterdir()), [])
            output = io.BytesIO()
            with self.assertRaises(RuntimeError):
                with scraping_diagnostics.bounded_archive(output, lambda: False) as archive:
                    archive.writestr("log.txt", "ok")
            self.assertLessEqual(output.getbuffer().nbytes, 64)

    def test_cancelling_a_paused_export_wakes_the_checkpoint(self):
        self._paused_export(shutdown=False)

    def test_stopping_with_a_paused_export_wakes_the_checkpoint(self):
        self._paused_export(shutdown=True)

    def _paused_export(self, *, shutdown):
        from peach import task_control

        entered, proceed, paused = Event(), Event(), Event()

        def pause_point(config, destination, **options):
            control = task_control.CURRENT.get()
            publish = control._publish

            def observe(command, state):
                publish(command, state)
                if state == "paused":
                    paused.set()

            with patch.object(control, "_publish", side_effect=observe):
                entered.set()
                self.assertTrue(proceed.wait(5))
                options["progress"](done=1, total=2)

        with patch.object(scraping_diagnostics, "bundle_to", side_effect=pause_point):
            identity = self.start()
            run_id = self.exports.snapshot()["run_id"]
            store = self.contract.task_runs
            try:
                self.assertTrue(entered.wait(5))
                task_control.request(store, run_id, "pause")
                proceed.set()
                self.assertTrue(paused.wait(5))
                if shutdown:
                    self.exports.stop()
                else:
                    reply = self.local.post(f"{EXPORTS}/{identity}/cancel")
                    self.assertEqual(reply.status_code, 200)
                self.exports.job.thread.join(2)
                self.assertFalse(self.exports.job.thread.is_alive())
            finally:
                proceed.set()
                task_control.shutdown(store.database.db_path, run_id)
                self.exports.job.thread.join(5)
        self.finish("cancelled")
        self.assertEqual(store.get(run_id).status, "cancelled")
        self.assertEqual(list(self.exports.root.iterdir()), [])

    def test_shutdown_cancels_a_running_export_and_cannot_restart_the_worker(self):
        entered = Event()

        def writing(config, destination, **options):
            destination.write(b"partial")
            entered.set()
            self.exports.cancelled.wait(5)
            self.assertTrue(options["cancelled"]())

        with patch.object(scraping_diagnostics, "bundle_to", side_effect=writing):
            first = self.start()
            self.assertTrue(entered.wait(5))
            self.exports.stop()
            self.exports.stop()
        self.finish("cancelled")
        self.assertEqual(self.local.get(f"{EXPORTS}/{first}/download").status_code, 404)
        self.assertEqual(list(self.exports.root.iterdir()), [])
        self.assertEqual(self.local.post(EXPORTS, json=SCRAPING).status_code, 400)


class NativeDiagnosticContract(TestCase):
    def test_invalid_startup_times_cannot_prevent_the_next_launch(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp).resolve()
            path = state / startup_diagnostics.NAME
            for module in (None, playback_module()):
                extension = patch.object(native_stream, "extension", return_value=module)
                with self.subTest(native=module is not None), extension:
                    path.write_text('{"run":{"status":"completed","stages":[],"started_at":1,"finished_at":1e400}}',
                                    encoding="utf8")
                    self.assertEqual(startup_diagnostics.snapshot(state),
                                     {"available": False, "pending": False, "capture": None})
                    with startup_diagnostics.recording(state, "web"):
                        self.assertFalse(startup_diagnostics.active())
                    path.unlink()
                    with startup_diagnostics.recording(state, "web", reason="workflow_probe"):
                        self.assertTrue(startup_diagnostics.active())
                        startup_diagnostics.finish("completed")
                    self.assertEqual(startup_diagnostics.snapshot(state)["capture"]["status"], "completed")

    def run_copy(self, module):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            root = Path(temp).resolve()
            config = PeachConfig(root, root / "config.toml", present=True)
            db_path = fresh_ledger(root)
            contract = WebContract(db_path)
            stack.callback(contract.stop_background_jobs)
            with contract.write_transaction() as writer:
                writer.executemany("INSERT INTO asset(id,location,path,medium,name) VALUES (?,'local',?,'video',?)",
                                   [(i, f"media/{i}.mp4", f"sample-{i}.mp4") for i in (1, 2, 3)])
                writer.execute("UPDATE asset SET disposal='vanished' WHERE id=3")
            start = contract.ledger_revision()
            state = config.directory("state")
            state.mkdir(parents=True, exist_ok=True)
            (state / "startup-diagnostics.json").write_text(json.dumps({"run": {
                "status": "failed", "reason": "workflow_probe", "started_at": 5, "finished_at": 15,
                "stages": [{"role": "web", "status": "failed", "stage": "web_startup", "private": "fixture"}],
            }}), encoding="utf8")

            def args(request: Request):
                return dict(request.query_params)

            app = FastAPI()
            app.state.settings = PeachSettings(db_path=db_path, host="127.0.0.1", port=0, configured=True,
                                               cover_root=root / "covers", poster_root=root / "posters",
                                               access_path=root / "access.json", ffmpeg_root=root / "tools")
            app.state.mount_reachability = SimpleNamespace(summary=lambda: {"state": "ok", "sources": [], "warnings": []})
            app.state.database = SimpleNamespace(corrupted=False)
            app.state.runtime_diagnostics = SimpleNamespace(snapshot=lambda: {})
            app.state.web_contract = contract
            app.state.sync = None
            exports = diagnostic_exports.DiagnosticExports(config, runs=contract.task_runs)
            app.state.diagnostic_exports = exports
            stack.callback(exports.stop)
            app.dependency_overrides[require_auth] = args
            app.include_router(routes_configuration.router)
            app.include_router(routes_feedback.router)
            app.include_router(routes_api.router)
            stack.enter_context(patch.object(native_stream, "extension", return_value=module))
            stack.enter_context(patch.object(settings_file, "active", return_value=config))
            stack.enter_context(patch.object(settings_file, "load_config", return_value=config))
            stack.enter_context(patch.object(error_reporting, "log_directories", return_value=[root / "empty"]))
            reported = stack.enter_context(patch.object(error_reporting, "event", return_value="local"))
            stack.enter_context(patch.object(error_reporting, "local_event", return_value="local"))
            stack.enter_context(patch("peach.health.app_readiness", return_value={"status": "ok"}))
            stack.enter_context(patch("peach.ffmpeg.FFmpegResolver.ffmpeg", return_value=None))
            stack.enter_context(patch("peach.ffmpeg.FFmpegResolver.ffprobe", return_value=None))
            destination = stack.enter_context(patch.object(routes_feedback, "dsn", return_value=""))
            stack.enter_context(patch.object(feedback_r2, "destination", return_value=None))
            send = stack.enter_context(patch.object(routes_feedback, "_send", return_value=("received", "accepted")))
            publish = stack.enter_context(patch.object(feedback_github, "publish"))
            local = stack.enter_context(TestClient(app, base_url=LOCAL, client=("127.0.0.1", 5101), headers={"origin": LOCAL}))
            remote = stack.enter_context(TestClient(app, base_url=LOCAL, client=("192.0.2.80", 5102)))
            seen = []

            def call(method, path, status=200, *, client=local, **options):
                response = client.request(method, path, **options)
                self.assertEqual(response.status_code, status, path)
                seen.append((method, path.replace(identity, "{identity}") if identity else path, status,
                             response.headers.get("cache-control"), response.headers["content-type"],
                             response.headers.get("content-disposition")))
                return response

            identity = None
            for path in ("/api/diagnostics", "/api/diagnostics/startup", "/api/diagnostics/bundle",
                         "/api/diagnostics/library?group=duration", EXPORTS):
                call("GET", path, 403, client=remote)
            call("POST", EXPORTS, 403, client=remote, json=SCRAPING)
            report = call("GET", "/api/diagnostics").json()
            self.assertIn("database", report["checks"])
            self.assertIn(report["status"], ("ok", "warning", "failed"))
            seen.append({name: item["status"] for name, item in report["checks"].items()})
            capture = call("GET", "/api/diagnostics/startup").json()["capture"]
            self.assertEqual(capture["status"], "failed")
            self.assertNotIn("private", str(capture))
            seen.append(capture)
            with zipfile.ZipFile(io.BytesIO(call("GET", "/api/diagnostics/bundle").content)) as archive:
                self.assertIn("report.json", archive.namelist())
                summary = json.loads(archive.read("report.json"))
                self.assertEqual(summary["startup_diagnostics"]["capture"], capture)
                seen.append(sorted(archive.namelist()))
            for ignore in (True, True, False):
                call("POST", "/api/diagnostics/library/ignored", json={"group": "duration", "ids": [2, 2], "ignore": ignore})
                for view in ("active", "ignored"):
                    data = call("GET", f"/api/diagnostics/library?group=duration&view={view}").json()
                    ids = [item["id"] for item in data["items"]]
                    self.assertEqual(data["ignored_count"], int(ignore))
                    self.assertEqual(ids, ([2] if ignore else []) if view == "ignored" else ([1] if ignore else [1, 2]))
                    seen.append((data["count"], data["ignored_count"], ids))
            call("POST", "/api/diagnostics/client-error", 413, content=b"a"*16385)
            call("POST", "/api/diagnostics/client-error", 400, json={})
            reported.reset_mock()
            for value, expected in ((999, 400), (1000, 200), (600000, 200), (600001, 400)):
                call("POST", "/api/diagnostics/client-error", expected, json={
                    "kind": "performance", "message": "playback-start", "timing": {"elapsed_ms": value},
                })
            for accepted in (True, False):
                result = call("POST", "/api/diagnostics/client-error", json={"message": "same", "kind": "context"})
                self.assertEqual(result.json(), {"recorded": accepted})
            recorded = call("POST", "/api/diagnostics/client-error", json={"message": "sample", "line": 4, "playback": {}})
            self.assertEqual(recorded.json(), {"recorded": True})
            reported.assert_not_called()
            bad = call("POST", EXPORTS, 400, json={"kind": "scraping", "codes": "../bad"})
            malformed = call("POST", EXPORTS, 400, headers={"content-type": "application/json"},
                             content=b'{"kind":"scraping","codes":"DEMO-\\ud800"}')
            self.assertEqual(malformed.json(), bad.json())
            self.assertEqual(call("GET", EXPORTS).json(), {"status": "idle"})
            identity = call("POST", EXPORTS, json=SCRAPING).json()["job_id"]
            exports.job.thread.join(10)
            self.assertFalse(exports.job.thread.is_alive())
            completed = call("GET", EXPORTS).json()
            self.assertEqual(completed["status"], "complete", completed)
            self.assertEqual(call("POST", f"{EXPORTS}/{identity}/cancel").json(), completed)
            url = completed["download_url"]
            call("GET", url, 403, client=remote)
            with zipfile.ZipFile(io.BytesIO(call("GET", url).content)) as archive:
                self.assertEqual(json.loads(archive.read("manifest.json"))["codes"], ["DEMO-001"])
                seen.append(sorted(archive.namelist()))
            self.assertEqual(call("GET", url, 206, headers={"Range": "bytes=0-1"}).content, b"PK")
            with contract.read_connection() as db:
                row = db.execute("SELECT status,result_summary FROM task_run WHERE task_key='diagnostic-export'").fetchone()
                self.assertEqual(row["status"], "succeeded")
                self.assertNotIn(identity, row["result_summary"])
                self.assertNotIn(str(root), row["result_summary"])

            environment = call("GET", routes_feedback.ENVIRONMENT_PATH).json()
            self.assertIn("version", environment)
            seen.append(sorted(environment))
            seen.append(call("GET", routes_feedback.DIAGNOSTICS_PATH).json())
            call("POST", routes_feedback.PATH, 503, json={"description": "synthetic"})
            send.assert_not_called()
            destination.return_value = "offline"
            received = call("POST", routes_feedback.PATH, json={"description": "synthetic"})
            self.assertEqual(received.json(), {"id": "received"})
            send.assert_called_once()
            publish.assert_not_called()
            self.assertEqual(contract.ledger_revision(), start)

            def edit(kind, value=0, aid=1, status=200):
                result = call("POST", "/api/feedback", status, json={"id": aid, "kind": kind, "value": value}).json()
                seen.append((result, contract.ledger_revision() - start))
                return result

            self.assertEqual(edit("seen")["feedback"], "seen")
            self.assertIsNone(edit("seen")["feedback"])
            self.assertEqual(edit("dislike")["feedback"], "dislike")
            self.assertEqual(edit("dispose")["disposal_reason"], "manual")
            with patch.object(web_activity, "being_purged", return_value=True):
                edit("dispose", status=400)
            self.assertIsNone(edit("dispose")["disposal"])
            edit("dispose", aid=3, status=400)
            self.assertEqual(edit("o")["o_count"], 1)
            for _ in range(2):
                self.assertEqual(edit("o-undo")["o_count"], 0)
            self.assertEqual(edit("rate", 300)["rating"], 100)
            self.assertIsNone(edit("rate", -5)["rating"])
            self.assertEqual(edit("rate", 80)["rating"], 80)
            app.state.sync = SimpleNamespace(read_only=True, detail="paused", read_only_message="read-only",
                                             read_only_phrase={"code": "readOnly"})
            before = contract.ledger_revision()
            edit("rate", 20, status=409)
            self.assertEqual(contract.ledger_revision(), before)
            with contract.read_connection() as db:
                rows = db.execute("SELECT feedback,disposal,disposal_reason,rating,o_count FROM asset ORDER BY id")
                seen.append([tuple(row) for row in rows])
            return seen

    def test_original_and_native_routes_match_on_independent_databases(self):
        baseline = self.run_copy(None)
        module = Mock(wraps=playback_module())
        self.assertEqual(self.run_copy(module), baseline)
        for name in ("diag_access", "diag_codes", "diag_delivery", "diag_edit_ignored", "diag_export", "diag_fits",
                     "diag_group", "diag_public_images", "diag_retain", "diag_severity", "diag_client",
                     "diag_timing", "write_feedback"):
            self.assertTrue(getattr(module, name).called, name)


class DiagnosticPage(TestCase):
    @desktop_playback
    def test_original_page_cancels_then_downloads_a_local_redacted_report(self):
        from tests.test_native_follow_cycle import local_source_images
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_diagnostics) as requests:
            server.visit("diagnostic-export")
        self.assertFalse(requests)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        self.assertGreaterEqual(set(native_calls(server.data)), {
            "diag_access", "diag_client", "diag_codes", "diag_edit_ignored", "diag_export", "diag_fits", "diag_group",
            "diag_retain", "diag_severity", "write_feedback",
        })
        with zipfile.ZipFile(server.root / "support.zip") as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn("report.json", archive.namelist())
            self.assertTrue(any(name.endswith("/tray.log") for name in archive.namelist()))
            logs = b"\n".join(archive.read(name) for name in archive.namelist() if name.endswith("/tray.log"))
            self.assertIn(b"status=503", logs)
            self.assertNotIn(b"private-fixture", logs)
            self.assertNotIn(b"private.invalid", logs)


class FeedbackPrivacyTests(TestCase):
    def setUp(self):
        self.app = FastAPI()
        self.app.state.settings = PeachSettings()
        self.app.include_router(routes_feedback.router)
        self.local = self.enterContext(TestClient(self.app, base_url=LOCAL, client=("127.0.0.1", 6091),
                                                   headers={"Origin": LOCAL}))
        self.address = self.enterContext(patch.object(routes_feedback, "dsn", return_value="offline"))
        self.archive = self.enterContext(patch.object(feedback_r2, "destination", return_value=None))
        self.send = self.enterContext(patch.object(routes_feedback, "_send", return_value=("sample", "accepted")))
        self.backup = self.enterContext(patch.object(feedback_r2, "store", return_value="accepted"))
        self.publish = self.enterContext(patch.object(feedback_github, "publish", return_value={"status": "published"}))

    def test_changing_the_destination_during_preparation_does_not_send_to_either_service(self):
        self.address.side_effect = ["offline", ""]
        response = self.local.post(routes_feedback.PATH, json={"description": "offline report"})
        self.assertEqual(response.status_code, 503)
        self.send.assert_not_called()
        self.backup.assert_not_called()
        self.publish.assert_not_called()

    def test_an_uncertain_response_never_falls_back_or_publishes_an_issue(self):
        self.archive.return_value = object()
        self.send.return_value = ("sample", "unknown")
        response = self.local.post(routes_feedback.PATH, json={"description": "offline report"})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("sample", response.text)
        self.send.assert_called_once()
        self.backup.assert_not_called()
        self.publish.assert_not_called()

    def test_a_revoked_backup_is_not_used_on_private_delivery_failure(self):
        self.archive.return_value = object()

        def drop(*_args):
            self.archive.return_value = None
            return "sample", "failed"

        self.send.side_effect = drop
        response = self.local.post(routes_feedback.PATH, json={"description": "offline report"})
        self.assertEqual(response.status_code, 502)
        self.send.assert_called_once()
        self.backup.assert_not_called()
        self.publish.assert_not_called()

    def test_a_private_receipt_survives_revocation_without_a_public_delivery(self):
        from tests.test_feedback import BUG_FIELDS

        def accept(*_args):
            self.address.return_value = ""
            return "sample", "accepted"

        self.send.side_effect = accept
        result = self.local.post(routes_feedback.PATH, json={
            "title": "sample", "category": "bug", "fields": BUG_FIELDS, "publishGithub": True,
            "privateDiagnostics": {"logs": "synthetic private log"},
        })
        self.assertEqual(result.json(), {"id": "sample", "github": {"status": "unavailable"}})
        self.send.assert_called_once()
        self.backup.assert_not_called()
        self.publish.assert_not_called()

    def test_logs_hide_tickets_urls_and_session_values_while_retaining_technical_information(self):
        self.assertEqual(support_bundle.redact_log(""), "")
        for option in ("--playback_ticket", "--playback-ticket", "--session_id", "--session-id"):
            self.assertNotIn("private-fixture", error_reporting.redact(f"{option} private-fixture"))
        for name in ("ticket", "playback_ticket", "session", "session_id", "api-key", "authorization"):
            with self.subTest(name=name):
                structured = json.dumps({name: "private-fixture", "status": 503})
                scrubbed = json.loads(support_bundle.redact_log(structured))
                self.assertEqual(scrubbed, {name: "<redacted>", "status": 503})
                self.assertNotIn("private-fixture", error_reporting.redact(f"{name}=private-fixture"))
        target = "/api/diagnostics/exports/" + "a"*32 + "/download?ticket=private-ticket"
        log = support_bundle.redact_log(f'INFO: 192.0.2.3 - "GET {target} HTTP/1.1" 200 OK' + "\n"
                                        'https://private.invalid/share C:\\private\\video.mp4')
        self.assertIn("HTTP/1.1", log)
        self.assertNotIn("private", log)
        self.assertNotIn("a"*32, log)
        self.assertNotIn("192.0.2.3", log)
