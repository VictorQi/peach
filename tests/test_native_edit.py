"""手工改动、重新采集和提交冲突始终使用临时原版账本。"""
from contextlib import closing
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import field_owners as owners, item_edit, native_stream
from peach.metadata_auto_apply import _apply_performer_candidate
from peach.user_messages import UserValueError
from peach.web_catalog import write_item_tag
from support.conditions import windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import playback_module

STAMP = "2026-11-15T00:00:00+00:00"


def seed(root):
    root.mkdir()
    db = sqlite3.connect(fresh_ledger(root))
    db.row_factory = sqlite3.Row
    db.executemany("INSERT INTO asset(id,location,path,name,medium) VALUES(?,'local',?,?,'video')",
                   [(i, f"R:\\M\\{i}.mp4", f"{i}.mp4") for i in (1, 2, 3)])
    db.commit()
    return db


def edit(db, body):
    with db:
        return item_edit.apply_item_edit(db, 1, body, write_tag=write_item_tag)


def state(db):
    return [[tuple(row) for row in db.execute(sql)] for sql in (
        "SELECT id,catalog_title,original_title,code,release_date,region,studio,series,creator,field_owners,"
        "mutation_revision FROM asset ORDER BY id",
        "SELECT id,kind,canonical_name FROM entity ORDER BY id",
        "SELECT asset_id,entity_id,role,source FROM asset_entity ORDER BY 1,2,3,4",
        "SELECT asset_id,tag,source FROM asset_tag ORDER BY 1,2,3",
        "SELECT category,item_key,status,note FROM review_decision ORDER BY 1,2",
        "SELECT profile_id,asset_id,normalized_tag,hidden FROM asset_tag_preference ORDER BY 1,2,3",
        "PRAGMA foreign_key_check",
    )]


class EditContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.before = self.enterContext(closing(seed(root / "old")))
        self.after = self.enterContext(closing(seed(root / "new")))

    def compare(self, run):
        with patch.object(native_stream, "extension", return_value=None):
            expected = run(self.before)
        module = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(run(self.after), expected)
        return expected, module

    def test_personal_fields_and_actor_removal_survive_follow_up_collection_until_explicit_restore(self):
        def apply(db):
            initial = edit(db, {"expected_revision": 0,
                                "fields": {"title": "  手工   标题  ", "code": "abc 123", "region": "jp",
                                           "release_date": "2024-02-29", "studio": {"name": "Demo Studio"},
                                           "series": {"name": "Demo Series"}},
                                "performers": {"add": [{"name": "Erin"}, {"name": "Mira"}]},
                                "tags": {"add": ["剧情", "自定义标签"]}})
            chosen = initial["performers_added"][0]
            before = state(db)
            with self.assertRaises(owners.RevisionConflict):
                edit(db, {"expected_revision": 0, "fields": {"title": "obsolete"}, "tags": {"remove": ["剧情"]}})
            self.assertEqual(before, state(db))
            edited = edit(db, {"expected_revision": before[0][0][-1], "performers": {"remove": [chosen]},
                               "tags": {"remove": ["剧情"]}})
            with db:
                blocked = owners.write_owned_fields(db, [1], {"catalog_title": "Collected", "creator": "自动资料",
                                                             "studio": "Source"}, "auto:sample")
                _apply_performer_candidate(db, [1], {"value": [{"name": "Erin"}, {"name": "Demo"}]},
                                           source="r18dev", confidence=.9, metadata={}, now=STAMP)
            protected = state(db)
            edit(db, {"restore": ["title", "studio"], "performers": {"add": [chosen]}})
            with db:
                allowed = owners.write_owned_fields(db, [1], {"catalog_title": "Collected"}, "auto:sample")
            return initial, edited, blocked, allowed, protected, state(db)

        (initial, removed, blocked, allowed, protected, final), module = self.compare(apply)
        self.assertEqual(removed["performers_removed"][0]["name"], "Erin")
        self.assertEqual(blocked.refused, ("catalog_title", "studio"))
        self.assertEqual(blocked.written, ("creator",))
        self.assertEqual(protected[0][0][1:9], ("手工 标题", None, "ABC-123", "2024-02-29", "jp",
                                               "Demo Studio", "Demo Series", "自动资料"))
        missing = initial["performers_added"][0]["id"]
        other = initial["performers_added"][1]["id"]
        self.assertFalse(any(row[1] == missing for row in protected[2]))
        self.assertIn((1, other, "performer", "user:manual"), protected[2])
        self.assertIn(("local-default", 1, "剧情", 1), protected[5])
        self.assertEqual(allowed.written, ("catalog_title",))
        self.assertEqual(final[0][0][1], "Collected")
        self.assertIn((1, missing, "performer", "user:manual"), final[2])
        self.assertFalse(final[-1])
        for name in ("edit_fields", "edit_revision", "edit_command", "edit_tag", "edit_performer", "edit_restore"):
            self.assertTrue(getattr(module, name).called, name)

    def test_generated_ownership_writes_match_receipts_revisions_and_the_stored_rows(self):
        rng = random.Random(762101)
        writers = ("user:manual", "auto:local_nfo", "script:sync", "scan:filename", "review:manual")
        commands = [(rng.sample([1, 2, 3], rng.randint(1, 3)),
                     {field: rng.choice([None, "", "A", "B", "合集", "2007-10-01"])
                      for field in rng.sample(owners.OWNED_FIELDS, rng.randint(1, 5))},
                     rng.choice(writers), rng.randrange(3) == 1) for _ in range(288)]

        def sequence(db):
            results = []
            with db:
                for ids, changes, owner, empty in commands:
                    results.append(owners.write_owned_fields(db, ids, changes, owner, require_empty=empty))
            return results, state(db)
        (_, result), module = self.compare(sequence)
        self.assertEqual(module.edit_fields.call_count, len(commands))
        self.assertFalse(result[-1])

    def test_invalid_lists_and_wrong_entity_kind_never_publish_earlier_fields(self):
        db = self.after
        edit(db, {"fields": {"studio": {"name": "One"}}})
        key = db.execute("SELECT id FROM entity WHERE kind='studio'").fetchone()[0]
        before = state(db)
        for payload in ({"performers": {"remove": [{"id": key}]}}, {"performers": {"remove": [{"id": 999}]}},
                        {"tags": {"add": "剧情"}}, {"tags": {"remove": ["剧情", 1]}},
                        {"performers": ["Name"]}, {"performers": {"add": [{"id": True}]}},
                        {"restore": [[]]}, {"fields": {"title": {"value": "bad"}}},
                        {"expected_revision": False}, {"fields": {"region": "not-a-region"}}):
            with self.subTest(payload=payload), self.assertRaises((ValueError, UserValueError)):
                edit(db, {"fields": {"title": "partial"}, **payload})
            self.assertEqual(before, state(db))

    def test_auto_update_read_and_revision_write_are_inside_one_transaction(self):
        db = self.after
        observed = []

        def seen(sql):
            if sql.lstrip().upper().startswith("SELECT") and " FROM ASSET " in sql.upper():
                observed.append(db.in_transaction)
        db.set_trace_callback(seen)
        with db:
            owners.write_owned_fields(db, [1, 2], {"catalog_title": "Review"}, "review:site", expected_revision=0)
        edit(db, {"expected_revision": 1, "tags": {"add": ["剧情"]}})
        self.assertTrue(observed)
        self.assertTrue(all(observed), observed)
        before = state(db)
        with self.assertRaises(owners.RevisionConflict) as error:
            with db:
                owners.write_owned_fields(db, [1, 2], {"catalog_title": "Wrong"}, "user:manual", expected_revision=1)
        self.assertEqual(error.exception.revisions, {1: 2})
        self.assertEqual(before, state(db))


