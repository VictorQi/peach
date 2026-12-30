"""新作列表只读指定范围，变更时核对作品，批量操作保留所见顺序。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import entities, feeds, native_stream, web_feeds as view
from peach.user_messages import UserValueError
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_new_titles
from support.native_stream import playback_sample, playback_module
from tests.test_native_subscriptions import application


def new_titles(db):
    from peach import feeds, entities

    moment = "2026-06-01T00:00:00Z"
    db.execute(
        "INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
        "VALUES(71,'performer','Lake Studio',?,?,?)",
        (entities.normalize_entity_name("Lake Studio"), moment, moment),
    )
    db.execute(
        "INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(1,71,'performer','user:manual',1)"
    )
    key = feeds.add_source(db, url="https://javdb.com/actors/Lake1", name="Lake Studio", entity_id=71)
    for code in ("SSIS-950C", "PCHX-311", "PCHX-312"):
        db.execute(
            "INSERT INTO feed_discovery(code,source_id,title,release_date,discovered_at) VALUES(?,?,?,'2026-05-01',?)",
            (code, key, "Lake " + code, moment),
        )
        db.execute("INSERT INTO feed_discovery_entity(discovery_id,entity_id) VALUES(last_insert_rowid(),71)")
    db.execute("UPDATE feed_discovery SET performers='Lake Studio' WHERE id=1")


def inventory(db):
    moment = "2026-01-01T00:00:00Z"
    for index in range(153):
        item = "PCHX-" + str(100 + index)
        feeds.create_shell(
            db, item, source_id=None, title="Lake " + item, link=None, now=moment, known_library_keys=set()
        )


class FreshReleases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def compare(self, case):
        answers = []
        self.spy = Mock(wraps=self.module)
        for host in (None, self.spy):
            with tempfile.TemporaryDirectory() as root, patch.object(native_stream, "extension", return_value=host):
                app = application(Path(root))
                try:
                    with app.database.write_transaction() as db:
                        inventory(db)
                    with patch.object(view.web_wants, "start_scrape") as fetch:
                        answers.append(case(app, fetch))
                    with app.database.read_connection() as db:
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*answers)

    def test_bounds_sorting_and_exact_names_resolve_before_ambiguous_aliases(self):
        def scenario(app, fetch):
            with app.database.write_transaction() as db:
                actor = view.create_followed_performer(db, "Lake")
                other = view.create_followed_performer(db, "Hill")
                for name, person in (("Lake", other), ("Alias", actor), ("Common", actor), ("Common", other)):
                    db.execute(
                        "INSERT INTO entity_alias(entity_id,alias,normalized_alias,source) VALUES(?,?,?,'user:manual')",
                        (person, name, entities.normalize_entity_name(name)),
                    )
                db.execute("UPDATE feed_discovery SET performers='Lake、Alias、Common、Hill、Unknown' WHERE id=153")
                db.execute("INSERT INTO feed_discovery_entity(discovery_id,entity_id) VALUES(153,?)", (actor,))
            first = view.q_feed_discoveries(app, dict(entity=actor))
            self.assertEqual([item["id"] for item in first["items"]], [153])
            self.assertFalse(first["more"])
            people = first["items"][0]["performer_refs"]
            self.assertEqual(
                [(p["name"], p["id"]) for p in people],
                [("Lake", actor), ("Common", None), ("Hill", other), ("Unknown", None)],
            )
            for limit, n in (
                (-2, 24),
                (-1, 24),
                ("0", 24),
                (True, 24),
                (0.5, 24),
                ("invalid", 24),
                ("20", 20),
                (300, 100),
            ):
                page = view.q_feed_discoveries(app, dict(limit=limit))
                self.assertTrue(page["more"])
                self.assertEqual([r["id"] for r in page["items"]], list(range(153, 153 - n, -1)))
            fetch.assert_not_called()
            return [(r["id"], r["code"]) for r in page["items"]]

        self.compare(scenario)
        self.assertTrue(self.spy.feed_new_page.called)
        self.assertTrue(self.spy.feed_new_people.called)

    def test_changes_are_idempotent_only_and_mixed_or_reused_ids_are_refused(self):
        def scenario(app, fetch):
            item = view.q_feed_discoveries(app, dict(limit=1))["items"][0]
            mark = lambda action, ids, **extra: view.w_feed_discovery(app, dict(action=action, ids=ids, **extra))
            for ids in ([True, 1], [1, "2"], [1, 0], [1, None], [1, 2**66], [1] * 1001, [-1], []):
                with self.assertRaises(ValueError):
                    mark("read", ids)
            for action in ("read", "unread", "ignore", "unignore"):
                result = mark(action, [2, 1, 2])
                self.assertEqual(result["affected"], 2)
                if action == "read":
                    self.assertEqual(result["changed_ids"], [2, 1])
                self.assertEqual(mark(action, [1, 2])["affected"], 0)
            stale = {str(item["id"]): item["entry_key"]}
            with app.database.write_transaction() as db:
                db.execute("UPDATE feed_discovery SET code='ABP-123A' WHERE id=?", (item["id"],))
            for action in ("read", "ignore", "want", "unwant"):
                with self.assertRaises(UserValueError) as late:
                    mark(action, [item["id"]], entries=stale)
                self.assertEqual(late.exception.status_code, 409)
            with self.assertRaises(UserValueError):
                mark("read", [3, 9900])
            with app.database.read_connection() as db:
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM feed_discovery WHERE read_at IS NOT NULL OR ignored_at IS NOT NULL"
                    ).fetchone()[0],
                    0,
                )
            fetch.assert_not_called()
            return True

        self.compare(scenario)
        self.assertTrue(self.spy.feed_new_targets.called)
        self.assertTrue(self.spy.feed_new_mark.called)

    def test_another_connection_cannot_replace_a_selected_title_between_validation_and_marking(self):
        def scenario(app, fetch):
            item = view.q_feed_discoveries(app, {"limit": 1})["items"][0]
            original = view._selected_discoveries

            def check(connection, body):
                rows = original(connection, body)
                with closing(sqlite3.connect(app.database.db_path, timeout=0)) as other:
                    with self.assertRaises(sqlite3.OperationalError) as blocked, other:
                        other.execute("UPDATE feed_discovery SET code='EXM-100' WHERE id=?", (item["id"],))
                    self.assertEqual(blocked.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                return rows

            with patch.object(view, "_selected_discoveries", side_effect=check):
                applied = view.w_feed_discovery(
                    app,
                    {
                        "action": "read",
                        "ids": [item["id"]],
                        "entries": {str(item["id"]): item["entry_key"]},
                    },
                )
            self.assertEqual(applied["changed_ids"], [item["id"]])
            with app.database.read_connection() as db:
                self.assertEqual(
                    db.execute("SELECT code FROM feed_discovery WHERE read_at IS NOT NULL").fetchone()[0],
                    item["code"],
                )
            fetch.assert_not_called()
            return applied

        self.compare(scenario)

    def test_batch_wants_keep_selection_order_and_skip_hidden_or_already_wanted_rows(self):
        def scenario(app, fetch):
            def change(action, ids, **opts):
                return view.w_feed_discovery(app, dict(action=action, ids=ids, **opts))

            change("ignore", [3])
            change("want", [2])
            fetch.reset_mock()
            ids = [4, 2, 3, 1, 1, 10]
            first = change("want", ids, only_new=True)
            self.assertEqual(first["changed_ids"], [4, 1, 10])
            self.assertEqual(change("want", ids, only_new=True)["affected"], 0)
            fetch.assert_called_once()
            with app.database.read_connection() as db:
                self.assertEqual(
                    [r[0] for r in db.execute("SELECT code FROM want_item ORDER BY id")],
                    ["PCHX-101", "PCHX-103", "PCHX-100", "PCHX-109"],
                )
            self.assertEqual(change("unwant", first["changed_ids"])["affected"], 3)
            self.assertEqual(change("ignore", [2])["affected"], 1)
            with app.database.read_connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM want_item").fetchone()[0], 0)
            return first

        self.compare(scenario)
        self.assertTrue(self.spy.feed_new_wants.called)

    def test_late_failure_keeps_both_the_want_snapshot_and_all_discovery_statuses(self):
        def scenario(app, fetch):
            with app.database.write_transaction() as db:
                db.execute("UPDATE feed_discovery SET code='MCSR-640-02' WHERE id=2")
            for only_new in (False, True):
                with self.assertRaises(ValueError):
                    view.w_feed_discovery(app, dict(action="want", ids=[1, 2], only_new=only_new))
            fetch.assert_not_called()
            view.w_feed_discovery(app, dict(action="want", ids=[1]))
            with patch.object(view.wants, "drop_codes", side_effect=RuntimeError("simulated failure")):
                with self.assertRaises(RuntimeError):
                    view.w_feed_discovery(app, dict(action="ignore", ids=[1, 3]))
            with app.database.read_connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM want_item").fetchone()[0], 1)
                self.assertEqual(
                    db.execute("SELECT count(*) FROM feed_discovery WHERE ignored_at IS NOT NULL").fetchone()[0], 0
                )
            return True

        self.compare(scenario)


class FreshPage(unittest.TestCase):
    @desktop_playback
    def test_the_original_profile_keeps_the_letter_suffix_and_only_updates_confirmed_titles(self):
        from tests.test_web_e2e import offline_attempts
        from tests.test_native_follow_cycle import local_source_images

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with closing(sqlite3.connect(server.db)) as db, db:
            new_titles(db)
        with catalog_server({}, installer=install_new_titles) as paths:
            server.visit("feed-new")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT code FROM want_item ORDER BY id").fetchall(), [("SSIS-950C",)])
            self.assertEqual(
                db.execute(
                    "SELECT id,read_at IS NOT NULL,ignored_at IS NOT NULL FROM feed_discovery ORDER BY id"
                ).fetchall(),
                [(1, 0, 0), (2, 1, 0), (3, 0, 1)],
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
