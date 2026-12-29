"""目录用途、手动归属以及真实文件移动使用临时账本与临时媒体根。"""
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import folder_rules, media_folders, nas_directories, native_stream, web_file_browser, web_folders
from peach import web_media_directory as directory
from peach.entities import upsert_asset_entity
from peach.field_owners import write_owned_fields
from peach.item_edit import PERFORMER_REMOVAL, removal_key
from peach.settings_file import PeachConfig
from peach.user_messages import UserOSError, UserValueError
from peach.web_state import WebContract
from support.conditions import windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import playback_module


def library(root):
    root.mkdir()
    db = fresh_ledger(root)
    c = WebContract(db, candidate_root=root / "generated", follow_state_root=root / "state", snapshot_root=root / "images")
    with c.write_transaction() as conn:
        conn.executemany("INSERT INTO asset(id,location,path,name,medium) VALUES(?, 'local',?,?,'video')",
                         [(i, "D:\\Movies\\" + name, name.split("\\")[-1])
                          for i, name in enumerate(["A\\one.mp4", "A\\set\\two.mp4", "A\\three.mp4", "AB\\four.mp4"], 1)])
        write_owned_fields(conn, [1], {"creator": "Personal"}, "user:manual")
    return c


class DirectoryContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.before = library(self.root / "one")
        self.after = library(self.root / "two")
        self.cfg = PeachConfig(self.root, self.root / "config.toml", present=True, locations={"local": ("D:\\Movies",)})
        self.enterContext(patch("peach.web_folders.settings_file.active", return_value=self.cfg))
        self.node = media_folders.folder_id("local", "D:\\Movies\\A")
        self.body = dict(folder=self.node, name="Demo", purpose="creator", future=True, recursive=True)

    def compare(self, read):
        with patch.object(native_stream, "extension", return_value=None):
            expected = read(self.before)
        module = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(read(self.after), expected)
        return expected, module

    def test_rule_conflicts_revisions_inheritance_and_withdrawal(self):
        def lifecycle(c):
            before = web_folders.w_folder_preview(c, self.body)
            submit = {**self.body, "action": "save", "plan_version": before["plan_version"], "expected_revision": 0}
            saved = web_folders.w_folder_rule(c, submit)
            with self.assertRaises(folder_rules.FolderRuleConflict):
                web_folders.w_folder_rule(c, submit)
            with c.write_transaction() as db:
                db.execute("INSERT INTO asset(id,location,path,name,medium) VALUES(5,'local',?,'five.mp4','video')",
                           ("D:\\Movies\\A\\set\\five.mp4",))
                self.assertEqual(folder_rules.apply_new(db, [5, 5]), 1)
                write_owned_fields(db, [3], {"creator": "Later edit"}, "user:manual")
            active = web_folders.q_folders(c, {"folder": self.node})
            removed = web_folders.w_folder_rule(c, dict(folder=self.node, action="remove",
                                                        expected_revision=active["rules_revision"]))
            with c.read_connection() as db:
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                state = [tuple(row) for row in db.execute("SELECT id,creator,field_owners FROM asset ORDER BY id")]
            return before, saved, active, removed, state

        (preview, saved, active, removed, state), module = self.compare(lifecycle)
        self.assertEqual((preview["total"], preview["applicable"]), (3, 2))
        self.assertEqual(saved, {"ok": True, "applied": 2, "conflicts": 1})
        self.assertEqual(active["rules_revision"], 2)
        self.assertEqual(removed["removed"], 3)
        self.assertEqual([row[1] for row in state], ["Personal", None, "Later edit", None, None])
        self.assertTrue(module.directory_rule.called)
        self.assertTrue(module.directory_conflict.called)
        self.assertTrue(module.directory_plan.called)

    def test_a_removed_performer_is_a_conflict_at_preview_and_invalidates_the_previous_plan(self):
        c = self.after
        body = {**self.body, "name": "Sample", "purpose": "performer"}
        with c.write_transaction() as db:
            eid = upsert_asset_entity(db, kind="performer", name="Sample", asset_id=4,
                                      role="performer", source="test")
        original = web_folders.w_folder_preview(c, body)
        with c.write_transaction() as db:
            db.execute("INSERT INTO review_decision(category,item_key,status,updated_at) VALUES(?,?,'rejected','t')",
                       (PERFORMER_REMOVAL, removal_key(1, eid)))
        current = web_folders.w_folder_preview(c, body)
        self.assertEqual(current["applicable"], 2)
        self.assertEqual(current["conflicts"][0]["id"], 1)
        self.assertNotEqual(current["plan_version"], original["plan_version"])
        with self.assertRaises(folder_rules.FolderRuleConflict):
            web_folders.w_folder_rule(c, {**body, "action": "save", "expected_revision": 0,
                                          "plan_version": original["plan_version"]})
        self.assertEqual(web_folders.w_folder_rule(c, {**body, "action": "save", "expected_revision": 0,
                         "plan_version": current["plan_version"]})["applied"], 2)
        with c.read_connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM asset_entity WHERE asset_id=1 AND entity_id=?", (eid,)).fetchone())

    def test_scan_claiming_unindexed_file_during_move_restores_the_source(self):
        c = self.after
        root = {"location": "local", "ledger_root": "D:\\Movies"}
        source, target = ("new.mp4",), ("changed.mp4",)
        calls = []
        original = self.root / source[0]
        original.write_bytes(b"demo")

        def move(action, start, end, is_dir):
            calls.append((action, start, end))
            (self.root / start[0]).rename(self.root / end[0])
            if start == source:
                with c.write_transaction() as db:
                    db.execute("INSERT INTO asset(id,location,path,name,medium) VALUES(5,'local',?,'new.mp4','video')",
                               ("D:\\Movies\\new.mp4",))

        with self.assertRaises(UserOSError) as reason:
            web_file_browser._with_path_change(c, root, move, source, target, False, "rename")
        self.assertEqual(reason.exception.code, "api.fileBrowser.catalogRolledBack")
        self.assertEqual(calls, [("move", source, target), ("move", target, source)])
        self.assertEqual(original.read_bytes(), b"demo")
        self.assertFalse((self.root / target[0]).exists())

    def test_invalid_asset_and_parent_segments_are_rejected_before_mount_access(self):
        with patch.object(directory, "media_roots", return_value=[]), patch.object(directory.media_io, "_request") as io:
            for asset in ("unbound", str(2**63), "1" * 4500):
                with self.subTest(asset=asset[:12]), self.assertRaises(UserValueError):
                    directory.q_media_directory(self.after, {"asset": asset})
            io.assert_not_called()
        for path in ("../other", "/root", "dir\\child", "x:/other", ".PEACH-FILE-TRASH/hidden", "a\0b"):
            with self.subTest(path=path), self.assertRaises(UserValueError):
                directory.relative_parts(path)

    def test_generated_pages_match_natural_order_missing_values_filters_focus_and_totals(self):
        folder = self.root / "shelf"
        folder.mkdir()
        rng = random.Random(414910)
        metrics = {}
        for i in range(97):
            name = rng.choice(["Demo", "DEMO", "资料", "café", "199"]) + str(i) + rng.choice([".MP4", ".txt", ".mkv"])
            if i % 7 == 0:
                (folder / name).mkdir()
            else:
                (folder / name).write_bytes(b"t" * (i % 9))
                metrics[name] = (i / 2 if i % 5 else None, 640 + i % 3, 480)
        names = list(metrics)
        selected = [{}, {"type": ["MP4", "folder"]}, {"size": {"range": {"min": 3, "max": 7}}},
                    {"duration": {"range": {"max": 18}}}, {"resolution": {"exclude": ["none", "641×480"]}},
                    {"type": {"exclude": ["TXT"]}, "resolution": ["none"]}]
        queries = [(rng.randrange(120), rng.choice(["", rng.choice(names)]), rng.choice(sorted(nas_directories.DIRECTORY_SORTS)),
                    rng.choice([True, False]), rng.choice(["", "de", "资料"]), rng.randrange(1, 14), rng.choice(selected))
                   for _ in range(96)]

        def pages(_):
            return [nas_directories._ordered_page(folder, offset, focus, sort=sort, descending=desc, term=term,
                                                  limit=limit, metrics=metrics, selected=selection)
                    for offset, focus, sort, desc, term, limit, selection in queries]
        _, module = self.compare(pages)
        self.assertEqual(module.directory_page.call_count, 96)


    def test_generated_relative_paths_keep_the_same_boundaries(self):
        rng = random.Random(97400)
        atoms = ["", ".", "目录", "..", "\\", "AB", "x:", "/", "\x00", ".PeAcH-FiLE-Trash", "a.b", "%%", "Ｓ"]
        paths = ["/".join(rng.choices(atoms, k=rng.randrange(1, 7))) for _ in range(480)]

        def walk(_):
            result = []
            for path in paths:
                try:
                    result.append(directory.relative_parts(path))
                except UserValueError as error:
                    result.append(error.code)
            return result

        _, module = self.compare(walk)
        self.assertEqual(module.directory_parts.call_count, len(paths))

    def test_directory_move_trash_restore_preserves_projection_and_asset_identity(self):
        root = {"location": "local", "ledger_root": "D:\\Movies"}
        source, renamed, trash = ("A",), ("RENAMED",), (".peach-file-trash", "receipt", "RENAMED")

        def cycle(c):
            with c.write_transaction() as db:
                db.execute("UPDATE asset SET disposal='vanished',disposal_reason='missing' WHERE id=2")
            moves, states = [], []
            for action, start, end in [("rename", source, renamed), ("trash", renamed, trash), ("restore", trash, renamed)]:
                web_file_browser._with_path_change(c, root, lambda *args: moves.append(args), start, end, True, action,
                                                   {"2": ["vanished", "missing"]} if action == "restore" else None)
                with c.read_connection() as db:
                    states.append(list(map(tuple, db.execute(
                        "SELECT id,path,name,disposal,disposal_reason,creator FROM asset ORDER BY id"))))
            return moves, states

        (moves, states), module = self.compare(cycle)
        self.assertEqual(len(moves), 3)
        self.assertEqual(states[0], states[2])
        self.assertEqual(states[2][1][1:], ("D:\\Movies\\RENAMED\\set\\two.mp4", "two.mp4", "vanished", "missing", None))
        self.assertEqual(states[2][0][-1], "Personal")
        self.assertEqual(states[2][3][1], "D:\\Movies\\AB\\four.mp4")
        self.assertEqual([row[3] for row in states[1]], ["trash", "trash", "trash", None])
        self.assertEqual(module.directory_changes.call_count, 3)

    def test_trash_receipt_cannot_lose_changes_between_record_and_move(self):
        c = self.after
        root = {"id": "example", "location": "local", "ledger_root": "D:\\Movies", "name": "Demo"}
        real_save = web_file_browser._save
        calls = []

        def save(folder, identity, record):
            real_save(folder, identity, record)
            if not record["ready"]:
                with c.write_transaction() as db:
                    db.execute("UPDATE asset SET disposal='vanished',disposal_reason='missing' WHERE id=2")

        with patch.object(web_file_browser, "_save", save), self.assertRaises(UserValueError) as conflict:
            web_file_browser._trash(c, root, self.root, lambda *args: calls.append(args), ("A",), True)
        self.assertEqual(conflict.exception.code, "api.fileBrowser.changed")
        self.assertEqual([x for x in calls if x[0] == "move"], [])
        self.assertFalse(list(self.root.glob("*.json")))
        with c.read_connection() as db:
            self.assertEqual(db.execute("SELECT disposal FROM asset WHERE id=2").fetchone()[0], "vanished")

    def test_malformed_restore_status_fails_before_the_physical_operation(self):
        c = self.after
        root = {"location": "local", "ledger_root": "D:\\Movies"}
        move = Mock()
        with self.assertRaises(UserValueError):
            web_file_browser._with_path_change(c, root, move, ("A",), ("B",), True, "restore", {"1": ["trash"]})
        move.assert_not_called()


