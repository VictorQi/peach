"""合成的时间窗、来源与本机账本通过原偏好入口逐字段比对。"""
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
import json
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, settings_file, taste_browsing, taste_history, web_stats
from peach.user_messages import UserValueError
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module
from tests.test_native_stats import collection


def session(root):
    c = collection(root)
    c.taste_history_store = root / "sources" / "history.sqlite"
    c.taste_history_root = root / "review"
    c.taste_history_import_root = root / "imports"
    c.taste_history_manifest = root / "state" / "manifest.json"
    with c.write_transaction() as db:
        db.execute("UPDATE asset SET feedback=NULL WHERE id=8")
        db.execute("UPDATE asset SET creator='Straße',studio='Synth',o_count=4,rating=90 WHERE id=1")
        db.execute("UPDATE asset SET feedback='dislike',studio='SYNTH' WHERE id=2")
        db.execute("UPDATE asset SET feedback='seen',creator='STRASSE',last_played='2026-08-03T16:00:00Z' WHERE id=3")
        db.execute("UPDATE asset SET feedback='dislike',play_count=1,play_seconds=40,last_played=NULL WHERE id=4")
        db.execute("UPDATE asset SET code='SYN-701' WHERE id IN (1,2)")
        db.execute("INSERT INTO asset_preference(profile_id,asset_id,liked,reason,updated_at)"
                   " VALUES('other',5,1,'','t')")
    return c


