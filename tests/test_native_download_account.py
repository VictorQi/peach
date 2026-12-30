"""模拟下载账号的操作先后顺序，不启动真实客户端或向服务商发送请求。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from peach import downloads as dl, web_downloads as view, native_stream
from peach import downloads_pikpak as provider
from peach.repository import LedgerDatabase
from peach.user_messages import UserValueError
from support.ledger import fresh_ledger
from support.conditions import desktop_playback
from support.native_stream import playback_module, playback_sample
from support.native_release import catalog_server, install_account_controls
from tests.test_web_downloads import FakeBrowserLogin


class AccountChanges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def replay(self, scenario):
        spy = Mock(wraps=self.module)
        snapshots = []
        for module in (None, spy):
            with (
                tempfile.TemporaryDirectory() as directory,
                patch.object(native_stream, "extension", return_value=module),
            ):
                base = Path(directory)
                memory = Mock()
                memory.load.return_value = None
                memory.revision.return_value = None
                memory.describe.return_value = {"fields": []}
                catalog = Mock(return_value={"providers": [], "problems": []})
                catalog.local_snapshot.return_value = {"providers": [], "problems": []}
                service = dl.DownloadService(
                    database=LedgerDatabase(fresh_ledger(base)),
                    state_root=base / "state",
                    credentials=memory,
                    providers=Mock(),
                    landing=Mock(),
                    channel_catalog=catalog,
                )
                service.pikpak_browser = FakeBrowserLogin()
                service.wake = Mock()
                try:
                    with patch.object(provider, "login") as confirm:
                        snapshots.append(
                            scenario(service, confirm, dict(username="Example", password="fixture", remember=False))
                        )
                    service.providers.assert_not_called()
                    catalog.assert_not_called()
                finally:
                    service.stop()
        self.assertEqual(*snapshots)
        self.assertTrue(spy.account_action.called)

    def test_only_one_active_window_can_be_cancelled_by_the_current_page(self):
        def scenario(service, confirm, fields):
            worker = service.pikpak_browser
            one = view.pikpak_browser_start(service, {})["pikpak_browser"]
            again = view.pikpak_browser_start(service, {})["pikpak_browser"]
            self.assertEqual(one, again)
            self.assertEqual(worker.started, 1)
            with self.assertRaises(UserValueError):
                view.pikpak_login(service, fields, {})
            confirm.assert_not_called()
            prior = {"request_id": one["request_id"]}
            view.pikpak_browser_cancel(service, {}, prior)
            view.pikpak_browser_cancel(service, {}, prior)
            self.assertEqual(worker.cancelled, 1)
            two = view.pikpak_browser_start(service, {})["pikpak_browser"]
            self.assertNotEqual(two["request_id"], one["request_id"])
            with self.assertRaises(UserValueError) as stale:
                view.pikpak_browser_cancel(service, {}, prior)
            self.assertEqual(stale.exception.status_code, 409)
            self.assertEqual(worker.status()["state"], "waiting")
            view.pikpak_logout(service, {})
            self.assertEqual(worker.status()["state"], "cancelled")
            return worker.started, worker.cancelled

        self.replay(scenario)

    def test_read_only_settings_and_malformed_choices_never_start_an_action(self):
        def scenario(service, confirm, fields):
            for value in ("false", 1, None, {}, []):
                with self.subTest(value=value), self.assertRaises(UserValueError):
                    view.pikpak_login(service, {**fields, "remember": value}, {})
            for key in ("username", "password"):
                with self.assertRaises(UserValueError):
                    view.pikpak_login(service, {**fields, key: True}, {})
            service.available = False
            for run in (
                lambda: view.pikpak_login(service, fields, {}),
                lambda: view.pikpak_logout(service, {}),
                lambda: view.pikpak_browser_start(service, {}),
                lambda: view.pikpak_browser_cancel(service, {}),
            ):
                with self.assertRaises(UserValueError):
                    run()
            confirm.assert_not_called()
            service.credentials.save.assert_not_called()
            service.credentials.clear.assert_not_called()
            service.wake.assert_not_called()
            return service.pikpak_browser.status()

        self.replay(scenario)

    def test_exiting_while_a_result_is_in_flight_discards_it_without_waking_a_job(self):
        def scenario(service, confirm, fields):
            for finish in ("logout", "stop"):
                entered, release = threading.Event(), threading.Event()

                def wait(*args, persist, entered=entered, release=release, **kwargs):
                    entered.set()
                    if not release.wait(8):
                        raise TimeoutError("pending request still holds the settings lock")
                    persist({})

                confirm.side_effect = wait
                outcomes = []

                def work(outcomes=outcomes):
                    try:
                        view.pikpak_login(service, fields, {})
                        outcomes.append("accepted")
                    except UserValueError as e:
                        outcomes.append(e.status_code)

                worker = threading.Thread(target=work)
                worker.start()
                try:
                    self.assertTrue(entered.wait(4))
                    with self.assertRaises(UserValueError):
                        view.pikpak_browser_start(service, {})
                    if finish == "logout":
                        view.pikpak_logout(service, {})
                    else:
                        service.stop()
                finally:
                    release.set()
                    worker.join(10)
                self.assertFalse(worker.is_alive())
                self.assertEqual(outcomes, [409])
                service.credentials.save.assert_not_called()
                service.wake.assert_not_called()
            return confirm.call_count

        self.replay(scenario)

    def test_error_releases_the_form_for_a_new_intent_and_shutdown_closes_a_waiting_window(self):
        def scenario(service, confirm, fields):
            confirm.side_effect = dl.DownloadError("config", "api.downloads.settingsNotObject")
            with self.assertRaises(UserValueError):
                view.pikpak_login(service, fields, {})
            confirm.side_effect = lambda *args, persist, **kw: persist({})
            self.assertTrue(view.pikpak_login(service, fields, {})["ok"])
            service.credentials.save.assert_called_once()
            service.wake.assert_called_once()
            service.pikpak_browser.close = Mock(side_effect=service.pikpak_browser.cancel)
            view.pikpak_browser_start(service, {})
            service.stop()
            service.pikpak_browser.close.assert_called_once()
            self.assertEqual(service.pikpak_browser.status()["state"], "cancelled")
            calls = confirm.call_count
            for late in (
                lambda: view.pikpak_browser_start(service, {}),
                lambda: view.pikpak_login(service, fields, {}),
                lambda: view.pikpak_logout(service, {}),
                lambda: view.pikpak_browser_cancel(service, {}),
            ):
                with self.assertRaises(UserValueError) as stopped:
                    late()
                self.assertEqual(stopped.exception.status_code, 409)
            self.assertEqual(confirm.call_count, calls)
            self.assertEqual(service.pikpak_browser.started, 1)
            service.credentials.clear.assert_not_called()
            return confirm.call_count

        self.replay(scenario)


class AccountPage(unittest.TestCase):
    @desktop_playback
    def test_original_form_resumes_waiting_cancels_and_forgets_drafts_after_logout(self):
        from tests.test_native_follow_cycle import local_source_images
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_account_controls) as requests:
            server.visit("download-account")
        self.assertFalse(requests)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM download_task").fetchone()[0], 0)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
