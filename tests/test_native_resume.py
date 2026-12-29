"""播放记忆和心跳用各自的临时清单及原账本独立回放。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from peach import native_stream, subtitle_memory, web_activity
from peach.user_messages import UserValueError
from support.ledger import fresh_ledger
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module, playback_sample


class Ledger:
    def __init__(self, directory):
        self.db = sqlite3.connect(fresh_ledger(directory))
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute("INSERT INTO asset(id,location,path,name,medium,size) "
                            "VALUES(1,'local','one.mp4','one','video',1)")
        self.commits = []
        self.refreshes = 0

    @contextmanager
    def write_transaction(self, *, notify=True):
        with self.db:
            yield self.db
        self.commits.append(notify)

    def cache_bust(self):
        self.refreshes += 1

    def row(self):
        return tuple(self.db.execute("SELECT play_count,play_seconds,last_played,leave_ratio,max_reached,"
                                     "seek_count FROM asset WHERE id=1").fetchone())


def position(seconds, stamp):
    return {"position": {"seconds": seconds, "updated_at": stamp}}


def apply(store, change):
    try:
        return store.patch(change)
    except UserValueError as error:
        return error.code


class ResumeContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old, self.new = [Path(tmp.name).resolve() / name for name in ("old", "new")]
        self.old.mkdir()
        self.new.mkdir()

    def test_position_order_style_track_and_offset_match_legacy_across_restarts(self):
        rng = random.Random(0x5631)
        key = "file:示例"
        track = {"key": key, "name": "字幕", "text": "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n故事"}
        changes = [{"track": track, "selected": key}, {"selected": None},
                   {"selected": "sidecar:local:" + "a" * 64}, {"selected": key}, {"quality_pixels": 720},
                   {"rate": 1.25}, position(10, 40), position(0, 41), position(60, 41),
                   {**position(33, 39), "rotation": 180}, {"caption_style": {"color": "yellow"}},
                   {"subtitle_offsets": {key: 500}}, {"subtitle_offsets": {key: 0}}]
        for i in range(80):
            changes.append(rng.choice([position(rng.random() * 7200, rng.randint(1, 120)),
                {"selected": rng.choice([None, key, "native:2", "sidecar:7"])},
                {"subtitle_offsets": {key: rng.choice([0, -500, 500])}},
                {"rotation": rng.choice([0, 90, 180, 270])},
                {"caption_style": {"size": rng.choice(["75", "100", "400"])}}]))

        def replay(folder):
            return [apply(subtitle_memory.SubtitleMemory(folder, "item:1"), change) for change in changes]
        with patch.object(native_stream, "extension", return_value=None):
            expected = replay(self.old)
        with patch.object(native_stream, "extension", return_value=self.native), \
                patch.object(subtitle_memory, "_validate_patch", side_effect=AssertionError("legacy patch")):
            self.assertEqual(replay(self.new), expected)
        for folder in (self.old, self.new):
            saved = subtitle_memory.SubtitleMemory(folder, "item:1")
            self.assertEqual(len(saved.read()["tracks"]), 1)
            self.assertEqual(saved.track_path(saved.read()["tracks"][0]["file"]).read_bytes(), track["text"].encode())
        self.assertEqual(json.loads((self.old / "item-1/subtitles.json").read_bytes()),
                         json.loads((self.new / "item-1/subtitles.json").read_bytes()))

    def test_invalid_inputs_match_localized_failures_without_committing_anything(self):
        changes = [None, [], {}, {"other": 1}, {"rotation": 90.0}, {"rate": False}, {"rate": 4},
                   {"selected": 1}, {"selected": "file:absent"}, {"track": {}}, {"selected": None, "track": 1},
                   {"selected": None, "track": {"text": "broken"}}, {"quality_pixels": -1},
                   {"caption_style": {"unknown": "black"}}, {"caption_style": {"window": 0}},
                   {"subtitle_offsets": {"file:x": True}}, {"subtitle_offsets": {"file:x": 60001}},
                   {"subtitle_offsets": {"invalid": 300}}, {"position": {}}, position(True, 1),
                   position(0, False), position(604801, 2), position(-1, 2), position(0, 2 ** 54)]
        def failures(root, engine):
            store = subtitle_memory.SubtitleMemory(root, "follow:5:main")
            with patch.object(native_stream, "extension", return_value=engine):
                values = [apply(store, change) for change in changes]
                self.assertTrue(all(isinstance(code, str) for code in values))
                self.assertFalse(store.manifest.exists())
                return values
        self.assertEqual(failures(self.new, self.native), failures(self.old, None))

    def test_concurrent_resets_do_not_reappear_and_stale_updates_do_not_publish(self):
        self.assertTrue(hasattr(self.native, "MemoryPatch"))
        store = subtitle_memory.SubtitleMemory(self.new, "follow:5:0")
        with patch.object(native_stream, "extension", return_value=self.native):
            with ThreadPoolExecutor(max_workers=6) as executor:
                list(executor.map(store.patch, [position(i, i) for i in range(1, 18)] +
                                  [position(0, 18), {"rotation": 270}, {"rate": 2}]))
            value = store.read()
            self.assertEqual((value["position"], value["rotation"], value["rate"]),
                             (position(0, 18)["position"], 270, 2))
            with patch.object(subtitle_memory, "atomic_write_text", side_effect=AssertionError("stale write")):
                self.assertEqual(store.patch(position(17, 17)), value)
            self.assertNotIn("position", subtitle_memory.SubtitleMemory(self.new, "follow:5:main").read())

    def test_play_count_and_heartbeats_commit_once_without_invalidating_the_grid(self):
        rng = random.Random(0xF05)
        events = [dict(id=1, position=rng.randint(0, 120), duration=rng.choice([0, 60, 70]),
                       delta=rng.uniform(-1, 12), seeks=rng.randint(-3, 4), ended=i == 70) for i in range(80)]

        def replay(folder, engine):
            contract = Ledger(folder)
            self.addCleanup(contract.db.close)
            with patch.object(native_stream, "extension", return_value=engine), \
                    patch.object(web_activity.time, "time", return_value=12345678.125):
                self.assertEqual(web_activity.w_play(contract, {"id": 1}), {"ok": True})
                rows = [(web_activity.w_activity(contract, event), contract.row()) for event in events]
            self.assertEqual(contract.commits, [True] + [False] * len(events))
            self.assertEqual(contract.refreshes, 1)
            self.assertEqual(contract.row()[0], 1)
            return rows
        expected = replay(self.old, None)
        self.assertTrue(hasattr(self.native, "playback_event"))
        self.assertEqual(replay(self.new, self.native), expected)

    def test_absent_assets_and_nonfinite_heartbeats_never_change_the_ledger(self):
        contract = Ledger(self.new)
        self.addCleanup(contract.db.close)
        original = contract.row()
        with patch.object(native_stream, "extension", return_value=self.native):
            for change in [{"id": 99}, {"id": 1, "delta": float("inf")}, {"id": 1, "duration": float("nan")},
                           {"id": 1, "position": -20}, {"id": 1, "id_only": True, "seeks": 2**80}]:
                with self.assertRaises(ValueError):
                    web_activity.w_activity(contract, change)
        self.assertEqual(contract.row(), original)
        self.assertEqual(contract.commits, [])

    def test_recent_ranks_only_local_videos_and_follows_and_carries_exact_progress(self):
        from datetime import timedelta
        from peach.api import create_app
        from peach.config import PeachSettings
        from peach.follow_store import FollowStore
        from support.web import route_client
        from tests.test_follow_store import MOMENT, _candidate, _fetch

        def view(folder, engine):
            state = folder / "state"
            app = create_app(PeachSettings(db_path=fresh_ledger(folder), configured=True, token="",
                                           follow_state_root=state, allowed_media_roots=(folder,)))
            with app.state.database.write_transaction() as db:
                db.executemany("INSERT INTO asset(id,location,path,name,medium,duration,last_played) "
                               "VALUES(?,'local',?,?,'video',45,?)",
                               [(i, f"clip-{i}.mp4", f"clip-{i}", i) for i in range(1, 26)])
                db.execute("UPDATE asset SET disposal='trash' WHERE id=25")
                db.execute("UPDATE asset SET location='online' WHERE id=24")
                db.execute("UPDATE asset SET medium='image' WHERE id=23")
                db.execute("UPDATE asset SET last_played=NULL WHERE id=22")
                posts = FollowStore(lambda: db, sources_root=state / "sources")
                ref = posts.register(provider="rule34video", ref="sample", label="Sample",
                                     url="https://media.test/sample", moment=MOMENT)
                posts.record(ref, _fetch([_candidate(str(i), f"Example {i}") for i in range(1, 15)], ref="sample"),
                             creator_aliases=(), moment=MOMENT)
                ids = sorted(row[0] for row in db.execute("SELECT id FROM follow_item"))
                for i in ids:
                    posts.record_playback(i, moment=MOMENT + timedelta(seconds=i))
            with patch.object(native_stream, "extension", return_value=engine), route_client(app) as client:
                for key, sec in (("item:21", 8.5), (f"follow:{ids[-1]}:main", 16.3)):
                    result = client.put(f"/api/player/memory?video={key}", json=position(sec, 10))
                    self.assertEqual(result.status_code, 200)
                late = client.put("/api/player/memory?video=item:21", json=position(0, 9))
                self.assertEqual(late.json()["position"], position(8.5, 10)["position"])
                result = client.get("/api/player/recent")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.headers["cache-control"], "no-store")
                items = result.json()["items"]
                self.assertEqual([row["id"] for row in items[:16]], list(range(21, 5, -1)))
                self.assertEqual([row["id"] for row in items[16:]], ids[::-1][:12])
                self.assertEqual(items[0]["position"]["seconds"], 8.5)
                self.assertEqual(items[16]["position"]["seconds"], 16.3)
                return items
        expected = view(self.old, None)
        with patch.object(self.native, "recent_playback", wraps=self.native.recent_playback) as query:
            self.assertEqual(view(self.new, self.native), expected)
            query.assert_called_once()


class OriginalHistory(unittest.TestCase):
    @windows_ledger_roots
    def test_notification_reopens_exact_position_and_closing_keeps_the_ledger(self):
        from contextlib import closing
        server, movie = playback_sample(self)
        server.visit("history", released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            count, watched, reached, seeks = db.execute(
                "SELECT play_count,play_seconds,max_reached,seek_count FROM asset WHERE id=1").fetchone()
            self.assertEqual(count, 1)
            self.assertGreater(watched, 0)
            self.assertGreater(reached, 0)
            self.assertGreaterEqual(seeks, 1)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        manifest, = server.data.rglob("subtitles.json")
        saved = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertAlmostEqual(saved["position"]["seconds"], 6, delta=0.5)
        # 通知中心明确要求自动开播。重启后再核对第二次开播，不与手动首次播放混计。
        server.visit("continue", released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            after = db.execute("SELECT play_count FROM asset WHERE id=1").fetchone()[0]
            self.assertEqual(after - count, 1)
