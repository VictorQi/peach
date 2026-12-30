"""离线下载报告和原任务中心的入库结果须匹配同一部作品。"""

from contextlib import closing, nullcontext
import sqlite3
import unittest
from unittest.mock import Mock, patch
from peach import downloads as dl, downloads_qbittorrent as qb, native_stream
from support.conditions import desktop_playback
from support.native_stream import playback_module, playback_sample
from support.native_release import catalog_server, install_landing

REMOTE = "E:/Media/Peach"
KEY = "a" * 40


def complete(**changes):
    record = dict(
        hash=KEY,
        progress=1.0,
        amount_left=0,
        size=4096,
        state="uploading",
        save_path=REMOTE,
        content_path="e:/media/peach/Folder/ABC-123.mp4",
    )
    return {**record, **changes}


def candidate(identity, title, *, saved=None, seconds=70, medium="video"):
    return dict(id=identity, name=title, medium=medium, code=saved, duration=seconds, size=7500)


class LocalCompletion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def replay(self, scenario):
        self.spy = Mock(wraps=self.module)
        results = []
        for engine in (None, self.spy):
            with patch.object(native_stream, "extension", return_value=engine):
                results.append(scenario())
        self.assertEqual(*results)

    def test_generated_reports_match_only_the_intended_completed_file(self):
        choices = [
            dict(hash="b" * 40),
            dict(progress=0.9),
            dict(amount_left="unknown"),
            dict(size=0),
            dict(content_path="e:/media/peach2/ABC-123.mp4"),
            dict(content_path=REMOTE + "/../ABC-123.mp4"),
            dict(content_path=REMOTE + "/ABC-1234.mp4"),
            dict(state="checkingUP"),
            dict(state="moving"),
            dict(state="pausedUP"),
            dict(hash=KEY.upper()),
        ]

        def scenario():
            provider = qb.QbittorrentProvider("", "", "")
            task = dl.DownloadTask(1, KEY, "qbittorrent", "", "ABC-123", REMOTE, dl.REMOTE_RUNNING, code="ABC-123")
            remote = Mock()
            decisions = []
            with patch.object(provider, "client", return_value=nullcontext(remote)):
                for record in [
                    *choices,
                    dict(progress=True),
                    dict(progress=1.1),
                    dict(size=True),
                    dict(amount_left=False),
                    dict(size=1 << 70),
                    dict(amount_left=1),
                    dict(content_path=REMOTE + "/ABC-123/XYZ-321.mp4"),
                ]:
                    remote.torrent.return_value = complete(**record)
                    try:
                        decision = provider.status(task).state
                    except dl.DownloadError as error:
                        decision = error.failure
                    decisions.append(decision)
                remote.add.assert_not_called()
                remote.delete.assert_not_called()
            self.assertEqual(
                decisions[:11],
                [
                    "mismatch",
                    "running",
                    "running",
                    "mismatch",
                    "mismatch",
                    "mismatch",
                    "mismatch",
                    "running",
                    "running",
                    "done",
                    "done",
                ],
            )
            self.assertNotIn(dl.DONE, decisions[11:])
            return decisions

        self.replay(scenario)
        self.assertTrue(self.spy.landing_status.called)

    def test_results_from_a_different_task_cannot_be_deleted_or_adopted(self):
        from tests.test_downloads_qbittorrent import _Handler, _torrent, HASH, MAGNET, TARGET
        import httpx

        for rows in ([_torrent(hash="9" * 40, state="error")], [_torrent(), _torrent()], ["unknown"], [None]):
            handler = _Handler(torrents=rows)
            provider = qb.QbittorrentProvider(
                "http://192.0.2.10:8085", "", "", transport=httpx.MockTransport(handler)
            )
            with self.subTest(rows=rows):
                with self.assertRaises(dl.DownloadError) as stopped:
                    provider.submit(dl.parse_magnet(MAGNET), TARGET)
                self.assertEqual(stopped.exception.failure, "mismatch")
                for route in ("/api/v2/torrents/add", "/api/v2/torrents/delete"):
                    self.assertFalse(handler.calls(route))
        handler = _Handler(torrents=[_torrent(hash="9" * 40, state="error"), _torrent(hash=HASH.upper())])
        provider = qb.QbittorrentProvider("http://192.0.2.10:8085", "", "", transport=httpx.MockTransport(handler))
        self.assertTrue(provider.submit(dl.parse_magnet(MAGNET), TARGET).adopted)
        self.assertFalse(handler.calls("/api/v2/torrents/delete"))

    def test_a_moved_main_or_unrelated_video_cannot_expand_postprocessing(self):
        def scenario():
            rows = [
                candidate(2, "SSIS-950C.mp4"),
                candidate(3, "SSIS-950.mp4", saved="SSIS-950"),
                candidate(4, "SSIS-950C.jpg", medium="image"),
                candidate(5, "promo.url", medium="other"),
            ]
            self.assertEqual(dl.landing_group(rows, 9, "SSIS-950C"), [9])
            self.assertEqual(dl.landing_group(rows, 2, "SSIS-950C"), [2, 4, 5])
            return dl.landing_group(rows, 3, "SSIS-950")

        self.replay(scenario)

    def test_a_different_publisher_number_or_manual_code_cannot_win_by_size(self):
        def scenario():
            store = dl.DownloadStore(None)
            name_only = candidate(2, "001.mp4")
            rows = [
                candidate(1, "ABC-1234.mp4"),
                candidate(3, "ABC-123.mp4", saved="ABC-777"),
                candidate(4, "ABC-123.jpg", medium="image"),
                name_only,
            ]
            with patch.object(store, "assets_under", return_value=rows):
                self.assertIsNone(store.asset_under("local", r"B:\Movies\Season", "ABC-123"))
                self.assertEqual(store.asset_under("local", r"B:\Movies\ABC-123", "ABC-123"), 2)
                rows += [
                    candidate(5, "ABC-123-C.mp4", seconds=10),
                    candidate(6, "XYZ-123.mp4", saved="ABC-123", seconds=20),
                ]
                self.assertEqual(store.asset_under("local", r"B:\Movies", "ABC-123"), 6)
            examples = [
                ("865TEST-3201", "865TEST-03201-javgg.net.mp4", "TEST-3201.mp4"),
                ("SSIS-950C", "SSIS-950C.mp4", "SSIS-950.mp4"),
                ("SSIS-950", "SSIS-950.mp4", "SSIS-950C.mp4"),
                ("ABC-123", "ABC-123-C.mp4", "ABC-1234.mp4"),
                ("259LUXU-1475A", "259LUXU-1475A.mp4", "259LUXU-1475B.mp4"),
                ("IBW-483Z", "IBW-483z.mp4", "IBW-483x.mp4"),
                ("MCDV-024", "MCDV-024.mp4", "MCDV-24.mp4"),
                ("092415-001", "092415-001.mp4", "092415_001.mp4"),
            ]
            data = []
            for code, proper, other in examples:
                with patch.object(
                    store, "assets_under", return_value=[candidate(1, other, seconds=230), candidate(7, proper)]
                ):
                    data.append(store.asset_under("local", r"B:\Movies", code))
            self.assertEqual(data, [7] * len(examples))
            return data

        self.replay(scenario)
        self.assertTrue(self.spy.landing_main.called)