class TasteReads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = root = Path(temp.name).resolve()
        cfg = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(root / "config")})
        self.enterContext(patch.object(settings_file, "active", return_value=cfg))
        self.enterContext(patch.object(web_stats, "browser_sources", return_value=[]))
        self.before = session(root / "left")
        self.after = session(root / "right")

    def compare(self, fn):
        with patch.object(native_stream, "extension", return_value=None):
            expected = fn(self.before)
        module = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(fn(self.after), expected)
        return expected, module

    def test_windows_keep_explicit_ratings_representatives_and_profile_separate(self):
        def read(c):
            with c.read_connection() as db:
                return [taste_history.build_taste_dashboard(c.taste_history_store, db, since=since,
                                                             exclude_disliked=exclude)
                        for since in (None, "2026-08-03T16:00:00+00:00", "2099-01-01T00:00:00+00:00")
                        for exclude in (False, True)]
        rows, module = self.compare(read)
        self.assertEqual(rows[0]["summary"]["liked"], 1)
        self.assertEqual(rows[0]["summary"]["disliked"], 2)
        self.assertEqual(rows[-1]["summary"]["peach_items"], 0)
        self.assertGreater(rows[0]["summary"]["peach_items"], rows[2]["summary"]["peach_items"])
        self.assertNotEqual(rows[0]["rankings"]["performers"], rows[1]["rankings"]["performers"])
        self.assertEqual(module.taste_dashboard.call_count, 6)
        self.assertFalse(self.after.taste_history_store.exists())
        with self.assertRaises(ValueError):
            web_stats.q_taste(self.after, {"window": "3m"})

    def test_synthetic_history_and_bookmarks_preserve_order_and_privacy(self):
        export = self.root / "export.json"
        export.write_text(json.dumps([{"url": f"https://onlyfans.com/{label}", "dt": 1700000000 + i * 90,
                                       "metadata": None} for i, label in enumerate(["account", "sample", "account"])]),
                          encoding="utf-8")
        marks = self.root / "favorites.html"
        marks.write_text('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><DT><A HREF="https://onlyfans.com/account" '
                         'ADD_DATE="1700000000">Sample</A></DL>', encoding="utf-8")
        taste_history.import_history_exports([export, marks], self.before.taste_history_store, host="demo")
        self.after.taste_history_store.parent.mkdir()
        # 两套独立输入连导入时间戳也一致。
        with closing(sqlite3.connect(self.before.taste_history_store)) as source:
            with closing(sqlite3.connect(self.after.taste_history_store)) as copy:
                source.backup(copy)
        def read(c):
            with c.read_connection() as db:
                return [taste_history.build_taste_dashboard(c.taste_history_store, db, since=since)
                        for since in (None, "2023-11-14T22:15:00+00:00", "2099-01-01T00:00:00+00:00")]
        data, module = self.compare(read)
        self.assertEqual([row["summary"]["history_visits"] for row in data], [3, 1, 0])
        self.assertEqual([row["summary"]["bookmarks"] for row in data], [1, 0, 0])
        self.assertNotIn("https://", json.dumps(data))
        self.assertEqual(data[0]["activity"]["hours"], [{"weekday": 2, "hour": 6, "count": 3}])
        self.assertEqual(module.taste_window.call_count, 3)

    def test_matching_code_and_performer_return_only_grouped_signals(self):
        for c in (self.before, self.after):
            record = taste_browsing.BrowsingRecorder(c, clock=lambda: datetime(2026, 2, 7, tzinfo=UTC))
            self.assertTrue(record.work("SYN-701", lambda: ["小米"], "https://example.test/film"))
            self.assertTrue(record.performer("https://example.test/demo", "Mira"))
        queries = [{"code": " SYN-701 "}, {"code": "syn701"}, {"performer": "1"}, {"performer": "6"},
                   {"performer": "99"}, {"code": "??"}]
        data, module = self.compare(lambda c: [taste_browsing.q_taste_signals(c, x) for x in queries])
        self.assertEqual(data[0]["levels"][-1]["assets"], 2)
        self.assertEqual(data[0]["levels"][-1]["disliked"], 1)
        self.assertEqual(data[0]["levels"][-1]["play_count"], 3)
        self.assertEqual(data[2]["levels"][0]["pages"], 1)
        self.assertEqual(data[2]["levels"][0]["works"], 1)
        self.assertFalse(data[3]["found"])
        self.assertFalse(data[4]["found"])
        self.assertTrue(module.taste_signals.called)
        for args in [{}, {"code": "a", "performer": "2"}, {"performer": "-1"}, {"code": "a"*81}]:
            with self.assertRaises(UserValueError):
                taste_browsing.q_taste_signals(self.after, args)

    def test_invalid_identity_is_rejected_before_sql_and_no_source_is_touched(self):
        for value in ["²", str(2**63), "1" * 5000]:
            with self.subTest(value=value[:5]), self.assertRaises(UserValueError):
                taste_browsing.q_taste_signals(self.after, {"performer": value})
        self.assertFalse(self.after.taste_history_store.exists())

    def test_generated_watches_keep_ranks_limits_and_stable_ties(self):
        rng = random.Random(865813)
        rows = [(i, "local", f"extra/{i}", f"{i}.mp4", "video", rng.choice(["", "Straße", "A", "用户", None]),
                 f"Studio {i % 83}", rng.randrange(20), rng.randrange(36000) / 7, rng.randrange(16),
                 rng.randrange(101), rng.choice(["seen", "dislike", None]), rng.randrange(1690000000, 1700000000))
                for i in range(100, 1003)]
        for c in (self.before, self.after):
            with c.write_transaction() as db:
                db.executemany("INSERT INTO asset(id,location,path,name,medium,creator,studio,play_count,play_seconds,"
                               "o_count,rating,feedback,last_played) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                db.executemany("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence)"
                               " VALUES(?,?,'performer','synthetic',1)", [(row[0], 1 if row[0] % 2 else 3) for row in rows])
        data, module = self.compare(lambda c: web_stats.q_taste(c, {"window": "all"}))
        self.assertEqual(len(data["rankings"]["peach_studios"]), 20)
        self.assertGreater(data["summary"]["peach_items"], 900)
        module.taste_dashboard.assert_called_once()

    def test_invalid_window_is_rejected_before_scheduling_reading_or_modifying_sources(self):
        c = self.after
        bad = {"window": "3650d"}
        with patch.object(web_stats, "enabled_history_sources", return_value=[]) as discover, \
             patch.object(web_stats, "enabled_bookmark_sources", return_value=[]), \
             patch.object(c.taste_refresh_job, "start") as start, \
             patch.object(web_stats, "configure_browser") as configure, \
             patch.object(web_stats, "remove_history_source") as remove:
            for function, body in [
                (web_stats.w_taste_refresh, bad),
                (web_stats.w_taste_refresh, {**bad, "background": True}),
                (web_stats.w_taste_source, {**bad, "operation": "disable", "id": "demo"}),
            ]:
                with self.subTest(body=body), self.assertRaisesRegex(ValueError, "invalid taste window"):
                    function(c, body)
            discover.assert_not_called()
            start.assert_not_called()
            configure.assert_not_called()
            remove.assert_not_called()
        self.assertFalse(c.taste_history_store.exists())

    def test_refresh_joins_running_job_and_never_reimports_finished_profiles(self):
        from threading import Event
        from peach.user_messages import UserInterruptedError

        c = self.after
        sources = [taste_history.HistorySource("demo", name, self.root / name) for name in ("one", "two")]
        started, release = Event(), Event()
        seen = []

        def refresh(group, store, *, progress):
            seen.append(group[0].profile)
            started.set()
            if not release.wait(10):
                raise RuntimeError("test timed out waiting for duplicate start")
            return [{"browser": "demo", "profile": group[0].profile}]

        with patch.object(web_stats, "enabled_history_sources", return_value=sources), \
             patch.object(web_stats, "enabled_bookmark_sources", return_value=[]), \
             patch.object(web_stats, "refresh_history", side_effect=refresh):
            try:
                first = web_stats.w_taste_refresh(c, {"background": True, "window": "30d"})
                self.assertTrue(started.wait(10))
                second = web_stats.w_taste_refresh(c, {"background": True, "window": "30d"})
                self.assertEqual(first["job_id"], second["job_id"])
            finally:
                release.set()
                if c.taste_refresh_job.thread:
                    c.taste_refresh_job.thread.join(10)
            self.assertEqual(c.taste_refresh_job.snapshot()["status"], "complete")
            self.assertEqual(seen, ["one", "two"])
            self.assertEqual(len(c.task_runs.query(task_key="taste-refresh")), 1)
            seen.clear()
            state = {}

            def pause(**fields):
                state.update(fields)
                return "checked" not in fields

            with self.assertRaises(UserInterruptedError):
                web_stats.w_taste_refresh(c, {"window": "7d"}, checkpoint=pause)
            self.assertEqual(seen, ["one"])
            result = web_stats.w_taste_refresh(c, {"window": "7d"}, resume_state=state)
            self.assertEqual(seen, ["one", "two"])
            self.assertEqual(result["dashboard"]["window"], "7d")
            self.assertEqual([r["profile"] for r in result["refresh"]], seen)


