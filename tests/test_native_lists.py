"""使用两本临时账本逐字段比较播放列表、续播目标、收藏和命名筛选。"""
from pathlib import Path
import json
import random
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, settings_file
from peach import web_library_shortcuts as shortcuts, web_playlists as playlists
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module
from tests.test_native_entities import profiles


def seed(root):
    c = profiles(root)
    with c.write_transaction() as db:
        db.execute("INSERT INTO profile(id,user_id,name,is_default,settings_json,created_at,updated_at) "
                   "VALUES('other','local','Other',0,'{}','t','t')")
        db.execute("INSERT INTO playlist(id,profile_id,name,source_kind,current_asset_id,created_at,updated_at)"
                   " VALUES(1,'local-default','Mix','manual',4,'t','a'),(2,'local-default','Empty','manual',NULL,'t','b'),"
                   "(3,'other','Other','manual',3,'t','c')")
        db.execute("INSERT INTO playlist_item(playlist_id,asset_id,position,added_at)"
                   " VALUES(1,2,0,'a'),(1,4,1,'b'),(1,1,2,'c'),(3,3,0,'d')")
        db.execute("UPDATE asset SET snapshot_path='thumb-'||id WHERE id IN (1,2,4)")
        db.execute("INSERT INTO watch_queue(profile_id,asset_id,added_at,source)"
                   " VALUES('local-default',1,'t','web'),('local-default',4,'t','web'),('other',3,'t','web')")
        db.execute("UPDATE profile SET settings_json=? WHERE id='local-default'",
                   (json.dumps({"libraryShortcuts": {
                       "favorites": [{"entity_id": 99}, {"entity_id": 1}, {"entity_id": 10}, {"entity_id": 404},
                                     {"kind": "tag", "name": "Theme"}, {"entity_id": True}, {"entity_id": 6}],
                       "filters": [{"id": "pending", "name": "Later", "href": "/watch-later?sort=new&dir=asc"},
                                   {"id": "bad", "name": "Offsite", "href": "https://invalid.example/"}]}}),))
    return c


