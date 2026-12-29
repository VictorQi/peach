"""个人写入必须在当前 profile 的原账本事务中完成。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import random
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, settings_file, web_activity, web_library_shortcuts as shortcuts, web_playlists, web_stats
from peach.user_messages import UserValueError
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module, playback_sample
from tests.test_native_lists import seed


def edit(c, action, **values):
    return web_playlists.w_playlist(c, {"action": action, **values})


def view(reply):
    data = {**reply["playlist"]}
    for key in ("updated_at", "created_at"):
        if not data.pop(key):
            raise AssertionError(key)
    return data


def state(c):
    with c.read_connection() as db:
        return [[tuple(row) for row in db.execute(sql)] for sql in (
            "SELECT id,profile_id,name,source_kind,source_seed_asset_id,current_asset_id FROM playlist ORDER BY id",
            "SELECT playlist_id,asset_id,position FROM playlist_item ORDER BY playlist_id,position",
            "SELECT profile_id,asset_id,source FROM watch_queue ORDER BY profile_id,asset_id",
            "SELECT profile_id,asset_id,liked,reason,source FROM asset_preference ORDER BY profile_id,asset_id",
            "SELECT query,used_count FROM search_history ORDER BY query",
            "SELECT id,settings_json FROM profile ORDER BY id",
            "PRAGMA foreign_key_check",
        )]


class PersonalWrites(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        cfg = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(root / "cfg")})
        self.enterContext(patch.object(settings_file, "active", return_value=cfg))
        self.before, self.after = seed(root / "old"), seed(root / "new")
        for contract in self.before, self.after:
            self.enterContext(patch.object(contract, "has_snapshot", side_effect=bool))

    def compare(self, behavior):
        with patch.object(native_stream, "extension", return_value=None):
            expected = behavior(self.before)
        module = Mock(wraps=self.native)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(behavior(self.after), expected)
        return expected, module

    def test_saved_mix_reopens_after_reorder_and_remove_without_touching_the_other_profile(self):
        def update(c):
            replies = [view(edit(c, "create", name="  Weekend  ", asset_ids=[2, 1, 2], source_kind="mix",
                                 source_seed_asset_id=1))]
            playlist = replies[0]["id"]
            for action, data in (
                    ("add", {"asset_ids": [4, 1, 4]}), ("rename", {"name": "合成列表"}),
                    ("progress", {"asset_id": 4}), ("reorder", {"asset_ids": [1, 4, 2]}),
                    ("remove", {"asset_id": 4})):
                replies.append(view(edit(c, action, id=playlist, **data)))
            with self.assertRaises(KeyError):
                edit(c, "delete", id=3)
            self.assertEqual(edit(c, "delete", id=playlist), {"ok": True, "deleted": playlist})
            return replies, state(c)

        (replies, final), module = self.compare(update)
        self.assertEqual([row["current_asset_id"] for row in replies], [2, 2, 2, 4, 4, 1])
        self.assertEqual([item["id"] for item in replies[-1]["items"]], [1, 2])
        self.assertEqual(replies[0]["name"], "Weekend")
        self.assertEqual(replies[-1]["name"], "合成列表")
        self.assertEqual(final, state(self.before))
        self.assertIn((3, 3, 0), final[1])
        self.assertFalse(final[-1])
        self.assertTrue(module.playlist_write.called)

    def test_append_limit_is_per_list_and_excludes_existing_items(self):
        c = self.after
        with c.write_transaction() as db:
            db.executemany("INSERT INTO asset(id,location,path,name,medium) VALUES(?,'local',?,?,'video')",
                           ((i, f"{i}.mp4", f"{i}.mp4") for i in range(101, 302)))
        edit(c, "add", id=2, asset_ids=list(range(101, 300)))
        edit(c, "add", id=2, asset_ids=[101, 300])
        before = state(c)
        with self.assertRaises(UserValueError) as problem:
            edit(c, "add", id=2, asset_ids=[300, 301])
        self.assertEqual(problem.exception.code, "api.playlists.tooManyItems")
        self.assertEqual(before, state(c))

    def test_a_removed_binding_can_leave_a_hole_and_sparse_positions_must_still_be_editable(self):
        c = self.after
        with c.write_transaction() as db:
            db.execute("DELETE FROM playlist_item WHERE playlist_id=1 AND asset_id=4")
        added = view(edit(c, "add", id=1, asset_ids=[4]))
        self.assertEqual([(item["id"], item["position"]) for item in added["items"]], [(2, 0), (1, 1), (4, 2)])
        with c.write_transaction() as db:
            db.execute("UPDATE playlist_item SET position=1000000 WHERE playlist_id=1 AND asset_id=4")
        reordered = view(edit(c, "reorder", id=1, asset_ids=[4, 2, 1]))
        self.assertEqual([(item["id"], item["position"]) for item in reordered["items"]], [(4, 0), (2, 1), (1, 2)])

    def test_failed_reorder_is_atomic_and_preserves_original_dates(self):
        c = self.after
        before = state(c)
        with c.write_transaction() as db:
            db.execute("CREATE TRIGGER denied BEFORE UPDATE ON playlist_item WHEN NEW.position=1 "
                       "BEGIN SELECT RAISE(ABORT,'simulated full disk'); END")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated full disk"):
            edit(c, "reorder", id=1, asset_ids=[4, 2, 1])
        self.assertEqual(state(c), before)
        with c.read_connection() as db:
            self.assertEqual([row[0] for row in db.execute("SELECT added_at FROM playlist_item "
                                                          "WHERE playlist_id=1 ORDER BY position")], ["a", "b", "c"])


    def test_generated_playlist_commands_match_python_and_the_order_model(self):
        rng = random.Random(201155)
        commands = [(rng.choice(["add", "remove", "reorder", "progress"]), rng.sample([1, 2, 4], 3))
                    for _ in range(96)]

        def replay(c):
            members = [2, 4, 1]
            rows = []
            for action, choices in commands:
                target = choices[0]
                if action == "progress" and target not in members:
                    with self.assertRaises(UserValueError) as problem:
                        edit(c, action, id=1, asset_id=target)
                    self.assertEqual(problem.exception.code, "api.playlists.progressOutsidePlaylist")
                    continue
                if action == "add":
                    data = {"asset_ids": [target, target]}
                    if target not in members:
                        members.append(target)
                elif action == "remove":
                    data = {"asset_id": target}
                    if target in members:
                        members.remove(target)
                elif action == "reorder":
                    members = [i for i in choices if i in members]
                    data = {"asset_ids": members}
                else:
                    data = {"asset_id": target}
                result = view(edit(c, action, id=1, **data))
                self.assertEqual([(i["id"], i["position"]) for i in result["items"]],
                                 [(key, index) for index, key in enumerate(members)])
                rows.append(result)
            return rows, state(c)

        (_, ledger), module = self.compare(replay)
        self.assertFalse(ledger[-1])
        self.assertTrue(module.playlist_write.called)

    def test_invalid_identifiers_cannot_silently_select_a_different_movie_or_queue(self):
        c = self.after
        before = state(c)
        attempts = (
            ("id", lambda value: edit(c, "delete", id=value)),
            ("member", lambda value: edit(c, "create", name="Invalid", asset_ids=[value])),
            ("later", lambda value: web_activity.w_watch_later(c, {"id": value})),
            ("like", lambda value: web_activity.w_preference(c, {"id": value, "liked": True})),
        )
        for value in (True, 1.75, "1.0", 2 ** 65, None, [1]):
            for name, call in attempts:
                with self.subTest(value=value, field=name), self.assertRaises((TypeError, ValueError)):
                    call(value)
                self.assertEqual(before, state(c))
        with self.assertRaises(UserValueError):
            edit(c, "reorder", id=1, asset_ids=[1, 2, 2])
        with self.assertRaises(UserValueError):
            edit(c, "add", id=1, asset_ids=[999])
        self.assertEqual(before, state(c))

    def test_watch_like_notes_and_history_reopen_without_overwriting_other_profiles(self):
        def write(c):
            with c.write_transaction() as db:
                db.execute("INSERT INTO asset_preference(profile_id,asset_id,liked,reason,updated_at) "
                           "VALUES('other',2,1,'Other','t')")
            replies = [web_activity.w_watch_later(c, {"id": "2"}) for _ in range(3)]
            for liked, reason in ((True, ""), (True, "可重看"), (False, "私人记录"), (False, "")):
                replies.append(web_activity.w_preference(c, {"id": 2, "liked": liked, "reason": reason}))
            for text in ("  Demo ", "Demo", "第二", "第三"):
                replies.append(web_stats.w_search_history(c, {"query": text}))
            replies.append(web_stats.w_search_history(c, {"operation": "remove", "query": "第二"}))
            return replies, state(c)

        (replies, ledger), module = self.compare(write)
        self.assertEqual([r["watch_later"] for r in replies[:3]], [True, False, True])
        self.assertEqual(replies[5], {"ok": True, "liked": False, "like_reason": "私人记录"})
        self.assertEqual(replies[6], {"ok": True, "liked": False, "like_reason": ""})
        self.assertIn(("other", 3, "web"), ledger[2])
        self.assertIn(("local-default", 2, "web"), ledger[2])
        self.assertEqual([row[:4] for row in ledger[3]], [("other", 2, 1, "Other")])
        self.assertEqual(ledger[4], [("Demo", 2), ("第三", 1)])
        self.assertFalse(ledger[-1])
        for name in ("write_later", "write_preference", "write_history"):
            self.assertTrue(getattr(module, name).called)

    def test_interleaved_additions_and_history_writes_are_not_lost(self):
        c = self.after
        with c.write_transaction() as db:
            db.execute("DELETE FROM playlist_item WHERE playlist_id=2")

        def add(key):
            web_stats.w_search_history(c, {"query": "Shared"})
            edit(c, "add", id=2, asset_ids=[key])
        with ThreadPoolExecutor(max_workers=3) as workers:
            list(workers.map(add, [1, 2, 4] * 4))
        with c.read_connection() as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT query,used_count FROM search_history")],
                             [("Shared", 12)])
            self.assertEqual(sorted(row[0] for row in db.execute("SELECT asset_id FROM playlist_item WHERE playlist_id=2")),
                             [1, 2, 4])
            self.assertEqual(sorted(row[0] for row in db.execute("SELECT position FROM playlist_item WHERE playlist_id=2")),
                             [0, 1, 2])

    def test_shortcut_edits_keep_favorites_canonical_and_reordering_rejects_stale_ids(self):
        def change(c):
            reply = []
            with patch.object(shortcuts.uuid, "uuid4", side_effect=[Mock(hex="aaa"), Mock(hex="bbb")]):
                for name in ("A", "B"):
                    reply.append(shortcuts.w_library_shortcuts(c, {"action": "save_filter", "name": name,
                                                                    "href": "/?sort=new&q=" + name}))
            for _ in range(2):
                reply.append(shortcuts.w_library_shortcuts(c, {"action": "favorite", "entity_id": 1, "on": True}))
            reply.append(shortcuts.w_library_shortcuts(c, {"action": "reorder_filters", "ids": ["bbb", "pending", "aaa"]}))
            reply.append(shortcuts.w_library_shortcuts(c, {"action": "delete_filter", "id": "aaa"}))
            before = state(c)
            for body in ({"action": "reorder_filters", "ids": ["bbb", "pending", "aaa"]},
                         {"action": "save_filter", "name": "broken", "href": "https://invalid.example/"},
                         {"action": "save_filter", "name": "broken", "href": "/?bad=1"}):
                with self.assertRaises(UserValueError):
                    shortcuts.w_library_shortcuts(c, body)
                self.assertEqual(state(c), before)
            return reply, before

        (saved, rows), module = self.compare(change)
        self.assertEqual([row["id"] for row in saved[-1]["filters"]], ["bbb", "pending"])
        self.assertEqual(sum(item.get("entity_id") == 1 for item in saved[-1]["favorites"]), 1)
        self.assertEqual(dict(rows[5])["other"], "{}")
        self.assertTrue(module.write_shortcuts.called)

    def test_read_modify_write_reserves_the_ledger_before_the_first_lookup(self):
        c = self.after
        connect = c.database.connect
        observed = []

        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            if kwargs.get('write'):
                def record(statement):
                    text = statement.lstrip().upper()
                    if text.startswith('SELECT'):
                        observed.append(db.in_transaction)
                db.set_trace_callback(record)
            return db

        with patch.object(c.database, 'connect', side_effect=traced):
            edit(c, "add", id=1, asset_ids=[4])
            web_activity.w_watch_later(c, {"id": 2})
            web_activity.w_preference(c, {"id": 2, "liked": True})
            shortcuts.w_library_shortcuts(c, {"action": "delete_filter", "id": "pending"})
        self.assertGreaterEqual(len(observed), 4)
        self.assertTrue(all(observed), observed)


class PersonalPage(unittest.TestCase):
    @windows_ledger_roots
    def test_original_page_saves_and_reopens_preferences_membership_order_and_saved_filters(self):
        server, movie = playback_sample(self)
        other = movie.with_name("second.mp4")
        shutil.copyfile(movie, other)
        with closing(sqlite3.connect(server.db)) as db:
            db.execute("INSERT INTO asset(id,location,path,name,medium,duration,width,height,has_audio,size) "
                       "VALUES(2,'local',?,?,'video',12,768,576,1,?)", (str(other), other.name, other.stat().st_size))
            db.commit()
        for action in ("personal", "personal-reopen"):
            server.visit(action, released=movie)
            with closing(sqlite3.connect(server.db)) as db:
                self.assertEqual(db.execute("SELECT profile_id,asset_id FROM watch_queue").fetchall(), [('local-default', 1)])
                self.assertEqual(db.execute("SELECT asset_id,liked,reason FROM asset_preference").fetchall(), [(1, 1, '周末再看')])
                self.assertEqual(db.execute("SELECT name,current_asset_id FROM playlist").fetchall(), [('周末播放', 1)])
                self.assertEqual(db.execute("SELECT asset_id,position FROM playlist_item ORDER BY position").fetchall(), [(2, 0), (1, 1)])
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
