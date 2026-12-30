"""下载任务只使用模拟渠道。真实供应商、挂载和文件传输均不参与。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from support.ledger import fresh_ledger
from support.native_stream import playback_module, playback_sample
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_download_channel
from peach import downloads as dl, web_downloads as view, native_stream
from peach.follow_secrets import CredentialStore
from peach.repository import LedgerDatabase
from peach.user_messages import UserValueError
from tests.test_downloads import FakeProvider, Clock


def example(root):
    remote = FakeProvider()
    clock = Clock()
    channels = {
        "providers": [
            dict(
                key="115",
                label="Local Fixture",
                configured=True,
                target="/fixture/archive",
                can_cancel=True,
                kind="cloud",
            )
        ],
        "problems": [],
    }
    db = LedgerDatabase(fresh_ledger(root))
    service = dl.DownloadService(
        database=db,
        state_root=root / "state",
        credentials=CredentialStore(root / "example"),
        providers=lambda key: remote,
        landing=Mock(spec=dl.Landing),
        clock=clock,
        channel_catalog=lambda: channels,
        after_ingest=Mock(),
    )
    return SimpleNamespace(downloads=service, read_connection=db.read_connection), remote, channels


def submit(app, n=1, code="ABC-122", **extra):
    return view.w_download_submit(app, dict(provider="115", magnet=f"{n:040x}", code=code, **extra))


def failed_download(path):
    db = LedgerDatabase(path)
    task = dl.DownloadTask(
        id=0,
        info_hash="2" * 40,
        source_uri="magnet:?xt=urn:btih:" + "2" * 40,
        provider="115",
        display_name="865TEST-03201-javgg.net.mp4",
        target="/fixture/archive",
        state=dl.INGESTED,
        asset_id=1,
        postprocess_state=dl.POSTPROCESS_FAILED,
        submitted_at=dl.iso(1799999900.0),
        updated_at=dl.iso(1799999999.0),
    )
    dl.DownloadStore(db).save(task)


class Downloads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def compare(self, scenario):
        self.spy = Mock(wraps=self.native)
        outputs = []
        for host in (None, self.spy):
            with tempfile.TemporaryDirectory() as tmp, patch.object(native_stream, "extension", return_value=host):
                app, remote, channels = example(Path(tmp))
                try:
                    outputs.append(scenario(app, remote, channels))
                    with app.read_connection() as db:
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                        self.assertEqual(db.execute("SELECT count(*) FROM asset").fetchone()[0], 0)
                finally:
                    app.downloads.stop()
        self.assertEqual(*outputs)

    def test_a_new_submission_in_the_same_second_reuses_the_row_and_rejects_the_previous_receipt(self):
        def scenario(app, remote, channels):
            first = submit(app, code="SSIS-950C")
            old = first["task"]
            self.assertEqual(old["display_code"], "SSIS-950C")
            self.assertEqual(first["outcome"], "submitted")
            repeated = submit(app)
            self.assertEqual(repeated["outcome"], "adopted")
            self.assertEqual(old["attempt_key"], repeated["task"]["attempt_key"])
            selected = view.q_downloads(app, {})["tasks"][0]
            self.assertEqual(selected["attempt_key"], old["attempt_key"])
            confirmation = dict(id=old["id"], attempt_key=old["attempt_key"])
            stopped = view.w_download_cancel(app, confirmation)["task"]
            self.assertEqual(stopped["state"], dl.CANCELLED)
            again = submit(app, code="SSIS-950C", attempt_key=old["attempt_key"])["task"]
            self.assertEqual(again["id"], old["id"])
            self.assertEqual(again["submitted_at"], old["submitted_at"])
            self.assertNotEqual(again["attempt_key"], old["attempt_key"])
            with self.assertRaises(UserValueError) as expired:
                view.w_download_cancel(app, confirmation)
            self.assertEqual(expired.exception.status_code, 409)
            with self.assertRaises(UserValueError):
                submit(app, attempt_key=old["attempt_key"])
            self.assertEqual(len(remote.submitted), 2)
            self.assertEqual(remote.cancelled, [old["id"]])
            self.assertEqual(app.downloads.store.get(old["id"]).state, dl.SUBMITTED)
            return view.q_downloads(app, {})["tasks"]

        self.compare(scenario)
        self.assertTrue(self.spy.download_submission.called)
        self.assertTrue(self.spy.download_cancel.called)
        self.assertTrue(self.spy.download_tasks.called)

    def test_simultaneous_submits_reach_the_provider_once_and_a_disabled_cancel_stays_local(self):
        def scenario(app, remote, channels):
            start = Barrier(3)

            def send(_index):
                start.wait(timeout=6)
                return submit(app)

            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(send, range(3)))
            self.assertEqual(sorted(row["outcome"] for row in results), ["adopted", "adopted", "submitted"])
            self.assertEqual(len({r["task"]["attempt_key"] for r in results}), 1)
            self.assertEqual(len(remote.submitted), 1)
            channels["providers"][0]["can_cancel"] = False
            shown = view.q_downloads(app, {})["tasks"][0]
            self.assertFalse(shown["cancellable"])
            with self.assertRaises(UserValueError):
                view.w_download_cancel(app, {"id": shown["id"]})
            self.assertFalse(remote.cancelled)
            task = app.downloads.store.get(shown["id"])
            task.state = dl.REMOTE_DONE
            app.downloads.store.save(task)
            with patch.object(app.downloads, "channel_snapshot", side_effect=AssertionError("local stop")):
                cancelled = view.w_download_cancel(app, {"id": task.id})
            self.assertFalse(remote.cancelled)
            return cancelled

        self.compare(scenario)

    def test_a_reader_cannot_retry_and_only_the_current_failed_postprocessing_run_is_eligible(self):
        def scenario(app, remote, channels):
            service = app.downloads
            key = submit(app)["task"]["id"]
            task = service.store.get(key)
            task.state = dl.INGESTED
            task.postprocess_state = dl.POSTPROCESS_FAILED
            task.postprocessed_at = dl.iso(service.clock())
            service.store.save(task)
            service.available = False
            with self.assertRaises(UserValueError):
                view.w_download_postprocess(app, dict(id=task.id))
            service.after_ingest.assert_not_called()
            service.available = True
            current = view.q_downloads(app, {})["tasks"][0]
            with self.assertRaises(UserValueError):
                view.w_download_postprocess(app, dict(id=key, attempt_key="0" * 64))
            service.after_ingest.assert_not_called()
            request = dict(id=key, attempt_key=current["attempt_key"])
            result = view.w_download_postprocess(app, request)
            self.assertEqual(result["task"]["postprocess_state"], dl.POSTPROCESS_PENDING)
            with self.assertRaises(UserValueError):
                view.w_download_postprocess(app, request)
            service.after_ingest.assert_called_once()
            return result

        self.compare(scenario)
        self.assertTrue(self.spy.download_retry.called)

    def test_generated_download_filenames_separate_attached_letters_from_detached_editions(self):
        from itertools import product
        from peach import release_codes

        for host in (None, self.native):
            with patch.object(native_stream, "extension", return_value=host):
                for label, sep, number, letter, ending in product(
                    ("SSIS", "ADN", "IBW", "259LUXU", "300MIUM", "104DANDY", "865TEST"),
                    ("-", "_"),
                    ("31", "057", "1475", "03201"),
                    ("A", "C", "z", "AB", "uc", "-U", "-C", "-UC"),
                    (".mp4", "-javgg.net.mkv", "-4K.mp4", ".mp4.mp4"),
                ):
                    name = f"{label}{sep}{number}{letter}{ending}"
                    expected = f"{label}-{int(number):03d}"
                    if not letter.startswith("-") and (label[:3].isdigit() or (label == "IBW" and letter == "z")):
                        expected += letter.upper()
                    self.assertEqual(release_codes.download_filename(name), expected, name)
                for marker in ("FHD-31AB", "PART-31C", "CD-31A", "HD-31AB", "VOL-31C"):
                    self.assertIsNone(release_codes.download_filename(marker + ".mp4"), marker)

    def test_filename_evidence_preserves_letters_dates_and_publisher_prefixes(self):
        def scenario(app, remote, channels):
            cases = [
                ("SSIS-950C.mp4", "SSIS-950"),
                ("ADN-516C.mp4", "ADN-516"),
                ("IBW-483z.mp4", "IBW-483Z"),
                ("IBW-483x.mp4", "IBW-483"),
                ("ABW-358-UC.mp4", "ABW-358"),
                ("259LUXU-1475A.mp4", "259LUXU-1475A"),
                ("259LUXU-1475-A.mp4", "259LUXU-1475"),
                ("259LUXU-1475A-javgg.net.mp4", "259LUXU-1475A"),
                ("104DANDY-851C.mp4", "104DANDY-851C"),
                ("259LUXU-1475A 104DANDY-851C.mp4", None),
                ("092415_001.mkv", "092415_001"),
                ("865TEST-03201-javgg.net.mp4", "865TEST-3201"),
            ]
            for index, (name, _code) in enumerate(cases, 1):
                task = dl.DownloadTask(
                    id=0,
                    info_hash=f"{index:040x}",
                    source_uri="",
                    target="/fixture/archive",
                    provider="115",
                    state=dl.SUBMITTED,
                    display_name=name,
                    updated_at=dl.iso(app.downloads.clock()),
                )
                app.downloads.store.save(task)
            opened = view.q_downloads(app, {})["tasks"]
            self.assertEqual([task["display_code"] for task in reversed(opened)], [code for _, code in cases])
            # An explicit product code and a filename have different suffix rules.
            explicit = app.downloads.store.get(1)
            self.assertEqual(explicit.display_name, "SSIS-950C.mp4")
            explicit.code = "SSIS-950C"
            app.downloads.store.save(explicit)
            self.assertEqual(view.q_downloads(app, {})["tasks"][-1]["display_code"], "SSIS-950C")
            self.assertFalse(remote.submitted)
            return opened

        self.compare(scenario)

    def test_restoring_the_same_task_invalidates_a_previous_cancel_confirmation(self):
        def scenario(app, remote, channels):
            before = submit(app)["task"]
            service = app.downloads
            service.store.database.record_restored()
            with self.assertRaises(UserValueError) as conflict:
                view.w_download_cancel(app, dict(id=before["id"], attempt_key=before["attempt_key"]))
            self.assertEqual(conflict.exception.status_code, 409)
            self.assertFalse(remote.cancelled)
            fresh = view.q_downloads(app, {})["tasks"][0]
            self.assertNotEqual(fresh["attempt_key"], before["attempt_key"])
            reply = view.w_download_cancel(app, dict(id=fresh["id"], attempt_key=fresh["attempt_key"]))
            self.assertEqual(reply["task"]["state"], dl.CANCELLED)
            self.assertEqual(remote.cancelled, [fresh["id"]])
            again = submit(app, attempt_key=reply["task"]["attempt_key"])["task"]
            self.assertEqual(view.q_downloads(app, {})["tasks"][0]["attempt_key"], again["attempt_key"])
            return again

        self.compare(scenario)

    def test_insertion_between_count_and_page_appears_on_the_next_refresh_only(self):
        def scenario(app, remote, channels):
            store = app.downloads.store
            submit(app)
            inserted = []
            with store.database.write_transaction(notify=False) as connection:
                self.assertEqual(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower(), "wal")
            with app.read_connection() as connection:

                def execute(sql, *params):
                    if sql.startswith("SELECT d.*") and not inserted:
                        self.assertTrue(connection.in_transaction)
                        task = dl.DownloadTask(
                            id=0,
                            info_hash="8" * 40,
                            source_uri="",
                            target="/fixture/archive",
                            provider="115",
                            state=dl.SUBMITTED,
                            display_name="259LUXU-1475A.mp4",
                            updated_at=dl.iso(app.downloads.clock()),
                        )
                        inserted.append(store.save(task).id)
                    return connection.execute(sql, *params)

                between = SimpleNamespace(execute=execute, in_transaction=connection.in_transaction)
                with patch.object(store.database, "read_connection", return_value=nullcontext(between)):
                    count, page, tasks, more, assets = store.window(10, None, 1, "", False)
                self.assertEqual(inserted, [2])
                self.assertEqual((count, page, [row.id for row in tasks], more, assets), (1, 1, [1], False, {}))
            fresh = view.q_downloads(app, {})
            self.assertEqual(fresh["total"], 2)
            self.assertEqual([row["id"] for row in fresh["tasks"]], [2, 1])
            self.assertEqual(fresh["tasks"][0]["display_code"], "259LUXU-1475A")
            return fresh["tasks"]

        self.compare(scenario)

    def test_query_scope_and_page_cursor_match_the_visible_task_order(self):
        def scenario(app, remote, channels):
            store = app.downloads.store
            for key in range(1, 112):
                task = dl.DownloadTask(
                    id=0,
                    info_hash=f"{key:040x}",
                    source_uri="",
                    target="/fixture/archive",
                    provider="115",
                    state=dl.SUBMITTED if key % 2 else dl.CANCELLED,
                    display_name="865TEST-03201-javgg.net.mp4",
                    title="Lake_%!" if key % 3 == 0 else "LakeZZZ!",
                    updated_at=dl.iso(app.downloads.clock()),
                    failure_detail="waiting" if key % 5 == 0 else None,
                )
                store.save(task)
            full = view.q_downloads(app, {"limit": "10"})
            self.assertEqual(full["total"], 111)
            self.assertEqual(full["tasks"][0]["display_code"], "865TEST-3201")
            cursor = view.q_downloads(app, dict(limit=10, before_id=full["next_before_id"]))
            self.assertEqual(cursor["tasks"], view.q_downloads(app, dict(limit=10, page=2))["tasks"])
            self.assertEqual(view.q_downloads(app, dict(limit=10, page=999))["page"], 12)
            literal = view.q_downloads(app, dict(q="_%!"))
            self.assertEqual([t["id"] for t in literal["tasks"]], list(range(111, 0, -3)))
            issues = view.q_downloads(app, dict(reconciliation="1"))
            self.assertEqual(
                [t["id"] for t in issues["tasks"]], [i for i in range(111, 0, -1) if i % 2 == 1 and i % 5 == 0]
            )
            for bad in (True, False, 1.5, 2**70, "²", "1.0", "bad", 0, -1):
                with self.assertRaises(ValueError):
                    view.q_downloads(app, dict(before_id=bad))
                with self.assertRaises(ValueError):
                    view.w_download_cancel(app, dict(id=bad))
            self.assertFalse(remote.cancelled)
            return (full, issues)

        self.compare(scenario)


class DownloadPage(unittest.TestCase):
    @desktop_playback
    def test_real_task_controls_with_an_offline_channel(self):
        from tests.test_native_follow_cycle import local_source_images
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        failed_download(server.db)
        with catalog_server({}, installer=install_download_channel) as paths:
            server.visit("download-tasks")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(
                db.execute("SELECT id,state,postprocess_state FROM download_task ORDER BY id").fetchall(),
                [(1, "ingested", "complete"), (2, "submitted", "not_requested")],
            )
            self.assertEqual(
                db.execute("SELECT task_id,outcome FROM download_submission ORDER BY id").fetchall(),
                [(2, "submitted"), (2, "submitted")],
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