class PlaylistReads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        cfg = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(root / "config")})
        self.enterContext(patch.object(settings_file, "active", return_value=cfg))
        self.before, self.after = seed(root / "before"), seed(root / "after")
        for session in (self.before, self.after):
            self.enterContext(patch.object(session, "has_snapshot", side_effect=lambda p: bool(p)))

    def compare(self, read):
        with patch.object(native_stream, "extension", return_value=None):
            expected = read(self.before)
        module = Mock(wraps=self.native)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(read(self.after), expected)
        return expected, module

    def test_order_current_cover_faces_and_other_profile(self):
        def read(c):
            with self.assertRaises(KeyError):
                playlists.q_playlist(c, {"id": 3})
            return (playlists.q_playlists(c)["items"], playlists.q_playlist(c, {"id": 1}),
                    playlists.q_playlist(c, {"id": 2}))

        (cards, queue, empty), module = self.compare(read)
        self.assertEqual([row["id"] for row in cards], [2, 1])
        self.assertEqual(cards[1]["preview_ids"], [4, 2, 1])
        self.assertEqual([row["id"] for row in cards[1]["faces"]], [1, 3])
        self.assertEqual([row["id"] for row in queue["items"]], [2, 4, 1])
        self.assertFalse(any({"path", "snapshot_path"} & row.keys() for row in queue["items"]))
        self.assertEqual(empty["items"], [])
        self.assertIsNone(empty["current_asset_id"])
        module.playlist_cards.assert_called()
        module.playlist_detail.assert_called()
        module.playlist_faces.assert_called()

    def test_card_and_detail_never_target_missing_or_unrelated_items_and_do_not_write_back(self):
        for c, engine in ((self.before, None), (self.after, self.native)):
            with self.subTest(native=bool(engine)), patch.object(native_stream, "extension", return_value=engine):
                for current, gone, target in [(4, [4], 2), (3, [4], 2), (1, [2, 4], 1), (1, [1, 2, 4], None)]:
                    with c.write_transaction() as db:
                        db.execute("UPDATE playlist SET current_asset_id=? WHERE id=1", (current,))
                        db.executemany("UPDATE asset SET disposal='vanished' WHERE id=?", [(n,) for n in gone])
                    card = playlists.q_playlists(c)["items"][1]
                    detail = playlists.q_playlist(c, {"id": 1})
                    self.assertEqual(card["current_asset_id"], target)
                    self.assertEqual(card["preview_asset_id"], target)
                    self.assertFalse(set(gone).intersection(card["preview_ids"]))
                    self.assertEqual(detail["current_asset_id"], target)
                    self.assertEqual([i["id"] for i in detail["items"]], [2, 4, 1])
                    with c.read_connection() as db:
                        self.assertEqual(db.execute("SELECT current_asset_id FROM playlist WHERE id=1").fetchone()[0], current)

    def test_generated_sequences_resolve_once_and_preserve_membership_order(self):
        rng = random.Random(45099)
        with patch.object(native_stream, "extension", return_value=self.native):
            for _ in range(80):
                ids = rng.sample([1, 2, 3, 4, 5], rng.randrange(6))
                current = rng.choice([None, *ids, 6])
                gone = set(rng.sample(ids, rng.randrange(len(ids) + 1)))
                with self.after.write_transaction() as db:
                    db.execute("DELETE FROM playlist_item WHERE playlist_id=1")
                    db.execute("UPDATE asset SET disposal=NULL WHERE id<=5")
                    db.executemany("INSERT INTO playlist_item(playlist_id,asset_id,position,added_at)"
                                   " VALUES(1,?,?,'t')", [(i, n) for n, i in enumerate(ids)])
                    db.executemany("UPDATE asset SET disposal='vanished' WHERE id=?", [(n,) for n in gone])
                    db.execute("UPDATE playlist SET current_asset_id=? WHERE id=1", (current,))
                card = playlists.q_playlists(self.after)["items"][1]
                queue = playlists.q_playlist(self.after, {"id": 1})
                live = [i for i in ids if i not in gone]
                first = live[0] if live else None
                expected = current if current in live else first
                self.assertEqual(card["preview_asset_id"], expected)
                self.assertEqual(queue["current_asset_id"], expected if current is not None else None)
                self.assertEqual([item["id"] for item in queue["items"]], ids)
                self.assertEqual(card["item_count"], len(ids))

    def test_favorites_fold_old_ids_and_saved_queue_keeps_its_profile(self):
        def read(c):
            with self.assertRaises(ValueError):
                shortcuts.q_filter_queue(c, {"id": "bad"})
            return shortcuts.q_library_shortcuts(c), shortcuts.q_filter_queue(c, {"id": "pending"})

        (data, queue), module = self.compare(read)
        self.assertEqual([row["entity_id"] for row in data["favorites"]], [1, 10, 2, 6])
        self.assertEqual([row["name"] for row in data["filters"]], ["Later"])
        self.assertEqual([row["id"] for row in queue["items"]], [1, 4])
        module.favorite_identity.assert_called()
        module.favorite_art.assert_called()
        module.CatalogPage.assert_called()


class OriginalPlaylist(unittest.TestCase):
    @windows_ledger_roots
    def test_open_skips_missing_row_and_reopening_resumes_the_selected_item(self):
        from contextlib import closing
        import shutil
        import sqlite3
        from support.native_stream import playback_sample

        server, movie = playback_sample(self)
        with closing(sqlite3.connect(server.db)) as db:
            for key in (2, 3):
                target = movie.with_name(f"sample-{key}.mp4")
                shutil.copyfile(movie, target)
                db.execute("INSERT INTO asset(id,location,path,name,medium,duration,width,height,has_audio,size) "
                           "VALUES(?,'local',?,?,'video',12,768,576,1,?)",
                           (key, str(target), target.name, target.stat().st_size))
            db.execute("UPDATE asset SET disposal='vanished' WHERE id=1")
            db.execute("INSERT INTO playlist(id,profile_id,name,source_kind,current_asset_id,created_at,updated_at)"
                       " VALUES(1,'local-default','Weekend','manual',1,'2026-01-01','2026-01-01')")
            db.executemany("INSERT INTO playlist_item(playlist_id,asset_id,position,added_at)"
                           " VALUES(1,?,?,'t')", [(1, 0), (2, 1), (3, 2)])
            db.commit()
        server.visit("lists", released=target)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT current_asset_id FROM playlist WHERE id=1").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT count(*) FROM playlist_item").fetchone()[0], 3)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