class LandingPage(unittest.TestCase):
    @desktop_playback
    def test_a_cancelled_run_cannot_resume_by_writing_failure_or_completing_the_new_task(self):
        from types import SimpleNamespace
        from peach import download_postprocess as post
        from peach.repository import LedgerDatabase
        from peach.user_messages import UserValueError

        server, _ = playback_sample(self, filename="PCHX-702.mp4", subtitles=False)
        database = LedgerDatabase(server.db)
        store = dl.DownloadStore(database)
        downloads = SimpleNamespace(wake=Mock(), clock=lambda: 1800000000.0)
        contract = SimpleNamespace(database=database, cache_bust=Mock(), downloads=downloads)
        with database.read_connection() as db:
            original = tuple(db.execute("SELECT id,path,name,code FROM asset").fetchone())
        task = store.save(
            dl.DownloadTask(
                id=0,
                info_hash=KEY,
                provider="qbittorrent",
                source_uri="",
                display_name="PCHX-702.mp4",
                target=REMOTE,
                state=dl.INGESTED,
                code="PCHX-702",
                ledger_path=original[1],
                postprocess_state=dl.POSTPROCESS_PENDING,
            )
        )
        handle = SimpleNamespace(progress=Mock())
        underlying = dl.DownloadStore.assets_under

        def stop_after_read(active, location, folder):
            found = underlying(active, location, folder)
            store.postprocess(task.id, dl.POSTPROCESS_CANCELLED, detail="new selection")
            return found

        with (
            patch.object(dl.DownloadStore, "assets_under", stop_after_read),
            patch.object(
                post, "_isolate_ads", side_effect=UserValueError("errors.downloads.taskChanged", status_code=409)
            ) as isolate,
        ):
            with self.assertRaises(UserValueError) as changed:
                post.run(contract, post.followup_key(task.id), handle)
        self.assertEqual(changed.exception.status_code, 409)
        current = store.get(task.id)
        self.assertEqual(current.postprocess_state, dl.POSTPROCESS_CANCELLED)
        isolate.assert_not_called()
        self.assertEqual(current.postprocess_detail, "new selection")
        self.assertIsNone(current.asset_id)
        with self.assertRaises(UserValueError) as late:
            store.postprocess(task.id, dl.POSTPROCESS_COMPLETE, expected=task)
        self.assertEqual(late.exception.status_code, 409)
        with self.assertRaises(UserValueError) as retry:
            store.fail_postprocess(task.id, TimeoutError("slow"), expected=task)
        self.assertEqual(retry.exception.status_code, 409)
        with self.assertRaises(UserValueError) as resume:
            post.run(contract, post.followup_key(task.id), handle)
        self.assertEqual(resume.exception.status_code, 409)
        self.assertEqual(store.get(task.id), current)
        downloads.wake.assert_not_called()
        with database.read_connection() as db:
            self.assertEqual(tuple(db.execute("SELECT id,path,name,code FROM asset").fetchone()), original)

    @desktop_playback
    def test_a_late_job_cannot_bind_after_the_task_was_edited_or_restored(self):
        from types import SimpleNamespace
        from peach import download_postprocess as post
        from peach.repository import LedgerDatabase
        from peach.user_messages import UserValueError

        server, _ = playback_sample(self, filename="PCHX-702.mp4", subtitles=False)
        database = LedgerDatabase(server.db)
        contract = SimpleNamespace(database=database, cache_bust=Mock())
        with database.read_connection() as db:
            original = tuple(db.execute("SELECT id,path,name,code FROM asset").fetchone())
        self.assertIsNone(original[3])
        store = dl.DownloadStore(database)
        task = store.save(
            dl.DownloadTask(
                id=0,
                info_hash=KEY,
                provider="qbittorrent",
                source_uri="",
                display_name="PCHX-702.mp4",
                target=REMOTE,
                state=dl.INGESTED,
                code="PCHX-702",
                ledger_path=original[1],
                postprocess_state=dl.POSTPROCESS_RUNNING,
            )
        )
        with database.write_transaction(notify=False) as db:
            db.execute("UPDATE download_task SET code='PCHX-7024' WHERE id=?", (task.id,))
        with self.assertRaises(UserValueError) as changed:
            post._bind_main(contract, task)
        self.assertEqual(changed.exception.code, "errors.downloads.taskChanged")
        with database.write_transaction(notify=False) as db:
            db.execute("UPDATE download_task SET code='PCHX-702' WHERE id=?", (task.id,))
        database.record_restored()
        with self.assertRaises(UserValueError) as restored:
            post._bind_main(contract, task)
        self.assertEqual(restored.exception.status_code, 409)
        contract.cache_bust.assert_not_called()
        with database.read_connection() as db:
            self.assertEqual(tuple(db.execute("SELECT id,path,name,code FROM asset").fetchone()), original)
            self.assertIsNone(db.execute("SELECT asset_id FROM download_task WHERE id=?", (task.id,)).fetchone()[0])
        current = store.get(task.id)
        self.assertEqual(post._bind_main(contract, current), (original[0], original[1], [original[0]]))
        self.assertEqual(store.get(task.id).asset_id, original[0])
        contract.cache_bust.assert_called_once()

    @desktop_playback
    def test_only_a_matching_file_enters_the_original_postprocessing_queue(self):
        from tests.test_native_follow_cycle import local_source_images
        from tests.test_web_e2e import offline_attempts

        server, movie = playback_sample(self, filename="PCHX-702.mp4", subtitles=False)
        local_source_images(server.data)
        with closing(sqlite3.connect(server.db)) as db:
            original = db.execute("SELECT id,path,name FROM asset").fetchall()
        with catalog_server({}, installer=install_landing) as requests:
            server.visit("download-landing")
        self.assertFalse(requests)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT id,path,name FROM asset").fetchall(), original)
            self.assertEqual(db.execute("SELECT code FROM asset").fetchall(), [("PCHX-702",)])
            self.assertEqual(
                db.execute(
                    "SELECT id,state,failure,postprocess_state,asset_id FROM download_task ORDER BY id"
                ).fetchall(),
                [(1, "ingested", None, "complete", 1), (2, "failed", "mismatch", "not_requested", None)],
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertTrue(movie.is_file())
