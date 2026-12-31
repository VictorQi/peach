"""在两份临时库上回放用户脚本的配对、识别、排队和确认。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from peach import jav_browser as browser, native_stream
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_browser, native_calls
from support.native_stream import playback_module, playback_sample
from tests import test_downloads_jav_browser as script


@contextmanager
def client(module):
    fixture = script.BrowserTests()
    with patch.object(native_stream, "extension", return_value=module):
        try:
            fixture.setUp()
            yield fixture
        finally:
            fixture.doCleanups()


class BrowserContract(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def test_paired_browser_identifies_queues_restarts_and_acknowledges_only_finished_results(self):
        spy = Mock(wraps=self.module)
        histories = []
        device = "a" * 32
        pairing = "/api/configuration/jav-browser"
        for native in (None, spy):
            with client(native) as app, patch.object(browser.time, "time", return_value=1_800_000_000):
                service = app.service

                def pair(action, **fields):
                    return app.client.post(pairing, headers=app.headers,
                                           json={"action": action, "browser": device, **fields})

                token = pair("pair").json()["token"]
                self.assertFalse(service.authorized(token))
                self.assertEqual(pair("confirm", token="invalid").status_code, 400)
                self.assertEqual(pair("confirm", token=token).status_code, 200)
                self.assertEqual(pair("activate", token=token).status_code, 200)
                self.assertEqual(pair("activate", token=token).status_code, 200)
                app.script_headers["Authorization"] = "Bearer " + token
                url = "https://video.dmm.co.jp/av/content/?id=ssis00519"
                found = app.client.get("/api/jav-browser/identify", params={"source_url": url},
                                       headers=app.script_headers)
                self.assertEqual(found.json()["code"], "SSIS-519")
                self.assertEqual(found.headers["cache-control"], "no-store")
                for bad in (url + "&id=other", url + "&private=1", url.replace(".jp/", ".jp.invalid/"),
                            url.replace("https:", "http:"), url.replace(".jp/", ".jp:444/")):
                    self.assertEqual(app.add(source_url=bad).status_code, 400)
                self.assertFalse(service.rows)
                app.add()
                queued = app.add("SSIS-519", source_url=url)
                self.assertEqual(queued.json()["queue_position"], 2)
                self.assertEqual(app.add("SSIS-519", source_url=url).json(), queued.json())
                moved = app.client.post("/api/jav-browser/prioritize", headers=app.script_headers,
                                        json={"code": "SSIS-519"})
                self.assertEqual(moved.json()["queue_position"], 1)
                restored = browser.JavBrowser(service.contract, search=Mock(return_value={"items": []}))
                restored.downloads.clock = lambda: 1_800_000_000
                self.assertTrue(restored.process_one())
                self.assertEqual(restored.search.call_args.args[1]["code"], "SSIS-519")
                self.assertEqual(restored.rows["SSIS-519"]["state"], "no_match")
                self.assertEqual(restored.rows["ABC-123"]["state"], "queued")
                ended = next(item["ended_key"] for item in restored.active()["items"] if item.get("ended_key"))
                acknowledged = restored.dismiss({"keys": [ended, ended]})
                self.assertEqual(restored.ended["dismissed"], [ended])
                self.assertEqual(restored.dismiss({"keys": [ended]}), acknowledged)
                self.assertEqual(browser.JavBrowser(service.contract, search=restored.search).ended, restored.ended)
                app.remote.submit.assert_not_called()
                histories.append((found.json(), queued.json(), moved.json(), acknowledged,
                                  json.loads(app.queue.read_text("utf8"))))
        self.assertEqual(*histories)
        for fn in (spy.browser_pair, spy.browser_source, spy.browser_queue, spy.browser_search, spy.browser_dismiss):
            self.assertTrue(fn.called, fn)

    def test_performer_and_work_pages_enforce_the_same_source_boundary_before_recording(self):
        with client(self.module) as app:
            endpoint = "/api/jav-browser/performer"
            url = "https://javdb.com/actors/AbCd1"
            for page in (url.replace(".com", ".com:444"), url + "?private=1", url + "#part",
                         "https://video.dmm.co.jp/av/list/?actress=11&actress=22"):
                response = app.client.get(endpoint, params={"source_url": page, "record": 1},
                                          headers=app.script_headers)
                self.assertEqual(response.status_code, 400)
                written = app.client.post(endpoint, json={"source_url": page, "enabled": False},
                                          headers=app.script_headers)
                self.assertEqual(written.status_code, 400)
            self.assertFalse(app.browsing_rows())
            for page in (url, "https://video.dmm.co.jp/av/list/?actress=11"):
                response = app.client.get(endpoint, params={"source_url": page, "names": ["Example"]},
                                          headers=app.script_headers)
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.json()["entity_id"])
            app.service.search.assert_not_called()

    def test_invalid_actions_and_damaged_queue_entries_do_not_break_other_jobs(self):
        with client(self.module) as app:
            self.assertEqual(app.configure([]).status_code, 400)
            app.add()
            saved = json.loads(app.queue.read_text("utf8"))
            saved["SSIS-519"] = {**saved["ABC-123"], "state": []}
            app.queue.write_text(json.dumps(saved), encoding="utf8")
            restarted = browser.JavBrowser(app.service.contract, search=app.service.search)
            self.assertEqual(list(restarted.rows), ["ABC-123"])
            self.assertEqual(len(app.queue_backups()), 1)

    def test_stale_and_unpaired_script_requests_cannot_use_any_extension_endpoint(self):
        with client(self.module) as app:
            self.assertEqual(app.configure("disable").status_code, 200)
            for method, suffixes in (("GET", ("", "/active", "/identify", "/updates", "/people", "/performer")),
                                     ("POST", ("", "/postprocess", "/prioritize", "/performer", "/dismiss",
                                               "/want", "/errors"))):
                for suffix in suffixes:
                    response = app.client.request(method, "/api/jav-browser" + suffix,
                                                  headers=app.script_headers, json={} if method == "POST" else None)
                    self.assertEqual(response.status_code, 401, (method, suffix))
            self.assertFalse(app.service.rows)
            app.service.search.assert_not_called()
            app.remote.submit.assert_not_called()


    def test_queue_writes_fail_without_publishing_or_waking_a_worker(self):
        with client(self.module) as app:
            service = app.service
            app.add()
            app.add("SSIS-519")
            service._wake.clear()
            before = app.queue.read_bytes()
            with patch.object(browser, "atomic_write_text", side_effect=OSError("disk full")):
                for operation in (lambda: service.prioritize("SSIS-519"),
                                  lambda: service.add({"manual": True, "code": "ABP-616"}),
                                  lambda: service.dismiss({"keys": ["ABC-123@2026-12-20T00:00:00+00:00"]})):
                    with self.assertRaises(OSError):
                        operation()
                    self.assertEqual(list(service.rows), ["ABC-123", "SSIS-519"])
                    self.assertEqual(service.ended["dismissed"], [])
                    self.assertEqual(app.queue.read_bytes(), before)
                    self.assertFalse(service._wake.is_set())

    def test_a_due_job_sleeps_until_its_paused_channel_can_actually_run(self):
        with client(self.module) as app:
            service = app.service
            app.add()
            now = 1_800_000_000
            service.downloads.clock = lambda: now
            service.rows["ABC-123"]["retry_at"] = browser.iso(now - 10)
            with patch.object(service, "_paused", return_value={"retry_at": browser.iso(now + 50)}):
                self.assertFalse(service.process_one())
                self.assertEqual(service.idle_wait(), 50)
            app.remote.submit.assert_not_called()

    def test_disconnect_during_channel_check_never_starts_the_search(self):
        with client(self.module) as app:
            app.add()
            with patch.object(app.service, "_ready", side_effect=lambda *_: app.service.configure({"action": "disable"})):
                self.assertTrue(app.service.process_one())
            app.service.search.assert_not_called()
            app.remote.submit.assert_not_called()
            self.assertEqual(app.service.rows["ABC-123"]["state"], "failed")

    def test_reading_updates_and_toggling_a_follow_only_use_the_scoped_browser_routes(self):
        with client(self.module) as app, patch("peach.routes_jav_browser.public_userscript_version",
                                              return_value="0.7.23"), patch("peach.web_feeds.fetch_new_sources"):
            updates = app.client.get("/api/jav-browser/updates", headers=app.script_headers)
            self.assertEqual(updates.status_code, 200)
            self.assertEqual(updates.json()["userscript"]["version"], "0.7.23")
            url = "https://javdb.com/actors/AbCd1"
            for enabled in (True, False):
                response = app.client.post("/api/jav-browser/performer", headers=app.script_headers,
                                           json={"source_url": url, "names": ["Example"], "enabled": enabled})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["following"], enabled)
            app.remote.submit.assert_not_called()


    def test_simultaneous_clicks_only_admit_one_submission(self):
        with client(self.module) as app, ThreadPoolExecutor(max_workers=4) as workers:
            payload = {"code": "ABC-123", "manual": True}
            statuses = list(workers.map(app.service.add, [payload] * 12))
            self.assertEqual([row["queue_position"] for row in statuses], [1] * 12)
            self.assertTrue(app.service.process_one())
            self.assertFalse(app.service.process_one())
            self.assertEqual(app.status().json()["state"], "submitted")
            app.remote.submit.assert_called_once()


class BrowserPage(TestCase):
    @desktop_playback
    def test_real_bridge_cancels_pairs_identifies_and_disconnects_in_original_settings(self):
        from tests.test_native_follow_cycle import local_source_images
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_browser) as requests:
            server.visit("browser-link")
        self.assertFalse(requests)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        calls = native_calls(server.data)
        self.assertGreaterEqual(calls.count("browser_pair"), 2)
        self.assertIn("browser_source", calls)
