"""临时馆藏清理，任何未复核的换片、迟到的撤销都不能删错内容。"""
import hashlib
import json
import sys
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, personal_records, web_batch as batch
from peach.file_identity import FileIdentityIndex
from peach.user_messages import UserValueError
from peach.web_orphan_records import q_orphan_records, w_orphan_attach
from support.conditions import desktop_playback
from support.native_stream import playback_module
import test_ad_judgement as junk
import test_performer_delete as performer
import test_web_orphan_records as orphans


class Cleanup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)
        self.enterContext(patch.object(native_stream, "extension", return_value=self.spy))

    def fixture(self, kind=performer.PerformerDeleteTests):
        case = kind()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_a_new_same_size_file_at_the_scanned_path_is_not_the_one_approved_for_purge(self):
        case = self.fixture()
        path = case.add(1, disposal="trash")
        identity = FileIdentityIndex(case.contract.db_path)
        with case.contract.read_connection() as db:
            identity.observe(db, "local", str(path), path, path.stat())
        identity.save()
        plan = case.plan()
        other = path.with_name("replacement.mp4")
        other.write_bytes(b"X" * path.stat().st_size)
        other.replace(path)
        result = case.delete(plan)
        self.assertEqual(result["purged"], 0)
        self.assertEqual([r["id"] for r in result["blocked"]], [1])
        self.assertEqual(path.read_bytes(), b"X" * len(b"temporary media"))
        self.assertEqual(case.plan()["total"], 1)

    def test_a_changed_file_between_inspection_and_rename_returns_to_its_original_path(self):
        case = self.fixture()
        path = case.add(1, disposal="trash")
        original = batch._quarantine_media

        def swap(*args, **kwargs):
            other = path.with_name("new.mp4")
            other.write_bytes(b"another recording")
            other.replace(path)
            return original(*args, **kwargs)

        with patch.object(batch, "_quarantine_media", side_effect=swap):
            result = batch.w_empty_trash(case.contract)
        self.assertEqual(result["purged"], 0)
        self.assertEqual(path.read_bytes(), b"another recording")
        self.assertEqual([r["id"] for r in result["blocked"]], [1])
        self.assertEqual(case.plan()["total"], 1)

    def test_failed_restore_never_publishes_corrupt_content_or_stops_other_rollbacks(self):
        case = self.fixture()
        original, second = case.root / "original", case.root / "second"
        staged = case.root / "backup"
        staged.write_bytes(b"second")
        folder = case.root / "local-staging"
        folder.mkdir()
        data = folder / "content"
        data.write_bytes(b"changed")
        record = {"original": str(original), "size": 7, "sha256": hashlib.sha256(b"correct").hexdigest()}
        (folder / "restore.json").write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(UserValueError):
            batch._restore_staged_media([(second, staged), (original, data)])
        self.assertFalse(original.exists())
        self.assertEqual(second.read_bytes(), b"second")
        self.assertEqual(data.read_bytes(), b"changed")

    def test_ledger_recheck_reserves_the_writer_before_deciding_which_records_to_remove(self):
        case = self.fixture()
        path = case.add(1, disposal="trash")
        statements = []
        with case.contract.write_transaction() as db:
            db.set_trace_callback(statements.append)
            outcome = batch._staged_outcome([dict(id=1, path=str(path), staged=None, snapshot=None, parent=None)], [])
            batch.commit_purge(db, outcome, eligible=lambda row: row["disposal"] == "trash")
        self.assertTrue(statements[0].upper().startswith("BEGIN IMMEDIATE"), statements[:1])
        self.assertEqual(outcome["_ids"], [1])

    def test_orphan_reattachment_rechecks_both_ends_and_preserves_the_original_on_conflict(self):
        case = self.fixture(orphans.OrphanRecordsTests)
        listed = q_orphan_records(case.contract)
        self.assertEqual([r["id"] for r in listed["items"][0]["candidates"]], [9, 10])
        with case.contract.write_transaction() as db:
            db.execute("UPDATE asset SET code='ABC-990' WHERE id=9")
        for target in (9, 10.4, True, 2**63):
            with self.subTest(target=target), self.assertRaises(ValueError):
                w_orphan_attach(case.contract, {"id": 7, "target": target})
        with personal_records.purging([7]), self.assertRaises(ValueError):
            w_orphan_attach(case.contract, {"id": 7, "target": 10})
        self.assertEqual(case.owners("activity_event"), [7])
        w_orphan_attach(case.contract, {"id": 7, "target": 10})
        self.assertEqual(case.owners("activity_event"), [10])
        self.assertTrue(self.spy.cleanup_candidates.called)

    def test_one_unexpected_failure_rolls_back_the_preceding_files_before_exiting(self):
        case = self.fixture()
        paths = [case.add(i) for i in (1, 2)]
        original = batch._quarantine_media
        def fail_second(path, **kwargs):
            if path == paths[1]:
                raise RuntimeError("stop this batch")
            return original(path, **kwargs)
        with patch.object(batch, "_quarantine_media", side_effect=fail_second), self.assertRaisesRegex(RuntimeError, "stop this batch"):
            case.delete(case.plan())
        self.assertTrue(all(path.is_file() for path in paths))
        self.assertEqual(case.plan()["total"], 2)
        self.assertEqual(case.contract.task_runs.query(limit=1)[0].status, "failed")

    def test_same_count_junk_substitution_is_rejected_and_a_fresh_confirmation_can_be_undone(self):
        case = self.fixture(junk.ResourceJunkQueueTests)
        for idx in (781, 782):
            case.add(idx, "local", rf"R:\demo\入口{idx}.url", "other", 128)
        old = batch.q_ads(case.contract, kind="url", limit=1)
        self.assertEqual(old["total"], 2)
        batch.w_batch(case.contract, {"operation": "dismiss-junk", "ids": [781]})
        case.add(783, "local", r"R:\demo\入口783.url", "other", 128)
        fresh = batch.q_ads(case.contract, kind="url", limit=1)
        self.assertEqual(fresh["total"], 2)
        def apply(plan):
            return batch.w_ads_dispose_all(case.contract, {"kind": "url", "expected": 2, "token": plan.get("token")})
        with self.assertRaisesRegex(ValueError, "queue changed"):
            apply(old)
        self.assertEqual(case.disposals(), {})
        self.assertNotEqual(old["token"], fresh["token"])
        receipt = apply(fresh)
        self.assertEqual(sorted(receipt["ids"]), [782, 783])
        self.assertEqual(case.disposals(), {782: "junk", 783: "junk"})
        batch.w_ads_restore_all(case.contract, {"ids": receipt["ids"]})
        self.assertEqual(case.disposals(), {})

    def test_dismissal_before_the_writer_takes_the_lock_cancels_the_whole_confirmation(self):
        case = self.fixture(junk.ResourceJunkQueueTests)
        for idx in (781, 782):
            case.add(idx, "local", rf"R:\demo\入口{idx}.url", "other", 128)
        old = batch.q_ads(case.contract, kind="url")
        apply = batch.w_batch

        def dismiss_first(contract, *args, **kwargs):
            apply(contract, {"operation": "dismiss-junk", "ids": [781]})
            return apply(contract, *args, **kwargs)

        with patch.object(batch, "w_batch", side_effect=dismiss_first), self.assertRaisesRegex(ValueError, "queue changed"):
            batch.w_ads_dispose_all(case.contract, {"kind": "url", "expected": 2, "token": old["token"]})
        self.assertEqual(case.disposals(), {})

    def test_late_undo_of_junk_cannot_restore_a_newer_manual_disposal(self):
        case = self.fixture(junk.ResourceJunkQueueTests)
        for idx in (781, 782):
            case.add(idx, "local", rf"R:\demo\入口{idx}.url", "other", 128)
        receipt = batch.w_ads_dispose_all(case.contract, {"kind": "url", "expected": 2})
        batch.w_batch(case.contract, {"operation": "restore", "ids": [781]})
        batch.w_batch(case.contract, {"operation": "dispose", "ids": [781]})
        with self.assertRaisesRegex(ValueError, "queue changed"):
            batch.w_ads_restore_all(case.contract, {"ids": receipt["ids"]})
        self.assertEqual(case.disposals(), {781: "manual", 782: "junk"})

    def test_duplicate_evidence_matches_the_old_page_across_part_names_and_partial_checksums(self):
        from copy import deepcopy
        import random
        rng = random.Random(148101)
        for _ in range(192):
            rows = [{"id": i, "name": rng.choice(["abc.mp4", "abc CD1.mp4", "abc CD2.mp4", "movie.mkv", "full.mp4"]),
                     "duration": rng.choice([None, 0, 3.0, 77.0, 78.0, 95.0, 3600.0, 3601.0]),
                     "hash": rng.choice(["a", "a", None, "b"]), "drive": rng.choice(["C:", "F:"]),
                     "disposal": None, "size": rng.choice([None, 55, 4096, 2**32])}
                    for i in range(rng.randrange(2, 14))]
            with patch.object(native_stream, "extension", return_value=None):
                expected = batch._duplicate_groups({"ABC-123": deepcopy(rows)})
            actual = batch._duplicate_groups({"ABC-123": deepcopy(rows)})
            self.assertEqual(actual, expected)
        self.assertEqual(self.spy.cleanup_duplicates.call_count, 192)


