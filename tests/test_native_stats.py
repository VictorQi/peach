"""统计页、覆盖清单和播放热力共用原账本的可见范围与去重口径。"""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, settings_file, web_stats as stats
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module
from tests.test_native_entities import profiles


def collection(root):
    contract = profiles(root)
    with contract.write_transaction() as db:
        db.execute("UPDATE asset SET first_seen='2026-01-01',snapshot_path='recorded.jpg' WHERE id=2")
        db.execute("UPDATE asset SET code=NULL,duration=NULL WHERE id=4")
        db.execute("UPDATE asset SET play_count=2,last_played=?,play_seconds=90,feedback='seen' WHERE id IN (1,6)",
                   (datetime(2026, 9, 21, 23, 30).timestamp(),))
        db.execute("UPDATE asset SET play_count=1,last_played=?,play_seconds=20 WHERE id=2",
                   (datetime(2026, 9, 22, 0, 10).timestamp(),))
        db.execute("INSERT INTO asset_preference(profile_id,asset_id,liked,reason,updated_at) "
                   "VALUES('local-default',1,1,'','t')")
        db.execute("INSERT INTO asset(id,location,path,name,medium,size) VALUES"
                   "(9,'local','A/extra-trailer.mp4','extra-trailer.mp4','video',4096),"
                   "(10,'local','A/002.jpg','002.jpg','image',2048)")
        db.execute("INSERT INTO follow_source(id,provider,ref,label,url,created_at,updated_at) "
                   "VALUES(1,'x','ref','Demo','https://example.test','t','t')")
        db.execute("INSERT INTO follow_item(id,source_id,external_id,title,release_key,asset_id,first_seen_at,last_seen_at) "
                   "VALUES(1,1,'saved','Saved','saved',1,'t','t'),(2,1,'other','Other','other',NULL,'t','t')")
        db.executemany("INSERT INTO follow_playback(follow_item_id,play_count,last_played,play_seconds)"
                       " VALUES(?,?,?,?)", [(1, 5, datetime(2026, 9, 20, 8, 5).timestamp(), 30),
                                            (2, 2, datetime(2026, 9, 21, 13).timestamp(), 100)])
    return contract


def volumes():
    rows = [dict(kind=kind, root=path, online=True, free=20, total=100, used=80, _volume=("device", device))
            for kind, path, device in [("system", "S:/", 8), ("local", "S:/A", 8), ("local", "D:/A", 4)]]
    return rows + [dict(kind="cloud", root=None, online=False, free=None, total=None, used=None)]


class InventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        cfg = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(root / "config")})
        self.enterContext(patch.object(settings_file, "active", return_value=cfg))
        self.enterContext(patch.object(stats, "_storage_volumes", side_effect=volumes))
        self.before = collection(root / "before")
        self.after = collection(root / "after")

    def compare(self, read):
        with patch.object(native_stream, "extension", return_value=None):
            expected = read(self.before)
        module = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(read(self.after), expected)
        return expected, module

    def test_coverage_inventory_and_replays_deduplicate_follow_without_losing_time(self):
        data, module = self.compare(stats.q_stats)
        self.assertEqual(data["attribution"]["videos"], 6)
        self.assertEqual(data["consumption"]["played"], 3)
        self.assertEqual(data["consumption"]["play_seconds"], 330)
        self.assertEqual(data["consumption"]["liked"], 1)
        self.assertEqual(data["replays"], [{"k": 1, "n": 1}, {"k": 2, "n": 2}])
        self.assertEqual(sum(x["count"] for x in data["play_activity"]["days"]), 4)
        self.assertEqual(data["storage_summary"], dict(volumes=3, online=2, measured=2, free=40, used=160, total=200))
        self.assertEqual(data["disk_c"], data["system_disk"])
        self.assertTrue(all("_volume" not in row for row in data["storage_volumes"]))
        module.stats_inventory.assert_called_once()
        module.stats_playback.assert_called_once()
        module.stats_storage.assert_called_once()

    def test_a_scan_between_inventory_and_watch_totals_cannot_mix_revisions(self):
        c = self.after
        with closing(sqlite3.connect(c.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        read = stats._ledger_stats

        def publish(*args):
            result = read(*args)
            with c.write_transaction() as writer:
                writer.execute("INSERT INTO asset(id,location,path,name,medium,play_count) "
                               "VALUES(99,'local','new.mp4','new.mp4','video',1)")
            return result

        with patch.object(native_stream, "extension", return_value=self.module):
            with patch.object(stats, "_ledger_stats", side_effect=publish):
                before = stats.q_stats(c)
            after = stats.q_stats(c)
        self.assertEqual((before["attribution"]["videos"], before["consumption"]["library_played"]), (6, 2))
        self.assertEqual((after["attribution"]["videos"], after["consumption"]["library_played"]), (7, 3))

    def test_each_metric_drills_down_to_the_same_visible_files(self):
        rng = random.Random(96713)
        cases = [dict(field=k, state=state) for k in stats._COVERAGE_FIELDS for state in ("present", "missing")]
        for _ in range(160):
            cases.append(dict(field=rng.choice(list(stats._COVERAGE_FIELDS)), state=rng.choice(["present", "missing"]),
                              q=rng.choice(["", "DOC", "-34", "?", "'", "%", "4K", " -- "]),
                              sort=rng.choice(["", "name", "title", "location", "code"]), dir=rng.choice(["asc", "desc"]),
                              limit=rng.choice([1, 2, 0, 101, -2]), page=rng.choice([1, 0, 2, 10, 900])))
        pages, module = self.compare(lambda c: [stats.q_stats_items(c, query) for query in cases])
        counts = stats.q_stats(self.before)["attribution"]
        for n, field in enumerate(stats._COVERAGE_FIELDS):
            present, absent = pages[2*n:2*n+2]
            self.assertEqual(present["total"], counts[field])
            self.assertEqual(present["total"] + absent["total"], counts["videos"])
            self.assertFalse({row["id"] for row in present["items"]} & {row["id"] for row in absent["items"]})
        module.stats_coverage.assert_called()
        for patch_args in [dict(field="*"), dict(state="other"), dict(sort="a.id"), dict(dir="ASC;")]:
            for engine in [None, self.module]:
                with patch.object(native_stream, "extension", return_value=engine), self.assertRaises(ValueError):
                    stats.q_stats_items(self.after, {"field": "tags", **patch_args})

    def test_inventory_and_items_obey_the_same_root_with_bound_parameters(self):
        roots = ("a.id <= ? AND a.location=?", [3, "local"])
        with patch.object(stats, "catalog_root_predicate", return_value=roots):
            (data, items), module = self.compare(lambda c: (stats.q_stats(c), stats.q_stats_items(c, {"field": "code"})))
        self.assertEqual(data["attribution"]["videos"], 3)
        self.assertEqual(items["total"], 3)
        self.assertEqual(data["consumption"]["played"], 3)
        module.stats_coverage.assert_called_once()


class OriginalStatistics(unittest.TestCase):
    @windows_ledger_roots
    def test_inventory_links_open_the_corresponding_coverage_pages(self):
        import shutil
        from support.native_stream import playback_sample

        server, movie = playback_sample(self)
        with closing(sqlite3.connect(server.db)) as db:
            db.execute("""UPDATE asset SET code='SYN-270',field_owners='{"code":"user:manual"}' WHERE id=1""")
            second = movie.with_name("second-movie.mp4")
            shutil.copyfile(movie, second)
            db.execute("INSERT INTO asset(id,location,path,name,medium,size,width,height,has_audio,duration)"
                       " VALUES(2,'local',?,?,'video',?,768,576,1,12)",
                       (str(second), second.name, second.stat().st_size))
            db.execute("INSERT INTO asset(id,location,path,name,medium,disposal,code)"
                       " VALUES(3,'local',?,'missing.mp4','video','vanished','SYN-271')",
                       (str(second.with_name("missing.mp4")),))
            db.commit()
            self.assertEqual(db.execute("SELECT code FROM asset WHERE id=1").fetchone()[0], "SYN-270")
        try:
            server.visit("stats", released=second)
        finally:
            with closing(sqlite3.connect(server.db)) as db:
                self.assertEqual(db.execute("SELECT code FROM asset WHERE id=1").fetchone()[0], "SYN-270")
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT sum(COALESCE(play_count,0)) FROM asset").fetchone()[0], 0)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
