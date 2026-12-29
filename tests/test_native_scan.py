"""扫描、增量重扫和外部移动都使用临时挂载与相互隔离的原版账本。"""
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, scan
from peach.field_owners import write_owned_fields
from support.conditions import windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import playback_module

LEDGER_ROOT = "R:\\Media"


class Shelf:
    def __init__(self, root):
        root.mkdir()
        self.db = fresh_ledger(root)
        self.media = root / "library"
        self.media.mkdir()
        self.folder = self.media / "Episode"
        self.folder.mkdir()
        self.movie = self.folder / "Sample Film.mp4"
        self.movie.write_bytes(b"video-contents")
        self.movie.with_suffix(".en.srt").write_text("hello", encoding="utf-8")
        self.movie.with_suffix(".nfo").write_text("<movie/>", encoding="utf-8")
        (self.folder / "Sample Film-poster.jpg").write_bytes(b"poster")
        (self.folder / "Sample Film-trailer.mp4").write_bytes(b"preview")
        (self.media / "lonely.jpg").write_bytes(b"photo")

    def scan(self, **kwargs):
        return scan.scan_location(self.db, "local", LEDGER_ROOT, declared_roots={"local": (LEDGER_ROOT,)},
                                  mounts={"local": (self.media,)}, windows=False, report=lambda line: None, **kwargs)

    def state(self):
        with closing(sqlite3.connect(self.db)) as db:
            return [db.execute(sql).fetchall() for sql in (
                "SELECT id,path,name,medium,size,catalog_title,rating,play_count,leave_ratio,field_owners,disposal "
                "FROM asset ORDER BY id",
                "SELECT asset_id FROM scan_pending_asset ORDER BY asset_id",
                "PRAGMA foreign_key_check",
            )]


def summary(result):
    return (result.files, result.total_bytes, result.sidecars, result.subtitles, result.orphan_subtitles,
            result.new_ids, result.relocated_ids, result.gone)


class ScanContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.before = Shelf(self.root / "before")
        self.after = Shelf(self.root / "after")

    def compare(self, run):
        with patch.object(native_stream, "extension", return_value=None):
            expected = run(self.before)
        module = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(run(self.after), expected)
        return expected, module

    def test_full_incremental_and_moved_movie_keep_one_personal_record(self):
        def lifecycle(shelf):
            first = shelf.scan()
            with closing(sqlite3.connect(shelf.db)) as db:
                identity, = db.execute("SELECT id FROM asset WHERE medium='video'").fetchone()
                write_owned_fields(db, [identity], {"catalog_title": "Personal"}, "user:manual")
                db.execute("UPDATE asset SET rating=5,play_count=3,leave_ratio=.375 WHERE id=?", (identity,))
                db.execute("DELETE FROM scan_pending_asset")
                db.commit()
            duplicate = shelf.scan(new_only=True)
            (shelf.folder / "Sample Film-poster.jpg").rename(shelf.media / "renamed-poster.jpg")
            shelf.movie.rename(shelf.media / "renamed.mp4")
            moved = shelf.scan(new_only=True)
            again = shelf.scan()
            return [summary(r) for r in (first, duplicate, moved, again)], identity, shelf.state()

        (results, identity, (rows, pending, errors)), module = self.compare(lifecycle)
        self.assertEqual(results[0][2:5], (3, 1, 0))
        self.assertFalse(results[1][5])
        self.assertFalse(results[2][5])
        movies = [row for row in rows if row[3] == "video"]
        self.assertEqual(len(movies), 1)
        self.assertEqual(movies[0][:4], (identity, LEDGER_ROOT + "\\renamed.mp4", "renamed.mp4", "video"))
        self.assertEqual(movies[0][5:9], ("Personal", 5, 3, .375))
        self.assertEqual(json.loads(movies[0][9])["catalog_title"], "user:manual")
        self.assertFalse(pending or errors)
        for name in ("scan_entries", "scan_index", "scan_batch", "scan_relocate"):
            self.assertTrue(getattr(module, name).called, name)

    def test_incremental_return_revives_vanished_but_keeps_manual_trash(self):
        shelf = self.after
        shelf.scan()
        with closing(sqlite3.connect(shelf.db)) as db:
            asset_id = db.execute("SELECT id FROM asset WHERE medium='video'").fetchone()[0]
            db.execute("UPDATE asset SET disposal='vanished',disposal_reason='missing',play_count=4 WHERE id=?", (asset_id,))
            db.execute("UPDATE asset SET disposal='trash',disposal_reason='manual' WHERE medium='image'")
            db.execute("DELETE FROM scan_pending_asset")
            db.commit()
        self.assertEqual(shelf.scan(new_only=True).new_ids, ())
        self.assertEqual(shelf.scan(new_only=True).new_ids, ())
        with closing(sqlite3.connect(shelf.db)) as db:
            self.assertEqual(db.execute("SELECT id,disposal,disposal_reason,play_count FROM asset WHERE medium='video'").fetchall(),
                             [(asset_id, None, None, 4)])
            self.assertEqual(db.execute("SELECT disposal,disposal_reason FROM asset WHERE medium='image'").fetchall(),
                             [("trash", "manual")])
            self.assertEqual(db.execute("SELECT asset_id FROM scan_pending_asset").fetchall(), [])

    def test_checkpoint_may_not_traverse_outside_the_declared_mount(self):
        shelf = self.after
        for directory in (str(shelf.media / ".." / "outside"), str(shelf.media.parent / "other")):
            reader = Mock(return_value=[])
            with self.subTest(directory=Path(directory).name), self.assertRaises(scan.ScanTargetError):
                shelf.scan(resume_state={"mapping": str(shelf.media), "pending": [directory]}, read_directory=reader)
            reader.assert_not_called()
        self.assertEqual(shelf.state(), [[], [], []])

    def test_saved_cursor_reopens_without_adding_an_extra_task_or_losing_subtitles(self):
        def interrupted(shelf):
            state = {}

            def save(payload):
                state.update(json.loads(json.dumps(payload)))
                if payload.get("current_directory") == str(shelf.folder) and payload.get("cursor"):
                    raise InterruptedError("exit")

            with patch.object(scan, "BATCH_SIZE", 1), self.assertRaises(InterruptedError):
                shelf.scan(save_checkpoint=save)
            snapshots = []
            result = shelf.scan(resume_state=state, save_checkpoint=snapshots.append)
            read = Mock(side_effect=AssertionError("completed root should not be listed again"))
            replay = shelf.scan(resume_state=snapshots[-1], read_directory=read, save_checkpoint=snapshots.append)
            self.assertEqual(summary(result), summary(replay))
            return summary(result), shelf.state()

        (result, (rows, pending, errors)), module = self.compare(interrupted)
        self.assertEqual(result[3:5], (1, 0))
        self.assertEqual(len(result[5]), len(rows))
        self.assertEqual(len(pending), 1)
        self.assertFalse(errors)
        self.assertTrue(module.scan_resume.called)

    def test_concurrent_single_file_ingest_does_not_count_existing_ids_as_new(self):
        shelf = self.after
        name = "existing.mp4"
        path = LEDGER_ROOT + "\\" + name
        with closing(sqlite3.connect(shelf.db)) as db:
            db.execute("INSERT INTO asset(location,path,name,medium,play_count) VALUES('local',?,?,'video',3)",
                       (path, name))
            db.commit()
            registered = {}
            row = ("local", path, name, "video", 41, "2026-12-21", "t0", "t1")
            self.assertEqual(scan._upsert_records(db, [row, row], registered, {}), [])
            self.assertEqual(registered[path.casefold()], path)
            self.assertEqual(db.execute("SELECT size,play_count FROM asset").fetchall(), [(41, 3)])

    def test_full_and_single_item_ingest_share_the_same_media_rules(self):
        def ingest(shelf):
            outputs = []
            for name in ("Sample Film.mp4", "Sample Film-poster.jpg", "Sample Film.nfo",
                         "Sample Film-trailer.mp4", "Sample Film.mp4"):
                result = scan.ingest_path(shelf.db, "local", LEDGER_ROOT + "\\Episode\\" + name,
                    declared_roots={"local": (LEDGER_ROOT,)}, mounts={"local": (shelf.media,)}, windows=False)
                outputs.append((result.sidecar, result.new))
            return outputs, shelf.state()

        (outputs, (rows, pending, errors)), module = self.compare(ingest)
        self.assertEqual(outputs, [(False, True), (True, False), (True, False), (True, False), (False, False)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(pending, [(rows[0][0],)])
        self.assertFalse(errors)
        self.assertTrue(module.scan_sidecar.called)
        self.assertTrue(module.scan_batch.called)

    def test_generated_media_suffixes_preserve_stills_and_short_films(self):
        rng = random.Random(41997)
        stems = ["片名", "é", "Demo", "DEMO", "Demo-poster", "fanart", "ABC", "Sample", "keys",
                 "clip1", "cover", "theme", "._hello", "Trailer", "test-thumb", "独立主题"]
        tails = ["", "-scene", "-sample10", "_trailer", ".sample2", "-thumb", ".jpg.thumb", "_3x4_thumbs",
                 ".mp4_thumbs", "-fanart", ".mov_Thumb"]
        extensions = [".jpg", ".PNG", ".MP4", ".webM", ".m4a", ".NFO", ".rar", ".txt", ".srt", ""]
        samples = [(rng.choice(stems) + rng.choice(tails) + rng.choice(extensions),
                    rng.choice(["Extras", "Videos", "theme-music", "Shorts", "Clips", "#snapshot"]),
                    rng.randrange(10) == 0) for _ in range(1024)]
        videos = frozenset(["demo", "片名", "abc", "é"])

        def classify(_):
            return [(scan.medium_of(name), scan.is_sidecar(
                name, videos, artwork_dir=art, path=LEDGER_ROOT + "\\" + directory + "\\" + name,
                library_roots=(LEDGER_ROOT, LEDGER_ROOT + "\\Shorts"))) for name, directory, art in samples]

        _, module = self.compare(classify)
        self.assertTrue(module.scan_sidecar.called)

    def test_candidate_pairing_rejects_tied_durations_and_duplicate_owners(self):
        from peach import record_rehome
        rng = random.Random(987477)
        samples = [({"duration": 90}, [{"id": i, "duration": rng.choice([None, 72, 78, 85, 90, 95, 102])}
                                      for i in range(rng.randrange(8))]) for _ in range(512)]

        def match(shelf):
            with closing(sqlite3.connect(shelf.db)) as db:
                old = [{"id": i, "name": "Episode.mp4", "creator": "Demo", "duration": 90.0} for i in (1, 2)]
                new = [{"id": 3, "name": "episode.mp4", "path": LEDGER_ROOT + "\\Demo\\episode.mp4", "duration": 91.0}]
                ambiguous = record_rehome._pairs(db, old, new)
                assigned = record_rehome._pairs(db, old[:1], new)
                return [record_rehome._closest(row, batch) for row, batch in samples], ambiguous, assigned

        (_, ambiguous, assigned), module = self.compare(match)
        self.assertEqual(ambiguous, [])
        self.assertEqual([(a["id"], b["id"], rule) for a, b, rule in assigned], [(1, 3, "creator-stem-duration")])
        self.assertTrue(module.scan_closest.called)
        self.assertTrue(module.scan_unique.called)

    def test_start_scope_is_validated_before_a_scan_can_be_scheduled(self):
        from peach import web_library_processing as api
        from peach.user_messages import UserValueError
        inputs = [{}, {"incremental": True}, {"incremental": False, "retry": True},
                  {"incremental": True, "retry": False}, {"incremental": 1}, {"incremental": True, "asset_ids": []},
                  {"scope": "new"}, {"scope": "invalid"}, {"scope": "new", "asset_ids": None}, {"scope": "new", "retry": True}]

        def expand(shelf):
            results = []
            with patch("peach.library_new_assets.pending", return_value=[7]) as read:
                for original in inputs:
                    body = dict(original)
                    try:
                        api._expand_new_scope(shelf.db, body)
                    except UserValueError as error:
                        results.append(error.code)
                    else:
                        results.append(body)
            self.assertEqual(read.call_count, 1)
            return results

        results, module = self.compare(expand)
        self.assertEqual(results[6], {"scope": "new", "asset_ids": [7]})
        self.assertEqual(results[3], "api.libraryProcessing.incrementalExclusive")
        self.assertTrue(module.scan_scope.called)

    def test_reassigning_personal_records_preserves_new_preferences_and_has_one_reversible_receipt(self):
        from peach import record_rehome
        from tests.test_record_rehome import RecordRehomeTests

        def transfer(shelf):
            with closing(sqlite3.connect(shelf.db)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("INSERT INTO profile(id,user_id,name,is_default,settings_json,created_at,updated_at) "
                           "VALUES('default','local','Test',0,'{}','2010','2010')")
                db.execute("INSERT INTO playlist(id,profile_id,name,created_at,updated_at) "
                           "VALUES(1,'default','Queue','2010','2010')")
                db.execute("INSERT INTO asset(id,location,path,name,medium,disposal,rating,play_count,o_count,last_played) "
                           "VALUES(7,'local','old.mp4','old.mp4','video','vanished',5,4,1,'2026-12-02T10:34:00Z'),"
                           "(9,'local','new.mp4','new.mp4','video',NULL,2,2,NULL,'1000.0')")
                RecordRehomeTests.add_records(db, 7)
                db.execute("INSERT INTO asset_preference(profile_id,asset_id,liked,updated_at) "
                           "VALUES('default',9,0,'2026-12-03')")
                db.execute("INSERT INTO scan_pending_asset(asset_id) VALUES(7)")
                db.commit()

                def snapshot():
                    return [db.execute("SELECT id,rating,play_count,o_count,last_played FROM asset ORDER BY id").fetchall(),
                            db.execute("SELECT asset_id,liked FROM asset_preference ORDER BY asset_id").fetchall(),
                            db.execute("SELECT asset_id FROM scan_pending_asset").fetchall(),
                            db.execute("SELECT current_asset_id FROM playlist").fetchall(),
                            db.execute("PRAGMA foreign_key_check").fetchall()]

                before = snapshot()
                batch = record_rehome.move(db, 7, 9, source=record_rehome.AUTO_SOURCE, rule="code", now="2026-12-04")
                db.commit()
                after = snapshot()
                receipt = db.execute("SELECT moved_json FROM record_rehome WHERE id=?", (batch,)).fetchone()[0]
                record_rehome.revert_one(db, batch, now="2026-12-05")
                db.commit()
                return before, after, json.loads(receipt), snapshot()

        (before, after, receipt, restored), module = self.compare(transfer)
        self.assertEqual(after, [[(9, 2, 6, 1, '2026-12-02T10:34:00Z')], [(9, 0)], [], [(9,)], []])
        self.assertEqual(receipt["asset_row"]["play_count"], 2)
        self.assertEqual(receipt["activity_event"], [{"id": 1}])
        self.assertEqual(receipt["asset_preference"], [])
        self.assertEqual(before, restored)
        self.assertTrue(module.scan_transfer.called)
        self.assertTrue(module.scan_counts.called)

    def test_failed_receipt_rolls_back_only_the_move_even_when_the_caller_commits(self):
        from peach import record_rehome
        with closing(sqlite3.connect(self.after.db)) as db:
            db.execute("INSERT INTO asset(id,location,path,name,medium,disposal,play_count) "
                       "VALUES(7,'local','old.mp4','old.mp4','video','vanished',4),"
                       "(9,'local','new.mp4','new.mp4','video',NULL,2)")
            db.execute("INSERT INTO watch_queue(profile_id,asset_id,added_at) VALUES('default',7,'2026-12-03')")
            db.execute("CREATE TEMP TRIGGER no_receipt BEFORE INSERT ON record_rehome "
                       "BEGIN SELECT RAISE(ABORT,'cannot save receipt'); END")
            db.commit()
            db.execute("UPDATE asset SET rating=3 WHERE id=9")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'cannot save receipt'):
                record_rehome.move(db, 7, 9, source=record_rehome.AUTO_SOURCE, rule='code')
            db.commit()
            self.assertEqual(db.execute("SELECT id,rating,play_count FROM asset ORDER BY id").fetchall(),
                             [(7, None, 4), (9, 3, 2)])
            self.assertEqual(db.execute("SELECT asset_id FROM watch_queue").fetchall(), [(7,)])
            self.assertFalse(db.execute("SELECT * FROM record_rehome").fetchall())

    def test_failed_undo_cannot_leave_both_movies_or_duplicate_history(self):
        from peach import record_rehome
        with closing(sqlite3.connect(self.after.db)) as db:
            db.execute("INSERT INTO asset(id,location,path,name,medium,disposal,play_count) "
                       "VALUES(7,'local','old.mp4','old.mp4','video','vanished',4),"
                       "(9,'local','new.mp4','new.mp4','video',NULL,2)")
            db.execute("INSERT INTO watch_queue(profile_id,asset_id,added_at) VALUES('local-default',7,'2026-12-03')")
            batch = record_rehome.move(db, 7, 9, source=record_rehome.AUTO_SOURCE, rule='code')
            db.commit()
            db.execute("CREATE TEMP TRIGGER no_undo BEFORE UPDATE ON record_rehome "
                       "BEGIN SELECT RAISE(ABORT,'cannot undo'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'cannot undo'):
                record_rehome.revert_one(db, batch)
            db.commit()
            self.assertEqual(db.execute("SELECT id,play_count FROM asset ORDER BY id").fetchall(), [(9, 6)])
            self.assertEqual(db.execute("SELECT asset_id FROM watch_queue").fetchall(), [(9,)])
            self.assertEqual(db.execute("SELECT reverted_at FROM record_rehome").fetchall(), [(None,)])


class ScanPage(unittest.TestCase):
    @windows_ledger_roots
    def test_original_page_follows_a_moved_movie_and_revives_a_missing_one(self):
        from support.native_stream import playback_sample
        server, movie = playback_sample(self)

        def checkpoint(expected, count):
            with closing(sqlite3.connect(server.db)) as db:
                self.assertEqual(db.execute("SELECT id,path,catalog_title,rating,play_count,leave_ratio,disposal,disposal_reason "
                                            "FROM asset WHERE medium='video'").fetchall(),
                                 [(1, str(expected), "fourthmovie", 5, 3, .375, None, None)])
                self.assertEqual(db.execute("SELECT status FROM task_run WHERE task_key='library-processing'").fetchall(),
                                 [("succeeded",)] * count)
                self.assertFalse(db.execute("SELECT asset_id FROM scan_pending_asset").fetchall())
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

        with closing(sqlite3.connect(server.db)) as db:
            write_owned_fields(db, [1], {"catalog_title": "fourthmovie"}, "user:manual")
            db.execute("UPDATE asset SET rating=5,play_count=3,leave_ratio=.375 WHERE id=1")
            db.commit()
        server.visit("scan-full", released=movie)
        checkpoint(movie, 1)

        moved = movie.rename(movie.with_name("renamed.mp4"))
        server.visit("scan-incremental", released=moved)
        checkpoint(moved, 2)

        absent = moved.rename(server.root / "detached.mp4")
        with closing(sqlite3.connect(server.db)) as db:
            db.execute("UPDATE asset SET disposal='vanished',disposal_reason='missing' WHERE id=1")
            db.commit()
        absent.rename(moved)
        server.visit("scan-return", released=moved)
        checkpoint(moved, 3)
        server.visit("play-returned", released=moved)
