"""自动采集与原详情页按当前媒体库授权选择样张，旧检查点不能带回已撤销的权限。"""

from contextlib import closing
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from peach import (
    media_identity,
    native_stream,
    sample_followup,
    sample_images,
    settings_file,
    web_catalog,
    web_jav_detail,
)
from peach.user_messages import UserValueError
from peach.web_contract import WebContract
from support.ledger import fresh_ledger
from support.native_stream import playback_module
from tests.test_sample_images import dmm, jpeg


def configuration(root, policy="local", stages=""):
    config = settings_file.PeachConfig(root, root / "config.toml", present=True)
    rows = [
        dict(location="local", root="B:/Movies", path=str(root / "local"), library_policy=policy),
        dict(location="local", root="D:/Movies", path=str(root / "auto"), library_policy="auto"),
    ]
    if stages:
        rows[0]["library_stages"] = stages
    configured = media_identity.configure_sources(config, rows, windows=False)
    settings_file.write(configured, force=True)
    return configured


class GalleryPermission(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = fresh_ledger(self.root)
        with closing(sqlite3.connect(self.db)) as db, db:
            fixture = Path(__file__).resolve().parents[1] / "tests/fixtures/native-playback.sql"
            db.execute(fixture.read_text("utf-8"), dict(name="PCHX-702.mp4", size=100))
            db.execute("UPDATE asset SET code='PCHX-702' WHERE id=1")
        target = self.root / "generated"
        app = self.app = WebContract(
            self.db,
            cover_root=target / "covers",
            candidate_root=target,
            photo_root=target / "photo-thumbs",
            follow_sources_root=self.root / "sources",
            follow_secrets_root=self.root / "secrets",
            follow_state_root=self.root / "state",
        )
        self.addCleanup(app.stop_background_jobs)
        app.followups.stop()
        app.cover_root.mkdir(parents=True, exist_ok=True)
        (app.cover_root / "PCHX-702.jpg").write_bytes(jpeg())
        app.upgrade_config = configuration(self.root)

    def run_saved(self, fetcher):
        handle = SimpleNamespace(run_id=1, progress=Mock(), checkpoint=Mock(), saved={"codes": ["PCHX-702"]})
        with patch.dict(sample_images.FETCHERS, {"dmm": fetcher, "r18dev": fetcher}, clear=True):
            return sample_followup.run(self.app, sample_followup.FOLLOWUP_KEY, handle, transport=object())

    def test_local_and_text_only_skip_both_planning_and_old_checkpoints(self):
        for policy, stages in [("local", ""), ("custom", "probe,metadata,preview")]:
            self.app.upgrade_config = config = configuration(self.root, policy, stages)
            with self.subTest(policy=policy):
                self.assertFalse(sample_followup.plan(self.app.database, config, self.app.cover_root))
                fetch = Mock(side_effect=AssertionError("unapproved request"))
                self.assertEqual(self.run_saved(fetch)["codes"], 0)
                fetch.assert_not_called()
                item = web_catalog.q_item(self.app, 1)
                self.assertFalse(item["allow_online_samples"])

    def test_auto_and_custom_cover_use_only_active_eligible_owners(self):
        for module in (None, playback_module()):
            with patch.object(native_stream, "extension", return_value=module):
                for policy, stages in [("auto", ""), ("custom", "cover")]:
                    config = configuration(self.root, policy, stages)
                    self.assertEqual(len(sample_followup.plan(self.app.database, config, self.app.cover_root)), 1)
                    self.assertFalse(sample_images.GalleryScope(config).allows("local", r"B:\MoviesAgain\Other.mp4"))
                    self.assertFalse(sample_images.GalleryScope(config).allows("115", r"B:\Movies\one.mp4"))
                with self.app.database.read_connection() as db:
                    self.assertEqual(dict(sample_images.GalleryScope(config).owners(db)), {"PCHX-702": 1})
                    self.assertEqual(dict(sample_images.GalleryScope(self.app.upgrade_config).owners(db)), {})
        self.app.upgrade_config = configuration(self.root, "custom", "cover")
        fetch = Mock(return_value=[dmm("pchx00702", 1)])
        self.assertEqual(self.run_saved(fetch)["landed"], 1)
        self.assertEqual(fetch.call_count, 1)

    def test_longest_owner_wins_and_same_code_under_a_permitted_root_still_works(self):
        from dataclasses import replace

        config = configuration(self.root)
        local = next(row for row in config.storage_roots.values() if row["root"].startswith("B:"))
        nested = replace(
            config,
            locations={"local": (*config.locations["local"], r"D:\Movies\Local")},
            storage_roots={**config.storage_roots, "nested": dict(local, root=r"D:\Movies\Local")},
        )
        for module in (None, playback_module()):
            with patch.object(native_stream, "extension", return_value=module):
                access = sample_images.GalleryScope(nested)
                self.assertFalse(access.allows("local", r"b:\MOVIES\demo.mp4"))
                self.assertTrue(access.allows("local", r"d:\MOVIES\demo.mp4"))
                self.assertFalse(access.allows("local", r"d:\movies\LOCAL\demo.mp4"))
                self.assertFalse(access.allows("local", r"d:\movies\..\private\demo.mp4"))
                with closing(sqlite3.connect(":memory:")) as db:
                    db.execute(r"""CREATE VIEW asset AS SELECT 1 id,'local' location,'D:\Movies\one.mp4' path,
                        'PCHX-702' code,'video' medium,NULL disposal UNION ALL SELECT 2,'local','B:\Movies\two.mp4',
                        'PCHX-702','video',NULL UNION ALL SELECT 3,'local','D:\Movies\gone.mp4','OTH-009','video','trash'
                        UNION ALL SELECT 4,'local','B:\Movies\private.mp4','PCHX-777','video',NULL""")
                    self.assertEqual(dict(access.owners(db)), {"PCHX-702": 1})

    def test_planning_stops_at_the_first_eligible_post_and_a_disposed_item_cannot_resume(self):
        self.app.upgrade_config = config = configuration(self.root, "auto")

        def limited(_scope, _connection):
            yield "PCHX-702", 1
            raise AssertionError("planning read past the requested limit")

        with patch.object(sample_images.GalleryScope, "owners", limited):
            self.assertEqual(len(sample_followup.plan(self.app.database, config, self.app.cover_root)), 1)
        with self.app.database.write_transaction() as connection:
            connection.execute("UPDATE asset SET disposal='trash' WHERE id=1")
        request = Mock(side_effect=AssertionError("removed asset fetched"))
        self.assertEqual(self.run_saved(request)["codes"], 0)
        request.assert_not_called()

    def test_local_detail_uses_only_the_stills_already_present(self):
        with self.app.database.write_transaction() as db:
            sample_images.land(db, "PCHX-702", "dmm", [dmm("pchx00702", 1), dmm("pchx00702", 2)], source="manual")
        cache = sample_images.SampleCache(sample_images.cache_root(self.app.photo_root))
        self.assertTrue(cache.fetch("PCHX-702", 2, dmm("pchx00702", 2), lambda _: jpeg(), thumb=False))
        with patch.object(sample_images, "downloader", side_effect=AssertionError("network")):
            item = web_catalog.q_item(self.app, 1)
        self.assertFalse(item["allow_online_samples"])
        self.assertEqual(item["sample_images"], [{"n": 2}])
        with self.app.database.read_connection() as db:
            self.assertEqual(sample_images.detail_refs(db, "PCHX-702"), [{"n": 1}, {"n": 2}])

    def test_a_cached_thumbnail_and_an_old_detail_request_cannot_start_a_download_after_revocation(self):
        from peach import routes_media

        self.app.upgrade_config = configuration(self.root, "auto")
        with self.app.database.write_transaction() as db:
            sample_images.land(db, "PCHX-702", "dmm", [dmm("pchx00702", 1)], source="manual")
        cache = sample_images.SampleCache(sample_images.cache_root(self.app.photo_root))
        state = SimpleNamespace(web_contract=self.app, sample_cache=cache)
        request = SimpleNamespace(app=SimpleNamespace(state=state), headers={})
        configuration(self.root)
        with patch.object(sample_images, "downloader", side_effect=AssertionError("unexpected download")):
            for asset_id in (None, 1, 999999):
                for thumb in (True, False):
                    with self.subTest(asset_id=asset_id, thumb=thumb):
                        reply = routes_media._sample_response(request, "PCHX-702", 1, thumb=thumb, asset_id=asset_id)
                        self.assertEqual(reply.status_code, 404)
        self.assertFalse(cache.failed_recently("PCHX-702", 1))
        configuration(self.root, "auto")
        received = []

        def download(url):
            received.append(url)
            return jpeg()

        with patch.object(sample_images, "downloader", return_value=download):
            self.assertEqual(
                routes_media._sample_response(request, "PCHX-702", 1, thumb=True, asset_id=999999).status_code, 404
            )
            self.assertFalse(received)
            self.assertEqual(
                routes_media._sample_response(request, "PCHX-702", 1, thumb=True, asset_id=1).status_code, 200
            )
        self.assertEqual(received, [dmm("pchx00702", 1)])
        configuration(self.root)
        with patch.object(sample_images, "downloader", side_effect=AssertionError("cache expected")):
            self.assertEqual(
                routes_media._sample_response(request, "PCHX-702", 1, thumb=False, asset_id=1).status_code, 200
            )

    def test_saved_policy_blocks_open_detail_and_queued_work_before_a_service_restart(self):
        old = self.app.upgrade_config = configuration(self.root, "auto")
        self.assertNotEqual(web_catalog.q_item(self.app, 1).get("allow_online_samples"), False)
        configuration(self.root)
        self.assertIs(self.app.upgrade_config, old)
        self.assertFalse(web_catalog.q_item(self.app, 1)["allow_online_samples"])
        with patch.object(web_jav_detail.PUBLIC_API, "movie", side_effect=AssertionError("late request")):
            for handler in (web_jav_detail.q_jav_detail, web_jav_detail.jav_image):
                for number in ("1", "2", "invalid"):
                    with self.subTest(handler=handler.__name__, asset=number), self.assertRaises(UserValueError):
                        handler(self.app, {"code": "PCHX-702", "asset_id": number, "image": "0"})
        old.path.write_text("[bad", encoding="utf-8")
        fetch = Mock(return_value=[])
        self.assertEqual(self.run_saved(fetch)["codes"], 0)
        fetch.assert_not_called()

    def test_turning_off_cover_while_waiting_prevents_a_second_request_or_late_write(self):
        for returned in ([], [dmm("pchx00702", 1)]):
            self.app.upgrade_config = configuration(self.root, "auto")

            def delayed(*_args, result=returned, **_kwargs):
                self.app.upgrade_config = configuration(self.root)
                return result

            request = Mock(side_effect=delayed)
            summary = self.run_saved(request)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(summary["landed"], 0)
            self.assertEqual(summary["remaining"], 0)
            with self.app.database.read_connection() as db:
                self.assertFalse(sample_images.detail_refs(db, "PCHX-702"))