class FolderRuleBrowser(unittest.TestCase):
    @windows_ledger_roots
    def test_original_dialog_previews_and_applies_only_the_unowned_movie(self):
        import shutil
        from support.native_stream import playback_sample

        server, movie = playback_sample(self)
        other = movie.with_name('personal.mp4')
        shutil.copyfile(movie, other)
        with closing(sqlite3.connect(server.db)) as db:
            db.execute("INSERT INTO asset(location,path,name,medium,duration,size) VALUES('local',?,?,'video',12,?)",
                       (str(other), other.name, other.stat().st_size))
            write_owned_fields(db, [2], {"creator": "Personal"}, "user:manual")
            db.commit()
        server.visit("rules", released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            rules = json.loads(db.execute("SELECT settings_json FROM profile WHERE id=?", (folder_rules.DEFAULT_PROFILE_ID,)).fetchone()[0])["folderRules"]
            self.assertEqual(len(rules["rules"]), 1)
            source = folder_rules.source(rules["rules"][0])
            self.assertEqual(db.execute("SELECT id,creator,json_extract(field_owners,'$.creator') "
                                        "FROM asset ORDER BY id").fetchall(),
                             [(1, "Demo", source), (2, "Personal", "user:manual")])
            self.assertEqual(db.execute("SELECT asset_id FROM asset_entity WHERE source=?", (source,)).fetchall(), [(1,)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
