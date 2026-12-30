"""关注作者归组及同名确认。只处理临时账本中的合成作者。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, follow_creators
from peach.entities import normalize_entity_name
from peach.follow_store import FollowStore
from peach.user_messages import UserValueError
from support.ledger import fresh_ledger
from support.conditions import desktop_playback
from support.native_stream import playback_module, media_server
from support.native_release import catalog_server, install_authors
from tests.test_native_follow_index import seed_aliases, author_avatar


def local_profile_images(root):
    from PIL import Image
    from peach import link_marks

    author_avatar(root)
    icon = link_marks.cached_path(root / "generated" / "link-marks", "https://creator0.fanbox.cc/")
    icon.parent.mkdir(exist_ok=True, parents=True)
    Image.new("RGB", (32, 32), (115, 120, 200)).save(icon, format="PNG")


def seed_owner(connection):
    seed_aliases(connection)
    name = "Lunar Studio"
    return connection.execute(
        "INSERT INTO entity(kind,canonical_name,normalized_name,created_at,updated_at)"
        " VALUES('creator',?,?,'2026-01-01','2026-01-01')",
        (name, normalize_entity_name(name)),
    ).lastrowid


class AuthorBindings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.native)

    def compare(self, run):
        results = []
        for module in (None, self.spy):
            with tempfile.TemporaryDirectory() as tmp, patch.object(native_stream, "extension", return_value=module):
                with closing(sqlite3.connect(fresh_ledger(Path(tmp)))) as db, db:
                    db.row_factory = sqlite3.Row
                    value = run(db, FollowStore(lambda: db))
                    results.append(value)
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(*results)

    def test_late_confirmation_cannot_collect_another_source_added_while_the_profile_was_open(self):
        def scenario(db, store):
            owner = seed_owner(db)
            [old] = follow_creators.held_for(db, owner)
            store.register(provider="iwara", ref="fresh_name", url="https://example.invalid/new", label="BlueLake")
            with self.assertRaises(UserValueError) as failed:
                follow_creators.confirm(db, owner, old.key, revision=old.revision)
            self.assertEqual(failed.exception.status_code, 409)
            self.assertEqual(db.execute("SELECT COUNT(entity_id) FROM follow_source").fetchone()[0], 0)
            [changed] = follow_creators.held_for(db, owner)
            self.assertNotEqual(old.revision, changed.revision)
            result = follow_creators.confirm(db, owner, changed.key, revision=changed.revision)
            self.assertEqual(result["bound"], 3)
            with self.assertRaises(UserValueError) as repeated:
                follow_creators.confirm(db, owner, changed.key, revision=changed.revision)
            self.assertEqual(repeated.exception.status_code, 409)
            return result

        self.compare(scenario)

    def test_a_replaced_group_cannot_inherit_an_old_creation_plan(self):
        def scenario(db, store):
            first = store.register(
                provider="iwara", ref="first", label="Test Lake", url="https://example.invalid/first"
            )
            old = follow_creators.plan(db)
            self.assertEqual([row.action for row in old], ["create"])
            store.remove_source(first)
            new = store.register(
                provider="iwara", ref="second", label="Test Lake", url="https://example.invalid/second"
            )
            self.assertEqual(first, new)
            stale = follow_creators.apply(db, old, batch="demo-before")
            self.assertEqual((stale["created"], stale["bound"]), (0, 0))
            self.assertEqual(db.execute("SELECT count(*) FROM entity WHERE kind='creator'").fetchone()[0], 0)
            current = follow_creators.plan(db)
            applied = follow_creators.apply(db, current, batch="demo-now")
            self.assertEqual((applied["created"], applied["bound"]), (1, 1))
            repeated = follow_creators.apply(db, current, batch="demo-now")
            self.assertEqual((repeated["created"], repeated["bound"]), (0, 0))
            return applied

        self.compare(scenario)

    def test_batch_rechecks_ownership_once_before_associating_sources(self):
        def scenario(db, store):
            for index in range(128):
                store.register(
                    provider="iwara",
                    ref=f"b{index}",
                    label=f"Creator Season {index}",
                    url=f"https://example.invalid/b{index}",
                )
            batch = follow_creators.plan(db)
            self.assertEqual(sum(row.action == "create" for row in batch), 128)
            queries = []
            db.set_trace_callback(
                lambda query: queries.append(1) if "FROM entity " in query and "normalized_name" in query else None
            )
            try:
                applied = follow_creators.apply(db, batch, batch="demo-follow")
            finally:
                db.set_trace_callback(None)
            self.assertEqual((applied["created"], applied["bound"]), (128, 128))
            self.assertEqual(sum(queries), 1)
            return applied

        self.compare(scenario)

    def test_shared_alias_does_not_suggest_the_first_of_two_owner_ids(self):
        def scenario(db, store):
            ids = []
            for name in ("West Art", "East Art"):
                identity = db.execute(
                    "INSERT INTO entity(kind,canonical_name,normalized_name,created_at,updated_at)"
                    " VALUES('creator',?,?,'x','x')",
                    (name, normalize_entity_name(name)),
                ).lastrowid
                ids.append(identity)
                db.execute(
                    "INSERT INTO entity_alias(entity_id,alias,normalized_alias,source) VALUES(?,?,?,'manual')",
                    (identity, "Mira Day", normalize_entity_name("Mira Day")),
                )
            source = store.register(
                provider="iwara", ref="mira_example", url="https://service.example.invalid/test", label="Mira Day"
            )
            [row] = follow_creators.plan(db)
            self.assertEqual(row.action, "hold")
            self.assertIsNone(row.entity_id)
            for value in ids:
                with self.assertRaises(UserValueError):
                    follow_creators.confirm(db, value, row.key)
            self.assertIsNone(db.execute("SELECT entity_id FROM follow_source WHERE id=?", (source,)).fetchone()[0])
            db.execute("DELETE FROM entity_alias WHERE entity_id=?", (ids[0],))
            bound = follow_creators.confirm(db, ids[1], row.key)
            self.assertEqual(bound["bound"], 1)
            with self.assertRaises(UserValueError):
                follow_creators.confirm(db, ids[1], row.key)
            assigned = db.execute("SELECT entity_id FROM follow_source WHERE id=?", (source,)).fetchone()[0]
            self.assertEqual(assigned, ids[1])
            return bound, assigned

        self.compare(scenario)
        self.assertTrue(self.spy.creator_decision.called)
        self.assertTrue(self.spy.creator_bind.called)

    def test_adding_by_an_existing_alias_never_renames_the_group(self):
        def scenario(db, store):
            original = store.upsert_author_alias("Lunar Studio", "BlueLake", source="manual")
            self.assertTrue(original)
            record = store.upsert_author_alias("BlueLake", "NorthLake", source="manual")
            self.assertEqual(record["canonical"], "Lunar Studio")
            self.assertIsNone(store.upsert_author_alias("Unrelated", "BlueLake", source="official:fanbox"))
            self.assertEqual(
                db.execute("SELECT COUNT(DISTINCT canonical_name) FROM follow_author_alias").fetchone()[0], 1
            )
            mapping, [group] = store.author_aliases()
            self.assertEqual(group["canonical_name"], "Lunar Studio")
            self.assertEqual([row["name"] for row in group["aliases"]], ["BlueLake", "NorthLake"])
            store.rename_author_group(group["canonical_key"], "Dawn Studio")
            _, [renamed] = store.author_aliases()
            self.assertEqual(renamed["canonical_name"], "Dawn Studio")
            self.assertIn("Lunar Studio", [row["name"] for row in renamed["aliases"]])
            return mapping, group, renamed

        self.compare(scenario)
        self.assertTrue(self.spy.creator_alias.called)

    def test_batched_owner_read_preserves_each_creation_and_hold(self):
        def scenario(db, store):
            for i in range(512):
                label = f"LunarArtist{i:04}"
                store.register(provider="iwara", ref=f"lake{i:04}", url="https://example.invalid/test", label=label)
                if i % 2 == 0:
                    db.execute(
                        "INSERT INTO entity(kind,canonical_name,normalized_name,created_at,updated_at)"
                        " VALUES('creator',?,?,'x','x')",
                        (label, normalize_entity_name(label)),
                    )
            statements = []
            db.set_trace_callback(
                lambda query: statements.append(1) if "FROM entity " in query and "normalized_name" in query else None
            )
            try:
                plan = follow_creators.plan(db)
            finally:
                db.set_trace_callback(None)
            self.assertEqual(sum(statements), 1)
            matches = [(entry.name, entry.action) for entry in plan]
            self.assertEqual(
                sorted(matches), [(f"LunarArtist{i:04}", "hold" if i % 2 == 0 else "create") for i in range(512)]
            )
            return matches

        self.compare(scenario)
        self.assertTrue(self.spy.creator_owners.called)


class OriginalBinding(unittest.TestCase):
    @desktop_playback
    def test_add_alias_by_another_alias_then_confirm_the_matching_creator(self):
        from tests.test_web_e2e import offline_attempts

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            owner = seed_owner(db)
            self.assertEqual(db.execute("SELECT COUNT(entity_id) FROM follow_source").fetchone()[0], 0)
        local_profile_images(server.data)
        with catalog_server({}, installer=install_authors) as paths:
            server.visit("follow-binding")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(
                db.execute("SELECT entity_id FROM follow_source ORDER BY id").fetchall(), [(owner,), (owner,)]
            )
            self.assertEqual(
                db.execute("SELECT distinct canonical_name FROM follow_author_alias").fetchall(), [("Lunar Studio",)]
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