class EditPage(unittest.TestCase):
    @windows_ledger_roots
    def test_original_page_saves_actor_tag_and_frame_then_hands_only_the_title_back_to_collection(self):
        from support.native_stream import playback_sample
        server, movie = playback_sample(self)
        with closing(sqlite3.connect(server.db)) as db, db:
            owners.write_owned_fields(db, [1], {"code": "SYN-281"}, "user:manual")
        server.visit("edit-film", released=movie)

        def collect():
            with closing(sqlite3.connect(server.db)) as db, db:
                db.row_factory = sqlite3.Row
                return owners.write_owned_fields(db, [1], {
                    "catalog_title": "自动标题", "studio": "Auto Studio", "series": "Auto Series",
                }, "auto:local_nfo")

        self.assertEqual(collect().refused, ("catalog_title", "studio", "series"))
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            _apply_performer_candidate(db, [1], {"value": [{"name": "Another Demo"}]},
                                       source="r18dev", confidence=.9, metadata={}, now=STAMP)
            self.assertIn((1, "合成场景", "web-user"), state(db)[3])
        server.visit("edit-restore", released=movie)
        self.assertEqual(collect().written, ("catalog_title",))
        with closing(sqlite3.connect(server.db)) as db:
            row = db.execute("SELECT catalog_title,studio,series,field_owners FROM asset WHERE id=1").fetchone()
            self.assertEqual(row[:3], ("自动标题", "Peach Studio", "Demo Set"))
            self.assertEqual(owners.owner_of(row[3], "catalog_title"), "auto:local_nfo")
            self.assertEqual(owners.owner_of(row[3], "series"), "user:manual")
            self.assertEqual({row[0] for row in db.execute(
                "SELECT e.canonical_name FROM entity e JOIN asset_entity ae ON e.id=ae.entity_id "
                "WHERE ae.asset_id=1 AND ae.role='performer'")}, {"Mira Example", "Another Demo"})
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        server.visit("edit-check", released=movie)
