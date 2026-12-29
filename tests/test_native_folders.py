"""同一组旧版、已升级和跨平台目录表单分别交给旧实现与 Rust。"""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from peach import media_configuration as form, media_identity as ids, media_libraries, native_stream, settings_file
from support.native_stream import playback_module


def sequence():
    values = iter(range(1, 1000))
    return lambda: UUID(int=next(values))


class FolderIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.cfg = replace(settings_file.load_config(environ={"PEACH_DATA_ROOT": str(root)}),
                           present=True, locations={"local": ("D:/A", "E:/B"), "115": ("R:/云资料",)},
                           library_names={"d:/A": "影片", "E:/B": "影片", "R:/云资料": "远端"},
                           media_costs={"D:/A": "free", "R:/云资料": "metered"},
                           library_icons={"e:/b": "star"})
        self.original = deepcopy(self.cfg)

    def compare(self, read):
        with patch.object(native_stream, "extension", return_value=None), patch.object(ids, "uuid4", sequence()):
            reference = read(deepcopy(self.cfg))
        module = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=module), patch.object(ids, "uuid4", sequence()):
            self.assertEqual(read(deepcopy(self.cfg)), reference)
        self.assertEqual(self.cfg, self.original)
        return reference, module

    def test_add_fourth_rename_move_remove_and_repeat_keep_identity_and_legacy_values(self):
        def read(config):
            base = ids.project(config)
            rows = form.rows(base, windows=True)
            for row in rows[:2]:
                row.update(library="已整理", library_policy="custom", library_color="mint",
                           library_stages="preview,probe,probe")
            rows.append(dict(location="local", path=r"S:\第四个", cost="free", library="影片", library_policy="local"))
            four = ids.configure_sources(base, rows, windows=True)
            repeated = ids.configure_sources(four, rows, windows=True)
            move = form.rows(four, windows=True)
            move[0].update(path="K:/重连", change_mode="relocate")
            moved = ids.configure_sources(four, move[::-1], windows=True)
            remaining = ids.configure_sources(moved, move[:1], windows=True)
            return [base, four, repeated, moved, remaining, settings_file.render(moved),
                    media_libraries.libraries(moved), ids.stages_by_root(moved)]

        (base, four, repeated, moved, remaining, _, libraries, stages), module = self.compare(read)
        self.assertEqual(len(base.storage_roots), 3)
        self.assertEqual(len(four.storage_roots), 4)
        self.assertEqual(repeated, four)
        self.assertEqual(set(four.storage_roots), set(moved.storage_roots))
        self.assertEqual(len(remaining.storage_roots), 1)
        self.assertEqual(next(iter(remaining.storage_roots)), next(iter(base.storage_roots)))
        self.assertEqual(stages[ids.path_key("D:/A")], {"probe", "preview"})
        self.assertEqual(stages[ids.path_key("S:/第四个")], {"probe", "preview"})
        self.assertEqual(len(libraries), 3)
        self.assertTrue(module.legacy_roots.called)
        self.assertTrue(module.configure_roots.called)
        self.assertTrue(module.project_roots.called)

    def test_generated_reorders_cross_location_and_posix_mounts_are_stable(self):
        rng = random.Random(806532)
        scenarios = []
        for n in range(120):
            paths = [f"{chr(65+i)}:/收藏/{rng.randrange(30)} 分组" for i in range(rng.randint(1, 12))]
            rng.shuffle(paths)
            win = n % 2 == 0
            rows = [dict(location=rng.choice(["local", "115"]), path=path if win else f"/media/Data-{i}",
                         root=path, library=f"组 {i%3}", cost=rng.choice(["free", "metered"]),
                         library_policy=rng.choice(["", "auto", "local", "custom"]))
                    for i, path in enumerate(paths)]
            scenarios.append((rows, win))

        def evaluate(config):
            out = []
            for rows, win in scenarios:
                empty = replace(config, locations={})
                with patch.object(ids, "uuid4", sequence()):
                    new = ids.configure_sources(empty, rows, windows=win)
                old = form.rows(new, windows=win)
                for row in old:
                    if win:
                        row["path"] = row["path"].replace("\\", "/").swapcase()
                    row.pop("root_id")
                changed = ids.configure_sources(new, old[::-1], windows=win)
                self.assertEqual(set(changed.storage_roots), set(new.storage_roots))
                out.append((new.storage_roots, changed.storage_roots, changed.locations,
                            changed.library_catalog, changed.mounts, changed.media_costs))
            return out
        _, module = self.compare(evaluate)
        self.assertEqual(module.configure_roots.call_count, 2 * len(scenarios))

    def test_invalid_metadata_ownership_and_relocation_return_original_errors(self):
        def reasons(config):
            base = ids.project(config)
            rows = form.rows(base, windows=True)
            outcomes = []
            for edits in ({"root_id": "unknown"}, {"location": "115"}, {"root": "Z:/other"},
                          {"path": "D:/moved"}, {"library_stages": "bogus", "library_policy": "custom"},
                          {"library_icon": "invalid"}, {"library_color": "ab1"}, {"library_policy": "bad"},
                          {"library": "broken\nname"}, {"library": "split"}, {"library_id": "wrong"},
                          {"cost": "x"}, {"change_mode": "relocate", "path": "D:/A/sub"}):
                adjusted = [dict(row) for row in rows]
                adjusted[0].update(edits)
                with self.assertRaises(ValueError) as caught:
                    ids.configure_sources(base, adjusted, windows=True)
                outcomes.append((type(caught.exception), getattr(caught.exception, "code", str(caught.exception))))
            with self.assertRaises(ValueError) as error:
                ids.configure_sources(base, [rows[0], rows[0]], windows=True)
            outcomes.append(error.exception.code)
            return outcomes
        errors, module = self.compare(reasons)
        self.assertIn("errors.mediaIdentity.rootDuplicate", errors)
        self.assertTrue(module.configure_roots.called)

    def test_same_host_and_normalized_share_cannot_be_mounted_twice(self):
        rows = [dict(location="local", root="Y:/online", path="smb://MEDIA:445/shared/%41"),
                dict(location="local", root="Z:/online", path="smb://media/shared/A")]
        for engine in (None, self.module):
            with patch.object(native_stream, "extension", return_value=engine):
                _, _, errors = form.validate(rows, windows=True)
                self.assertEqual(errors[1].code, "errors.mediaConfiguration.directoryOverlaps")
                with self.assertRaises(ValueError) as issue:
                    ids.configure_sources(self.cfg, rows, windows=True)
                self.assertEqual(issue.exception.code, "errors.mediaIdentity.mountOverlap")

    def test_same_mount_resolves_unchanged_after_canonicalizing_display_spelling(self):
        def save(config):
            rows = [dict(location="local", root="Y:/online", path="smb://MEDIA:445/shared/%41", cost="metered")]
            original = ids.configure_sources(config, rows, windows=True)
            saved = next(iter(original.storage_roots.values()))
            self.assertEqual(saved["mount"], "smb://media/shared/A")
            self.assertEqual(saved["transport"], "smb")
            return original
        _, module = self.compare(save)
        module.configure_roots.assert_called_once()
