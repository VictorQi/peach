"""原关注列表、详情和批量标记使用同一份账本。测试不访问外部来源。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import random
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, web_follow as view
from peach.follow_store import FollowStore
from peach.user_messages import UserValueError
from peach.web_contract import WebContract, dispatch_api_get, dispatch_api_post
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import media_server, playback_module


def register_posts(connection, *, total=53):
    from datetime import datetime, timezone
    from peach.follow_sources import FollowCandidate, SourceFetch
    from peach.follow_store import FollowStore
    from hashlib import sha256

    moment = datetime(2026, 8, 25, 9, 0, tzinfo=timezone.utc)
    store = FollowStore(lambda: connection)
    for offset in range(2):
        provider, ref = "iwara", f"creator{offset}"
        base = f"https://updates.example.invalid/{ref}"
        source = store.register(
            provider=provider, ref=ref, label=("湖畔画室", "山间工作室")[offset], url=base, moment=moment
        )
        posts = []
        for index in range(offset, total, 2):
            name = sha256(str(index).encode()).hexdigest()[:12]
            posts.append(
                FollowCandidate(
                    provider=provider,
                    external_id=str(8100 + index),
                    title=f"{name} {index + 1} 号",
                    url=f"{base}/posts/{index}",
                    duration=35 + index % 10,
                    extra={"score": (index * 59) % 11, "media_kind": "video"},
                    published_at="2026-08-18T00:00:00Z",
                )
            )
        store.record(
            source,
            SourceFetch(
                provider=provider,
                ref=ref,
                request_url=base,
                semantics="work",
                candidates=tuple(posts),
                raw_body=b"<html/>",
            ),
            moment=moment,
        )


def read(app, **args):
    return dispatch_api_get(app, "/api/follow", args)


def change(app, **body):
    return dispatch_api_post(app, "/api/follow/status", body)


class FollowHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def replay(self, run):
        results = []
        for module in (None, self.spy):
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(native_stream, "extension", return_value=module),
            ):
                base = Path(folder).resolve()
                app = WebContract(
                    fresh_ledger(base),
                    cover_root=base / "covers",
                    candidate_root=base / "generated",
                    follow_secrets_root=base / "secrets",
                    follow_state_root=base / "state",
                    follow_shared_root=base / "shared",
                    follow_sources_root=base / "sources",
                )
                try:
                    app.followups.stop()
                    with app.database.write_transaction() as connection:
                        register_posts(connection)
                    with patch.object(view, "run_check", side_effect=AssertionError("read starts a fetch")):
                        results.append(run(app))
                    with app.database.read_connection() as db:
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*results)

    def test_tied_dates_paging_and_source_filters_are_stable_even_after_status_changes(self):
        def scenario(app):
            change(app, items=list(range(1, 54, 3)), to="seen")
            rng = random.Random(0x5342)
            pages = []
            with app.database.read_connection() as db:
                store = FollowStore(lambda: db)
                for _ in range(512):
                    source = rng.choice((1, 2, None, 99))
                    states = rng.choice(((), ("new",), ("seen",), ("new", "ignored")))
                    start, length = rng.randrange(56), rng.randrange(1, 25)
                    result = store.items(source_id=source, statuses=states, limit=length, offset=start)
                    expected = [
                        i
                        for i in reversed(range(1, 54))
                        if (not source or source == (1 if i <= 27 else 2))
                        and (not states or ("seen" if i % 3 == 1 else "new") in states)
                    ]
                    page = [item.id for item in result]
                    self.assertEqual(page, expected[start : start + length])
                    pages.append(page)
                self.assertEqual(store.item(53).id, 53)
                self.assertIsNone(store.item(54))
            for sort in ("new", "dur", "hot", "rand"):
                for direction in ("asc", "desc"):
                    ids = []
                    for offset in (0, 24, 48):
                        reply = read(app, limit="24", offset=str(offset), sort=sort, dir=direction, seed="99991")
                        self.assertEqual(reply["has_more"], offset < 48)
                        self.assertEqual((reply["counts"]["new"], reply["counts"]["seen"]), (35, 18))
                        ids.extend(g["primary"]["id"] for g in reply["groups"])
                    self.assertEqual(sorted(ids), list(range(1, 54)))
                    pages.append(ids)
            return pages

        self.replay(scenario)
        self.assertTrue(self.spy.follow_posts.called)
        self.assertTrue(self.spy.follow_post.called)
        self.assertTrue(self.spy.follow_order.called)

    def test_tied_rank_and_invalid_scores_keep_id_order_without_repeated_cache_sorting(self):
        def scenario(app):
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET metadata_json=json_set(metadata_json,'$.score','NaN') WHERE id=53")
                db.execute("UPDATE follow_item SET metadata_json=json_set(metadata_json,'$.score','Inf') WHERE id=52")
            page = read(app, limit="53", sort="hot")
            ids = [g["primary"]["id"] for g in page["groups"]]
            self.assertNotIn(52, ids[:20])
            self.assertNotIn(53, ids[:20])
            with patch.object(view, "_item_rank", side_effect=AssertionError("already ranked")):
                later = read(app, offset="24", limit="24", sort="hot")
            self.assertEqual([g["primary"]["id"] for g in later["groups"]], ids[24:48])
            return ids

        self.replay(scenario)

    def test_repeated_marks_restore_the_batch_and_late_undo_preserves_a_newer_choice(self):
        def scenario(app):
            response = change(app, items=[52, 52, 53], to="seen", expected="new")
            self.assertEqual(response["previous"], {"52": "new", "53": "new"})
            self.assertEqual(response["items"], [52, 53])
            restored = change(app, items=response["items"], previous=response["previous"], expected="seen")
            self.assertEqual(restored["previous"], {"52": "seen", "53": "seen"})
            change(app, item=53, to="ignored", expected="new")
            with self.assertRaises(UserValueError) as failed:
                change(app, items=[52, 53], to="seen", expected="new")
            self.assertEqual(failed.exception.status_code, 409)
            self.assertEqual(read(app, item="53")["groups"][0]["primary"]["status"], "ignored")
            summary = read(app, summary="1")
            self.assertEqual(summary["counts"], {"new": 52, "ignored": 1, "seen": 0, "saved": 0})
            self.assertFalse(summary["groups"])
            return response, restored, summary["counts"]

        self.replay(scenario)
        self.assertTrue(self.spy.follow_status.called)

    def test_unknown_batch_members_invalid_ids_and_unlinked_saved_state_do_not_write(self):
        def scenario(app):
            for body in [
                dict(item=True, to="ignored"),
                dict(item=1, items=[2], to="seen"),
                dict(items=[1, 2, False], to="seen"),
                dict(items=[2, 54], to="ignored"),
                dict(item=1, previous={"1": "saved"}),
                dict(item=1, previous={"2": "seen"}),
                dict(item=1, to="saved"),
                dict(item=1, to="seen", expected=8),
                dict(item=2**63, to="new"),
            ]:
                with self.subTest(body=body), self.assertRaises(ValueError):
                    change(app, **body)
            counts = read(app, summary="1")["counts"]
            self.assertEqual(counts["new"], 53)
            return counts

        self.replay(scenario)

    def test_an_old_receipt_cannot_mark_a_replacement_with_the_same_row_id(self):
        def scenario(app):
            original = read(app, item="53")["groups"][0]["primary"]
            key = original["entry_key"]
            self.assertEqual(len(key), 64)
            change(app, item=53, to="seen", expected="new", entries={"53": key})
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET external_id='new-source-entry' WHERE id=53")
            with self.assertRaises(UserValueError) as past:
                change(app, item=53, to="new", expected="seen", entries={"53": key})
            self.assertEqual(past.exception.status_code, 409)
            current = read(app, item="53")["groups"][0]["primary"]
            self.assertNotEqual(current["entry_key"], key)
            self.assertEqual(current["status"], "seen")
            with self.assertRaises(ValueError):
                change(app, items=[52, 53], to="new", entries={"53": current["entry_key"]})
            return key, current["entry_key"]

        self.replay(scenario)
        self.assertTrue(self.spy.follow_entry_key.called)

    def test_undoing_an_unignore_removes_only_the_matching_pending_want(self):
        from peach import wants

        def scenario(app):
            with app.database.write_transaction() as db:
                wants.add_follow(db, 1)
                wants.add_follow(db, 2)
            change(app, items=[1, 2], previous={"1": "ignored", "2": "seen"}, expected="new")
            with app.database.read_connection() as db:
                rows = [row[0] for row in db.execute("SELECT follow_item_id FROM want_item")]
                self.assertEqual(rows, [2])
            return rows

        self.replay(scenario)

    def test_two_pages_reject_any_late_overwrite_and_leave_the_whole_failed_batch_untouched(self):
        def scenario(app):
            with app.database.write_transaction() as db:
                db.execute(
                    "WITH RECURSIVE ids(i) AS (VALUES(54) UNION ALL SELECT i+1 FROM ids WHERE i<1500)"
                    " INSERT INTO follow_item(id,source_id,external_id,title,release_key,first_seen_at,last_seen_at)"
                    " SELECT i,1,'fixture-'||i,'City '||i,'test-'||i,'2026-01-01','2026-01-01' FROM ids"
                )
            head, tail = list(range(1, 1001)), list(range(1001, 1501))
            self.assertEqual(change(app, items=head, to="seen", expected="new")["items"], head)
            change(app, item=1500, to="ignored", expected="new")
            with self.assertRaises(UserValueError) as delayed:
                change(app, items=tail, to="seen", expected="new")
            self.assertEqual(delayed.exception.status_code, 409)
            with self.assertRaises(ValueError):
                change(app, items=[*head, 1001], to="ignored")
            with app.database.read_connection() as db:
                rows = [
                    tuple(row)
                    for row in db.execute("SELECT status,count(*) FROM follow_item GROUP BY status ORDER BY status")
                ]
                self.assertEqual(rows, [("ignored", 1), ("new", 499), ("seen", 1000)])
            return rows

        self.replay(scenario)

    def test_concurrent_receipts_and_rollback_preserve_manual_choices(self):
        def scenario(app):
            barrier = Barrier(2)

            def edit(target):
                barrier.wait(timeout=5)
                try:
                    return change(app, item=1, to=target, expected="new")["status"]
                except UserValueError as error:
                    self.assertEqual(error.status_code, 409)
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                values = list(pool.map(edit, ["seen", "ignored"]))
            self.assertEqual(values.count(None), 1)
            winner = next(value for value in values if value)
            self.assertEqual(read(app, item="1")["groups"][0]["primary"]["status"], winner)
            with patch("peach.wants.drop_follow_items", side_effect=RuntimeError("rollback")):
                with self.assertRaises(RuntimeError):
                    change(app, items=[3, 4], to="ignored", expected="new")
            self.assertEqual(read(app, summary="1")["counts"]["new"], 52)
            return 52

        self.replay(scenario)


class OriginalHistory(unittest.TestCase):
    @desktop_playback
    def test_follow_list_and_detail_use_the_same_status_and_receipt(self):
        from tests.test_web_e2e import offline_attempts

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            register_posts(db)
        server.visit("follow-history")
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT id FROM follow_item WHERE status='seen'").fetchall(), [(53,)])
            self.assertEqual(db.execute("SELECT count(*) FROM follow_item WHERE status='new'").fetchone()[0], 52)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
