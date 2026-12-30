"""下载目录和设置用临时文件验证。所有客户端只提供内存里的固定响应。"""

from pathlib import Path
import json
import sqlite3
from contextlib import closing
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from peach import downloads as dl, native_stream, web_downloads as view
from peach import downloads_clouddrive as cloud, downloads_qbittorrent as qb
from peach.catalog_vocabulary import EDITION_ORDER
from support.conditions import desktop_playback
from support.native_stream import playback_module, playback_sample
from support.native_release import catalog_server, install_test_downloads
from tests.test_web_downloads import _App

CHANNELS = "/api/configuration/downloads"
ROOTS = {"local": ("E:/Movies",), "115": ("M:/Cloud",)}
CLOUD = "http://127.0.0.1:64012"


class DestinationRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def replay(self, operation):
        spy = self.spy = Mock(wraps=self.module)
        snapshots = []
        for engine in [None, spy]:
            with TemporaryDirectory() as folder, patch.object(native_stream, "extension", return_value=engine):
                settings = dl.DownloadSettings(Path(folder))
                snapshots.append(operation(settings))
        self.assertEqual(*snapshots)

    def test_client_directory_rules_keep_drive_and_edition_and_reject_unmappable_names(self):
        def scenario(settings):
            self.assertEqual(dl.normalise_local_target(r"/b:\My Movies\名"), "B:/My Movies/名")
            self.assertEqual(dl.normalise_local_target("Movies//Sea/"), "/Movies/Sea")
            self.assertEqual(dl.normalise_target("Movies//Sea/"), "/Movies/Sea")
            self.assertEqual(
                dl.local_target_relative(r"b:\media\A\Example.mp4", "B:/Media").as_posix(), "A/Example.mp4"
            )
            for path in ("B:/Media2/A.mp4", "b:/Media/a\rb", "b:/Media/./leaf", "/media/A.mp4", "b:/Media/../a"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    dl.local_target_relative(path, "B:/Media")
            for path in (
                "",
                "/",
                "M:/Cloud",
                "A/./B",
                "A/../B",
                "Movies/\0",
                "Movies/a\nb",
                "Movies/a\rb",
                True,
                1,
                {},
            ):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    dl.normalise_target(path)
            for path in ("E:", "C:Media", "D:/Movies./Item", "D:/Movies /Item", "/Dir/a:b", "/folder/a\nb"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    dl.normalise_local_target(path)
            order = list(EDITION_ORDER)[::-1]
            result = settings.save(
                {"targets": {"115": "目录//作品"}, "edition_preferences": order, "wait_hours": "+048"}, ROOTS
            )
            self.assertEqual(result.wait_hours, 48)
            self.assertEqual(result.edition_preferences, tuple(order))
            self.assertEqual(result.targets, {"115": "/目录/作品"})
            return settings.load()

        self.replay(scenario)
        self.assertTrue(self.spy.channel_directory.called)
        self.assertTrue(self.spy.channel_hours.called)
        self.assertTrue(self.spy.channel_preferences.called)

    def test_invalid_new_entries_cannot_erase_saved_preferences_or_round_hours(self):
        def scenario(settings):
            current = settings.save({"targets": {"115": "/Shelf/Folder"}, "wait_hours": "72"}, ROOTS)
            before = settings.path.read_bytes()
            for field, values in [
                (
                    "wait_hours",
                    [True, False, 1.7, 0, -1, "-0", "1_0", [], {}, None, str(dl.MAX_WAIT_HOURS + 1), "9" * 90],
                ),
                ("targets", [False, [], None, {"115": True}, {"115": ["wrong"]}, {"115": "/a\0b"}]),
                ("edition_preferences", [["unknown"], [{}], [EDITION_ORDER[0], EDITION_ORDER[0]]]),
                ("qbittorrent_save_path", [True, {}, 3]),
            ]:
                for value in values:
                    with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                        settings.save({field: value}, ROOTS)
                    self.assertEqual(settings.path.read_bytes(), before)
            self.assertEqual(settings.load(), current)
            invalid = {
                "targets": {"115": "/Old/Video", "pikpak": "..\n"},
                "wait_hours": False,
                "edition_preferences": [EDITION_ORDER[0], {}, EDITION_ORDER[0]],
            }
            settings.path.write_text(json.dumps(invalid), encoding="utf8")
            restored = settings.load()
            self.assertEqual(restored.targets, {"115": "/Old/Video"})
            self.assertEqual(restored.wait_hours, dl.DEFAULT_WAIT_HOURS)
            self.assertEqual(restored.edition_preferences, (EDITION_ORDER[0],))
            self.assertTrue(restored.problems)
            self.assertEqual(json.loads(settings.path.read_text(encoding="utf8")), invalid)
            return restored.payload()

        self.replay(scenario)


class SettingsPaths(_App):
    def setUp(self):
        super().setUp()
        self.addCleanup(self.app.state.web_contract.stop_background_jobs)
        self.app.state.push_discovery.declared_roots = ROOTS
        self.service.landing.declared_roots = ROOTS
        self.service.channel_catalog = lambda: {"providers": [], "problems": []}
        self.here = TestClient(self.app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1")
        self.info = self.enterContext(patch.object(cloud, "public_info", return_value=None))
        self.inspect = self.enterContext(patch.object(cloud, "check", return_value=cloud.empty_report(CLOUD)))
        self.folder = self.enterContext(patch.object(cloud, "create_folder", return_value=cloud.empty_report(CLOUD)))
        self.local = self.enterContext(patch.object(qb, "check", return_value={"ok": True, "version": "sample"}))
        self.enterContext(patch.object(view, "_browser_login", return_value=None))

    def test_read_only_does_not_check_clients_or_persist_settings(self):
        self.service.available = False
        for suffix, body in [
            ("", {"wait_hours": 20}),
            ("/cloud/save", {"clouddrive_address": CLOUD}),
            ("/local/qbittorrent/save", {}),
            ("/check", {"clouddrive_address": CLOUD}),
            ("/folder", {"clouddrive_address": CLOUD, "path": "/Books"}),
            ("/qbittorrent/check", {"qbittorrent_address": CLOUD}),
        ]:
            with self.subTest(path=suffix):
                self.assertEqual(self.here.post(CHANNELS + suffix, json=body).status_code, 403)
        for part in ("check", "clouddrive/local", "qbittorrent/check"):
            self.assertEqual(self.here.get(CHANNELS + "/" + part).status_code, 403)
        self.assertFalse(self.service.settings.path.exists())
        self.info.assert_not_called()
        self.inspect.assert_not_called()
        self.folder.assert_not_called()
        self.local.assert_not_called()

    def test_rejected_fields_are_handled_before_contacting_any_client(self):
        for field, val in [
            ("wait_hours", 1.5),
            ("targets", {"115": "../Folder"}),
            ("edition_preferences", ["unknown"]),
        ]:
            response = self.here.post(CHANNELS + "/cloud/save", json={"clouddrive_address": CLOUD, field: val})
            self.assertEqual(response.status_code, 400)
        self.info.assert_not_called()
        self.inspect.assert_not_called()
        self.assertFalse(self.service.settings.path.exists())

    def test_an_old_card_cannot_change_newer_settings_or_a_folder_but_an_unrelated_card_still_saves(self):
        first = self.here.post(CHANNELS, json={"wait_hours": 24, "clouddrive_address": CLOUD})
        self.assertEqual(first.status_code, 200)
        keys = first.json()["channel_keys"]
        second = self.here.post(CHANNELS + "/cloud/save", json={"wait_hours": "48", "channel_key": keys["cloud"]})
        self.assertEqual(second.status_code, 200)
        self.assertNotEqual(second.json()["channel_keys"]["cloud"], keys["cloud"])
        self.assertEqual(second.json()["channel_keys"]["qbittorrent"], keys["qbittorrent"])
        self.info.reset_mock()
        original = self.service.settings.path.read_bytes()
        for suffix, data in [("/cloud/save", {"wait_hours": "36"}), ("/folder", {"path": "/Library/Here"})]:
            reply = self.here.post(CHANNELS + suffix, json={**data, "channel_key": keys["cloud"]})
            self.assertEqual(reply.status_code, 409)
            self.assertEqual(self.service.settings.path.read_bytes(), original)
        self.info.assert_not_called()
        self.folder.assert_not_called()
        form = {
            "qbittorrent_address": "127.0.0.1:64011",
            "qbittorrent_save_path": "E:/Movies/Sea",
            "qbittorrent_media_root": "e:/movies",
            "channel_key": keys["qbittorrent"],
        }
        third = self.here.post(CHANNELS + "/local/qbittorrent/save", json=form)
        self.assertEqual(third.status_code, 200)
        self.assertEqual(third.json()["config"]["wait_hours"], 48)
        self.assertEqual(third.json()["qbittorrent"]["media_root"], "E:/Movies")
        self.assertEqual(self.here.post(CHANNELS + "/local/qbittorrent/save", json=form).status_code, 409)
        self.local.assert_called_once()
        self.assertEqual(self.service.settings.load(), self.service.config)

    def test_replacing_a_connection_at_the_same_address_invalidates_older_cards(self):
        path = CHANNELS + "/cloud/save"
        first = self.here.post(path, json={"clouddrive_address": CLOUD, "token": "sample-one"})
        self.assertEqual(first.status_code, 200)
        original = first.json()["channel_keys"]
        second = self.here.post(path, json={"channel_key": original["cloud"], "token": "sample-two"})
        self.assertEqual(second.status_code, 200)
        current = second.json()["channel_keys"]
        self.assertEqual(first.json()["config"], second.json()["config"])
        self.assertNotEqual(current["cloud"], original["cloud"])
        self.assertEqual(current["qbittorrent"], original["qbittorrent"])
        self.info.reset_mock()
        stale = self.here.post(path, json={"channel_key": original["cloud"], "clear_token": True})
        self.assertEqual(stale.status_code, 409)
        self.info.assert_not_called()
        self.assertTrue(view.settings_payload(self.service, ROOTS, local_only=True)["token_set"])
        self.assertNotIn("sample-two", second.text)

    def test_an_update_during_discovery_does_not_hold_the_lock_or_overwrite_the_other_setting(self):
        entered, release = threading.Event(), threading.Event()

        def pause(address):
            entered.set()
            if not release.wait(8):
                raise AssertionError("another save could not proceed")

        self.info.side_effect = pause
        results = []

        def slow():
            try:
                view.save_settings(
                    self.service, {"clouddrive_address": CLOUD, "wait_hours": "9"}, ROOTS, section="cloud"
                )
                results.append("saved")
            except ValueError as error:
                results.append(getattr(error, "status_code", 400))

        thread = threading.Thread(target=slow)
        thread.start()
        try:
            self.assertTrue(entered.wait(4))
            view.save_settings(self.service, {"wait_hours": "48"}, ROOTS, section="cloud")
        finally:
            release.set()
            thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [409])
        self.assertEqual(self.service.settings.load().wait_hours, 48)


class ConfigureFromPage(unittest.TestCase):
    @desktop_playback
    def test_check_create_and_save_cloud_then_save_the_local_mapping_without_sending_downloads(self):
        from tests.test_web_e2e import offline_attempts
        from tests.test_native_follow_fields import local_source_images
        from peach import link_marks
        from PIL import Image

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        for origin in ("https://missav.com/", "https://missav.ws/"):
            icon = link_marks.cached_path(server.data / "generated" / "site-marks", origin)
            icon.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (48, 48), (115, 129, 180)).save(icon, format="PNG")
        with catalog_server({}, installer=install_test_downloads) as requests:
            server.visit("download-settings")
        self.assertFalse(requests)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM download_task").fetchone()[0], 0)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