class OriginalTaste(unittest.TestCase):
    @windows_ledger_roots
    def test_window_and_one_refresh_use_an_isolated_browser_profile(self):
        from support.native_stream import playback_sample
        from tests import test_web_e2e

        server, movie = playback_sample(self)
        home = server.root / "synthetic-home"
        path = home / "Local/Google/Chrome/User Data/Default/History"
        path.parent.mkdir(parents=True)
        now = datetime.now(UTC)
        with closing(sqlite3.connect(path)) as db:
            db.executescript(
                "CREATE TABLE urls(id INTEGER PRIMARY KEY, url TEXT, title TEXT);"
                "CREATE TABLE visits(id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER, visit_duration INTEGER);"
                "INSERT INTO urls VALUES(1,'https://example.test/local','Synthetic metadata');")
            db.execute("INSERT INTO visits VALUES(1,1,?,0)", (int((now.timestamp() + 11644473600) * 1e6),))
            db.commit()
        with closing(sqlite3.connect(server.db)) as db:
            db.execute("UPDATE asset SET play_seconds=8,play_count=1,last_played=? WHERE id=1", (now.timestamp(),))
            db.execute("INSERT INTO asset(location,path,name,medium,play_seconds,play_count,last_played)"
                       " VALUES('local',?,'older.mp4','video',42,1,?)",
                       (str(movie.with_name("older.mp4")), (now - timedelta(days=20)).timestamp()))
            db.commit()
        offline = test_web_e2e.offline_environment

        def isolated(root, proxy, **kwargs):
            return offline(root, proxy, **kwargs, USERPROFILE=str(home), HOME=str(home),
                           APPDATA=str(home / "Roaming"), LOCALAPPDATA=str(home / "Local"))

        with patch.object(test_web_e2e, "offline_environment", isolated):
            server.visit("taste", released=path)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT status FROM task_run WHERE task_key='taste-refresh'").fetchall(),
                             [("succeeded",)])
            self.assertEqual(db.execute("SELECT sum(play_count) FROM asset").fetchone()[0], 2)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        with closing(sqlite3.connect(path)) as source:
            self.assertEqual(source.execute("SELECT count(*) FROM visits").fetchone()[0], 1)
