"""保存已有资源关联。只复用预制账本，资产表受触发器保护。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, wants, web_follow as view
from peach.follow import FollowSourceError
from peach.follow_store import FollowStore
from peach.user_messages import UserValueError
from peach.web_contract import WebContract
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_sample, playback_module
from tests.test_native_follow_history import register_posts


def linked_posts(db):
    register_posts(db, total=2)
    assert db.execute("SELECT count(*) FROM asset WHERE id=1").fetchone()[0] == 1
    db.executescript("""
        CREATE TRIGGER guard_linked_insert BEFORE INSERT ON asset BEGIN SELECT RAISE(ABORT,'protected inventory'); END;
        CREATE TRIGGER guard_linked_update BEFORE UPDATE ON asset BEGIN SELECT RAISE(ABORT,'protected inventory'); END;
        CREATE TRIGGER guard_linked_delete BEFORE DELETE ON asset BEGIN SELECT RAISE(ABORT,'protected inventory'); END;
    """)
    db.execute("UPDATE follow_item SET asset_id=1,status='seen'")
    wants.add_follow(db, 1)
    wants.add_follow(db, 2)


def read_rows(app):
    with app.database.read_connection() as db:
        items = [tuple(r) for r in db.execute("SELECT id,status,asset_id FROM follow_item ORDER BY id")]
        wanted = [
            tuple(r) for r in db.execute("SELECT follow_item_id,state,acquired_asset_id FROM want_item ORDER BY id")
        ]
        return items, wanted


@desktop_playback
class ExistingLink(unittest.TestCase):
    def setUp(self):
        self.native = Mock(wraps=playback_module())
        self.server, _movie = playback_sample(self, subtitles=False)
        with closing(sqlite3.connect(self.server.db)) as db, db:
            db.row_factory = sqlite3.Row
            linked_posts(db)
            self.unchanged = [tuple(row) for row in db.execute("SELECT * FROM asset ORDER BY id")]

    def replay(self, run):
        results = []
        for engine in (None, self.native):
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(native_stream, "extension", return_value=engine),
            ):
                root = Path(folder)
                sample = fresh_ledger(root)
                with closing(sqlite3.connect(self.server.db)) as source, closing(sqlite3.connect(sample)) as db:
                    source.backup(db)
                app = WebContract(
                    sample,
                    cover_root=root / "covers",
                    candidate_root=root / "generated",
                    follow_secrets_root=root / "secrets",
                    follow_state_root=root / "state",
                    follow_shared_root=root / "shared",
                    follow_sources_root=root / "sources",
                )
                app.followups.stop()
                try:
                    results.append(run(app))
                    with app.database.read_connection() as db:
                        self.assertEqual(
                            self.unchanged, [tuple(row) for row in db.execute("SELECT * FROM asset ORDER BY id")]
                        )
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*results)

    def test_known_links_need_no_attachment_projection_but_invalid_hidden_state_blocks_the_batch(self):
        def scenario(app):
            first = view.q_follow(app, {"item": "1"})["groups"][0]["primary"]
            request = {"item": 1, "entries": {"1": first["entry_key"]}}
            with patch.object(FollowStore, "_row", side_effect=AssertionError("full attachment read")):
                self.assertEqual(view.w_follow_save(app, request)["asset_id"], 1)
                with self.assertRaises(UserValueError) as stale:
                    view.w_follow_save(app, {"item": 1, "entries": {"1": "0" * 64}})
                self.assertEqual(stale.exception.status_code, 409)
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET hidden_media_json='{' WHERE id=2")
            before = read_rows(app)
            with self.assertRaises(FollowSourceError):
                view.w_follow_save(app, {"items": [1, 2]})
            self.assertEqual(read_rows(app), before)
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET hidden_media_json='[]' WHERE id=2")
            return view.w_follow_save(app, {"items": [1, 2]})

        self.replay(scenario)

    def test_saving_existing_links_marks_the_exact_items_and_repeated_requests_keep_the_first_receipt(self):
        def scenario(app):
            with app.database.write_transaction() as db:
                with self.assertRaises(FollowSourceError):
                    FollowStore(lambda: db).save_asset(1)
            posts = [view.q_follow(app, {"item": str(i)})["groups"][0]["primary"] for i in (1, 2)]
            entries = {str(p["id"]): p["entry_key"] for p in posts}
            command = dict(items=[2, 1, 2], entries=entries)
            done = view.w_follow_save(app, command)
            self.assertEqual(done, dict(items=[2, 1], asset_ids=[1, 1], ok=True))
            self.assertEqual(
                read_rows(app), ([(1, "saved", 1), (2, "saved", 1)], [(1, "acquired", 1), (2, "acquired", 1)])
            )
            with app.database.read_connection() as db:
                receipt = db.execute("SELECT acquired_batch FROM want_item ORDER BY id").fetchone()[0]
                self.assertTrue(receipt)
            self.assertEqual(view.w_follow_save(app, command), done)
            with app.database.read_connection() as db:
                self.assertEqual(
                    [r[0] for r in db.execute("SELECT acquired_batch FROM want_item")], [receipt, receipt]
                )
            return done

        self.replay(scenario)
        self.assertTrue(self.native.follow_save_plan.called)
        self.assertTrue(self.native.follow_save_links.called)
        self.assertTrue(self.native.want_acquire.called)

    def test_stale_missing_and_paused_members_leave_the_entire_selection_unchanged(self):
        def scenario(app):
            before = read_rows(app)
            request = dict(items=[1, 2], entries={"1": "0" * 64, "2": "1" * 64})
            with self.assertRaises(UserValueError) as mismatch:
                view.w_follow_save(app, request)
            self.assertEqual(mismatch.exception.status_code, 409)
            with self.assertRaises(FollowSourceError):
                view.w_follow_save(app, {"items": [1, 2, 999]})
            with app.database.write_transaction() as db:
                FollowStore(lambda: db).set_enabled(2, False)
            with self.assertRaises(UserValueError):
                view.w_follow_save(app, dict(items=[1, 2]))
            with self.assertRaises(FollowSourceError):
                view.w_follow_save(app, {"items": [1, 2, 999]})
            self.assertEqual(read_rows(app), before)
            return before

        self.replay(scenario)

    def test_concurrent_save_requests_keep_one_batch_and_only_touch_selected_statuses(self):
        def scenario(app):
            barrier = Barrier(2)

            def run(number):
                barrier.wait(timeout=5)
                return view.w_follow_save(app, dict(item=number))

            with ThreadPoolExecutor(max_workers=2) as pool:
                receipts = list(pool.map(run, [1, 1]))
            self.assertEqual(receipts[0], receipts[1])
            with app.database.read_connection() as db:
                batches = list(db.execute("SELECT DISTINCT acquired_batch FROM want_item WHERE state='acquired'"))
                self.assertEqual(len(batches), 1)
                self.assertTrue(batches[0][0])
            self.assertEqual(read_rows(app)[0], [(1, "saved", 1), (2, "seen", 1)])
            return receipts[0]

        self.replay(scenario)

    def test_acquisition_preserves_order_and_skips_already_completed_receipts_in_large_batches(self):
        def scenario(app):
            with app.database.write_transaction() as db:
                register_posts(db, total=512)
                keys = [row[0] for row in db.execute("SELECT id FROM follow_item ORDER BY id")]
                self.assertEqual(len(keys), 512)
                db.execute("UPDATE follow_item SET asset_id=1,status='seen'")
                for item in keys:
                    wants.add_follow(db, item)
            result = view.w_follow_save(app, dict(items=keys[::-1]))
            self.assertEqual(result["items"], keys[::-1])
            self.assertEqual(result["asset_ids"], [1] * 512)
            with app.database.read_connection() as db:
                self.assertEqual(
                    tuple(
                        db.execute(
                            "SELECT count(*),count(distinct acquired_batch) FROM want_item WHERE state='acquired'"
                        ).fetchone()
                    ),
                    (512, 1),
                )
                self.assertEqual(
                    db.execute("SELECT count(*) FROM follow_item WHERE status='saved'").fetchone()[0], 512
                )
            self.assertEqual(view.w_follow_save(app, dict(items=keys[::-1])), result)
            return result

        self.replay(scenario)
        self.native.want_acquire.assert_called_once()

    def test_a_reused_item_number_does_not_receive_the_previous_item_confirmation(self):
        def scenario(app):
            item = view.q_follow(app, {"item": "1"})["groups"][0]["primary"]
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET external_id='other-work' WHERE id=1")
            before = read_rows(app)
            with self.assertRaises(UserValueError) as stale:
                view.w_follow_save(app, {"item": 1, "entries": {"1": item["entry_key"]}})
            self.assertEqual(stale.exception.status_code, 409)
            self.assertEqual(read_rows(app), before)
            return before

        self.replay(scenario)

    def test_failed_want_reconciliation_rolls_back_the_save(self):
        def scenario(app):
            original = read_rows(app)
            with patch.object(wants, "reconcile", side_effect=RuntimeError("rollback")):
                with self.assertRaises(RuntimeError):
                    view.w_follow_save(app, dict(items=[1, 2]))
            self.assertEqual(read_rows(app), original)
            result = view.w_follow_save(app, dict(item=1))
            self.assertEqual(result["asset_id"], 1)
            self.assertEqual(read_rows(app)[0], [(1, "saved", 1), (2, "seen", 1)])
            return result

        self.replay(scenario)

    def test_original_page_saves_only_its_link_and_checks_the_next_revision(self):
        from tests.test_web_e2e import offline_attempts

        self.server.visit("follow-save")
        self.assertFalse(offline_attempts((self.server.root / "serve.log").read_text("utf8"), self.server.proxy))
        with closing(sqlite3.connect(self.server.db)) as db:
            self.assertEqual(
                db.execute("SELECT id,status,asset_id FROM follow_item ORDER BY id").fetchall(),
                [(1, "saved", 1), (2, "saved", 1)],
            )
            self.assertEqual(
                db.execute("SELECT state,acquired_asset_id FROM want_item ORDER BY id").fetchall(),
                [("acquired", 1), ("acquired", 1)],
            )
            self.assertEqual(self.unchanged, db.execute("SELECT * FROM asset ORDER BY id").fetchall())
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
