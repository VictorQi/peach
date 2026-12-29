"""同名档案合并和名册移除只提交弹窗里那一批，临时账本同时对照两条执行路径。"""
import random
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, personal_records, web_catalog_membership as membership
from peach.user_messages import UserValueError
from peach.web_activity import w_quality_goal
from peach.web_batch import w_batch
from peach.web_entity import q_entity_merge, w_entity_alias, w_entity_merge
from peach.web_entity_batch import q_entity_batch_plan, w_entity_batch
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module
import test_entity_batch as original


class Relations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def fixture(self):
        case = original.EntityBatchTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def setUp(self):
        self.case = self.fixture()
        self.contract = self.case.contract
        self.module_spy = Mock(wraps=self.module)
        extension = patch.object(native_stream, "extension", return_value=self.module_spy)
        extension.start()
        self.addCleanup(extension.stop)

    def test_replacing_one_work_with_another_cannot_trash_the_replacement(self):
        plan = q_entity_batch_plan(self.contract, {"ids": "1"})
        with self.contract.write_transaction() as db:
            db.execute("UPDATE asset_entity SET entity_id=3-entity_id WHERE asset_id IN (1,3)")
        fresh = q_entity_batch_plan(self.contract, {"ids": "1"})
        self.assertEqual(plan["assets"], fresh["assets"])
        with self.assertRaises(UserValueError) as error:
            self.case.run_batch("trash", entity_ids=[1], token=plan.get("token"))
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNone(self.case.disposal()[3])
        self.assertNotEqual(plan["token"], fresh["token"])
        saved = self.case.run_batch("trash", entity_ids=[1], token=fresh["token"])
        self.assertEqual(saved["asset_ids"], [3])
        self.assertEqual(self.case.run_batch("restore", asset_ids=[3])["asset_ids"], [3])
        self.assertEqual(self.case.run_batch("restore", asset_ids=[3])["asset_ids"], [])
        self.assertEqual(self.case.disposal()[2], "trash")

    def test_undo_cannot_resurrect_a_work_being_permanently_deleted(self):
        with personal_records.purging([2]), self.assertRaises(UserValueError):
            self.case.run_batch("restore", asset_ids=[2])
        self.assertEqual(self.case.disposal()[2], "trash")

    def test_alias_conflict_and_direct_merge_bind_the_same_pair_and_snapshot(self):
        args = {"kind": "performer", "id": 1, "other": 2}
        plan = q_entity_merge(self.contract, args)
        conflict = w_entity_alias(self.contract, {"kind": "performer", "name": "名字1", "alias": "名字2"})
        self.assertEqual(conflict["conflict"].get("token"), plan.get("token"))
        with self.contract.write_transaction() as db:
            db.execute("UPDATE asset_entity SET entity_id=3-entity_id WHERE asset_id IN (1,3)")
        request = {"kind": "performer", "target_id": 2, "source_id": 1}
        with self.assertRaises(UserValueError) as error:
            w_entity_merge(self.contract, {**request, "token": plan.get("token")})
        self.assertEqual(error.exception.status_code, 409)
        self.assertFalse(list(self.case.root.glob("ledger.pre-entity-merge-*")))
        fresh = q_entity_merge(self.contract, args)
        self.assertEqual(fresh["current"]["works"], plan["current"]["works"])
        self.assertNotEqual(fresh["token"], plan["token"])
        result = w_entity_merge(self.contract, {**request, "token": fresh["token"]})
        self.assertEqual(result["target"]["id"], 2)
        with self.contract.read_connection() as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_non_integral_ids_cannot_target_some_other_row(self):
        for invalid in (True, 1.9, 2**63):
            with self.subTest(invalid=invalid, command="goal"), self.assertRaises(ValueError):
                w_quality_goal(self.contract, {"id": invalid, "wanted": True})
            with self.subTest(invalid=invalid, command="batch"), self.assertRaises(ValueError):
                w_batch(self.contract, {"ids": [invalid], "operation": "seen"})
            with self.subTest(invalid=invalid, command="merge"), self.assertRaises(ValueError):
                q_entity_merge(self.contract, {"kind": "performer", "id": invalid, "other": 2})
            with self.subTest(invalid=invalid, command="selection"), self.assertRaises(UserValueError):
                membership.w_catalog_membership_preview(self.contract, {
                    "kind": "performer", "asset_ids": [invalid], "entity_ids": [1]})

    def test_malformed_undo_receipt_cannot_clear_a_later_addition(self):
        w_batch(self.contract, {"ids": [1], "operation": "later"})
        for previous in ({"1": None}, {"1": []}, {"1": False, "01": False}):
            with self.subTest(previous=previous), self.assertRaises(ValueError):
                w_batch(self.contract, {"ids": [1], "operation": "revert-later", "previous": previous})
        with self.contract.read_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM watch_queue").fetchone()[0], 1)

    def test_membership_uses_the_same_alias_conflicts_and_missing_links_for_both_implementations(self):
        rng = random.Random(4481)
        reference = self.fixture()
        for case in (reference, self.case):
            with case.contract.write_transaction() as db:
                db.execute("INSERT INTO entity_alias VALUES(3,'旧名称','旧名称','user:alias',1)")
                db.execute("UPDATE asset SET studio=CASE id WHEN 1 THEN '旧名称' WHEN 3 THEN '其他' END")
        for _ in range(96):
            kind, choices = rng.choice([("performer", [1, 2]), ("studio", [3]), ("tag", [4])])
            request = {"kind": kind, "asset_ids": rng.choices([1, 3, 4, 5], k=rng.randrange(1, 8)),
                       "entity_ids": rng.choices(choices, k=rng.randrange(1, 4))}
            with patch.object(native_stream, "extension", return_value=None):
                expected = membership.w_catalog_membership_preview(reference.contract, request)
            self.assertEqual(membership.w_catalog_membership_preview(self.contract, request), expected)
        self.assertEqual(self.module_spy.edit_membership.call_count, 96)

    def test_receipts_round_trip_without_clobbering_previous_marks(self):
        def scenario(case):
            data = []
            for mark in ("like", "later", "seen"):
                w_batch(case.contract, {"ids": [1], "operation": mark})
                result = w_batch(case.contract, {"ids": [1, 3, 3], "operation": mark})
                data.append(result)
                data.append(w_batch(case.contract, {"ids": [1, 3], "operation": "revert-" + mark,
                                                    "previous": result["previous"]}))
            for wanted in (True, False, True):
                data.append(w_quality_goal(case.contract, {"id": "1", "wanted": wanted, "reason": "更清晰"}))
            for action in ("hide", "hide", "unhide", "trash"):
                data.append(case.run_batch(action, entity_ids=[1, 2]))
            data.append(case.run_batch("restore", asset_ids=data[-1]["asset_ids"]))
            data.append(case.disposal())
            with case.contract.read_connection() as db:
                for sql in ("SELECT asset_id,liked FROM asset_preference", "SELECT asset_id FROM watch_queue",
                            "SELECT id,feedback FROM asset ORDER BY id", "SELECT asset_id,reason FROM asset_quality_goal"):
                    data.append([tuple(row) for row in db.execute(sql)])
            return data

        with patch.object(native_stream, "extension", return_value=None):
            expected = scenario(self.fixture())
        actual = scenario(self.case)
        self.assertEqual(actual, expected)
        self.assertEqual(actual[-4:], [[(1, 1)], [(1,)], [(1, "seen"), (2, None), (3, None), (4, None), (5, None)],
                                       [(1, "更清晰")]])
        for method in ("edit_disposal", "edit_roster", "edit_quality", "edit_mark", "edit_revert"):
            self.assertTrue(getattr(self.module_spy, method).called, method)

    def test_late_constraint_failure_rolls_back_this_merge_and_preserves_outer_changes(self):
        import sqlite3
        from peach.entities import merge_entity

        with self.contract.write_transaction() as db:
            db.execute("UPDATE asset SET feedback='seen' WHERE id=3")
            db.execute("CREATE TEMP TRIGGER refuse_merge BEFORE DELETE ON entity WHEN OLD.id=2 "
                       "BEGIN SELECT RAISE(ABORT,'late failure'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "late failure"):
                merge_entity(db, target_id=1, source_id=2, source_name="名字2", alias_source="user:merge")
            self.assertEqual(tuple(db.execute(
                "SELECT e.entity_id,a.feedback FROM asset_entity e JOIN asset a ON a.id=e.asset_id "
                "WHERE a.id=3").fetchone()), (2, "seen"))
            self.assertFalse(db.execute("SELECT 1 FROM entity_redirect WHERE old_id=2").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM entity_alias WHERE entity_id=1").fetchone())

    def test_deep_studio_chain_cannot_form_a_loop_when_its_top_becomes_an_alias(self):
        from peach.entities import merge_entity
        with self.contract.write_transaction() as db:
            db.executemany("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                           "VALUES(?,'studio',?,?,'now','now')",
                           ((i, f"Label {i}", f"label{i}") for i in range(10, 80)))
            db.executemany("INSERT INTO label_maker(label_id,maker_id,source,checked_at) VALUES(?,?,'test','now')",
                           ((i, i+1) for i in range(10, 79)))
            moved = merge_entity(db, target_id=10, source_id=79, source_name="Label 79", alias_source="user:merge")
            self.assertEqual(moved["labels"], 1)
            self.assertFalse(db.execute("SELECT maker_id FROM label_maker WHERE label_id=10").fetchone())
            self.assertEqual(db.execute("SELECT maker_id FROM label_maker WHERE label_id=78").fetchone()[0], 10)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertTrue(self.module_spy.edit_merge_relations.called)

    def test_both_engines_transfer_members_assets_and_redirects_with_the_same_receipt(self):
        from peach.entities import merge_entity
        def apply(case):
            with case.contract.write_transaction() as db:
                db.execute("INSERT INTO entity_membership(member_id,agency_id,source,checked_at) VALUES(2,5,'user','now')")
                db.execute("INSERT INTO entity_alias VALUES(2,'旧名','旧名','user:manual',1)")
                db.execute("INSERT INTO entity_external_ref(entity_id,provider,external_kind,external_id) "
                           "VALUES(2,'example','performer','example-9')")
                out = merge_entity(db, target_id=1, source_id=2, source_name="名字2", alias_source="user:merge", now="fixed")
                return out, [[tuple(row) for row in db.execute(sql)] for sql in (
                    "SELECT asset_id,entity_id,role,source FROM asset_entity ORDER BY asset_id",
                    "SELECT member_id,agency_id,source FROM entity_membership",
                    "SELECT entity_id,alias FROM entity_alias ORDER BY alias",
                    "SELECT entity_id,external_id FROM entity_external_ref", "SELECT * FROM entity_redirect",
                    "PRAGMA foreign_key_check")]
        with patch.object(native_stream, "extension", return_value=None):
            expected = apply(self.fixture())
        result = apply(self.case)
        self.assertEqual(result, expected)
        self.assertEqual([result[0][name] for name in ("memberships", "assets", "aliases", "refs")], [1]*4)
        self.assertEqual(result[1][-1], [])
        self.assertTrue(self.module_spy.edit_redirect.called)


class MergePage(unittest.TestCase):
    @windows_ledger_roots
    def test_original_merge_dialog_confirms_the_exact_pair_and_keeps_one_recoverable_backup(self):
        from contextlib import closing
        import shutil
        import sqlite3
        from peach.entities import resolve_entity_id, upsert_asset_entity
        from support.native_stream import playback_sample

        server, movie = playback_sample(self)
        other = movie.with_name("secondmovie.mp4")
        shutil.copyfile(movie, other)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("INSERT INTO asset(id,location,path,name,medium,duration,width,height,has_audio,size) "
                       "VALUES(2,'local',?,?,'video',12,768,576,1,?)", (str(other), other.name, other.stat().st_size))
            ids = [upsert_asset_entity(db, kind="performer", asset_id=i, name=name, role="performer", source="user:manual")
                   for i, name in enumerate(("Mira Example", "Mira Other"), 1)]
        server.visit("merge-profiles", released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            db.row_factory = sqlite3.Row
            self.assertEqual(resolve_entity_id(db, ids[1]), ids[0])
            self.assertEqual([r[0] for r in db.execute(
                "SELECT asset_id FROM asset_entity WHERE role='performer' AND entity_id=? ORDER BY asset_id",
                (ids[0],))], [1, 2])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        backup, = server.db.parent.glob("ledger.pre-entity-merge-*")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM entity WHERE kind='performer' ORDER BY id")], ids)