class CleanupPage(unittest.TestCase):
    @desktop_playback
    def test_the_original_cleanup_page_moves_personal_records_to_the_selected_movie_once(self):
        from contextlib import closing
        import sqlite3
        from peach.field_owners import write_owned_fields
        from support.native_stream import playback_sample
        server, movie = playback_sample(self, orphan=sys.platform == 'darwin')
        with closing(sqlite3.connect(server.db)) as db, db:
            write_owned_fields(db, [1], {"code": "SYN-702"}, "user:manual")
            if sys.platform == 'win32':
                db.execute("INSERT INTO asset(id,location,path,name,medium,duration,code,disposal,rating,play_count) "
                           "VALUES(2,'local',?,'SYN-702.mkv','video',12,'SYN-702','vanished',4,3)",
                           (str(movie.with_name("SYN-702.mkv")),))
            write_owned_fields(db, [2], {"code": "SYN-702"}, "user:manual")
            db.execute("INSERT INTO asset_preference(profile_id,asset_id,liked,reason,updated_at) "
                       "VALUES('local-default',2,1,'demo','2026-01-01')")
        server.visit("orphan-move", released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT id,rating,play_count FROM asset").fetchall(), [(1, 4, 3)])
            self.assertEqual(db.execute("SELECT asset_id,liked,reason FROM asset_preference").fetchall(), [(1, 1, "demo")])
        server.visit("orphan-reopen", released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT old_asset_id,new_asset_id,source FROM record_rehome").fetchall(),
                             [(2, 1, "user:reattach")])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertTrue(movie.is_file())
