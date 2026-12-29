"""目录整理的计划、改名、提交与逆向恢复共用同一份身份凭据。"""
from contextlib import closing
from pathlib import Path
import json
import random
import sqlite3
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, organize, organize_templates as names, web_organize as web
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module
import test_organize as old


class Organize(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)
        self.enterContext(patch.object(native_stream, "extension", return_value=self.spy))

    def fixture(self, kind):
        case = kind()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def media(self):
        case = self.fixture(old.ApplyTests)
        source = case._file("incoming/original.mp4")
        old._seed(case.db_path, [dict(id=1, path=r"R:\media\incoming\original.mp4",
                                      name=source.name, code="ABC-123")])
        plan = old._plan(case.db_path, file_template="{code}")
        db = self.enterContext(closing(sqlite3.connect(case.db_path)))
        return case, source, source.with_name("ABC-123.mp4"), plan, db

    def test_replacement_at_the_new_name_is_not_rolled_back_as_the_original(self):
        case, source, target, plan, db = self.media()
        result = case._apply(plan)
        self.assertEqual(result["moved"], 1)
        original = target.rename(target.with_suffix(".kept"))
        target.write_text("replacement", encoding="utf-8")
        rollback = organize.rollback_batch(db, result["log_path"])
        self.assertEqual((rollback["restored"], rollback["failed"]), (0, 1))
        self.assertFalse(source.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "replacement")
        self.assertTrue(Path(result["log_path"]).exists())
        target.unlink()
        original.rename(target)
        self.assertEqual(organize.rollback_batch(db, result["log_path"])["restored"], 1)
        self.assertEqual(source.read_bytes(), b"x")

    def test_a_manual_disposal_between_rename_and_commit_reverses_only_the_file(self):
        case, source, target, plan, db = self.media()
        update = organize._update_row

        def dispose(*args):
            with closing(sqlite3.connect(case.db_path)) as writer, writer:
                writer.execute("UPDATE asset SET disposal='trash',disposal_reason='manual' WHERE id=1")
            return update(*args)

        with patch.object(organize, "_update_row", side_effect=dispose):
            result = case._apply(plan)
        self.assertEqual((result["moved"], result["failed"]), (0, 1))
        self.assertTrue(source.exists())
        self.assertFalse(target.exists())
        self.assertEqual(tuple(db.execute("SELECT path,disposal FROM asset").fetchone()),
                         (plan["rows"][0]["current_path"], "trash"))

    def test_changed_target_resuming_after_commit_does_not_complete_an_old_intent(self):
        case, source, target, plan, db = self.media()
        journal = organize.batch_log_dir(case.holder) / "organize-resume.json"
        write = organize.atomic_write_text

        def stop_when_committed(path, content):
            if json.loads(content)["entries"]:
                raise InterruptedError("simulated power loss")
            return write(path, content)

        def run():
            return organize.apply_plan(db, plan["rows"], generated_root=case.holder, stamp="resume")

        with patch.object(organize, "atomic_write_text", side_effect=stop_when_committed), self.assertRaises(InterruptedError):
            run()
        self.assertIn("1", json.loads(journal.read_text(encoding="utf-8"))["pending"])
        target.write_text("different movie", encoding="utf-8")
        result = run()
        self.assertEqual((result["moved"], result["failed"]), (0, 1))
        self.assertFalse(source.exists())
        self.assertIn("1", json.loads(journal.read_text(encoding="utf-8"))["pending"])

    def test_stale_preview_cannot_apply_to_a_different_movie_at_the_same_count(self):
        case = self.fixture(old.EndpointTests)
        request = {"location": "local", "file_template": "{number}"}
        preview = web.w_organize_preview(case.contract, request)
        with closing(sqlite3.connect(case.db_path)) as db, db:
            db.execute("UPDATE asset SET code='XYZ-987' WHERE id=1")
        refreshed = web.w_organize_preview(case.contract, request)
        self.assertEqual(preview["counts"], refreshed["counts"])
        with patch.object(case.contract.organize_job, "start", return_value={}) as start:
            with self.assertRaises(organize.OrganizeError):
                web.w_organize_apply(case.contract, {**request, "confirm": True, "token": preview.get("token")})
            start.assert_not_called()
            web.w_organize_apply(case.contract, {**request, "confirm": True, "token": refreshed["token"]})
            self.assertEqual(start.call_args.kwargs["recovery"]["token"], refreshed["token"])

    def test_rollback_keeps_the_batch_the_user_confirmed(self):
        case = self.fixture(old.EndpointTests)
        logs = organize.batch_log_dir(case.contract.candidate_root)
        logs.mkdir(parents=True, exist_ok=True)
        for stamp in ("first", "second"):
            (logs / f"organize-{stamp}.json").write_text('{"entries":[]}', encoding="utf-8")
        with patch.object(case.contract.organize_job, "start", return_value={}) as start:
            with self.assertRaises(organize.OrganizeError):
                web.w_organize_rollback(case.contract, {"confirm": True, "batch": "organize-first.json"})
            start.assert_not_called()
            web.w_organize_rollback(case.contract, {"confirm": True, "batch": "organize-second.json"})
            self.assertEqual(start.call_args.kwargs["recovery"]["batch"], "organize-second.json")

    def test_edited_plan_cannot_escape_the_configured_root(self):
        case, source, target, plan, db = self.media()
        plan["rows"][0]["target_path"] = r"R:\media\..\outside.mp4"
        with patch.object(organize, "location_roots", return_value=old.DECLARED):
            result = case._apply(plan)
        self.assertEqual((result["moved"], result["failed"]), (0, 1))
        self.assertTrue(source.exists())
        self.assertFalse((case.holder / "outside.mp4").exists())
        self.assertFalse(target.exists())

    def test_replacement_before_the_worker_renames_is_left_at_source(self):
        case, source, target, plan, db = self.media()
        relocate = organize._relocate
        def replace(*args, **kwargs):
            source.write_text("replacement", encoding="utf-8")
            return relocate(*args, **kwargs)

        with patch.object(organize, "_relocate", side_effect=replace):
            result = case._apply(plan)
        self.assertEqual((result["moved"], result["failed"]), (0, 1))
        self.assertFalse(target.exists())
        self.assertEqual(source.read_bytes(), b"replacement")

    def test_rollback_instead_of_resuming_after_rename_restores_the_only_copy(self):
        case, source, target, plan, db = self.media()
        journal = organize.batch_log_dir(case.holder) / "organize-break.json"
        with patch.object(organize, "_update_row", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            organize.apply_plan(db, plan["rows"], generated_root=case.holder, stamp="break")
        self.assertTrue(target.exists())
        result = organize.rollback_batch(db, journal)
        self.assertEqual((result["restored"], result["failed"]), (1, 0))
        self.assertEqual(source.read_bytes(), b"x")
        self.assertFalse(target.exists())
        self.assertFalse(journal.exists())
        self.assertEqual(db.execute("SELECT path FROM asset").fetchone()[0], plan["rows"][0]["current_path"])

    def test_double_entry_in_a_saved_plan_creates_only_one_reversible_receipt(self):
        case, source, target, plan, db = self.media()
        result = organize.apply_plan(db, plan["rows"] * 2, generated_root=case.holder, stamp="repeat")
        self.assertEqual((result["moved"], result["failed"]), (1, 0))
        self.assertEqual(organize.rollback_batch(db, result["log_path"])["restored"], 1)
        self.assertEqual(source.read_bytes(), b"x")
        self.assertFalse(target.exists())

    def test_ordered_conflicts_templates_and_optional_fields_match_the_reference(self):
        rng = random.Random(44182)
        rows = [dict(id=i, path=fr"R:\media\old\{i}☆.mp4", name=f"{i}☆.mp4",
                     code=rng.choice(["ABC-001", "DDD-003", "", f"XYZ-{i:03d}"]),
                     title=rng.choice(["CON", "Hello / Movie", "中文＊", "", "A" * 300]),
                     studio=rng.choice(["演示", "", "Test"]), width=1080, height=1920)
                for i in range(1, 65)]
        databases = [self.fixture(old.PlanTests).db_path for _ in range(2)]
        for db in databases:
            old._seed(db, rows)
        for file in ("", "{number}", "{code}[ {title}]", "{{{title}}}[[{definition}]]", "{title}[ CD{cd}]"):
            for directory in ("", "{studio}/{code}", "{title}", "[{year}]{code}"):
                templates = dict(file_template=file, dir_template=directory)
                with patch.object(native_stream, "extension", return_value=None):
                    expected = old._plan(databases[0], **templates)
                self.assertEqual(old._plan(databases[1], **templates), expected)
        self.assertGreaterEqual(self.spy.organize_plan.call_count, 20)
        self.assertTrue(self.spy.organize_template.called)

    def test_generated_template_sequences_preserve_required_fields_and_errors(self):
        rng = random.Random(44181)
        fields = {"code": "A-001", "title": "C:/Title", "studio": "CON", "cd": "3"}
        atoms = ["", "X", "{code}", "{number}", "{title}", "{cd}", "{actors}", "{oops}", "{{", "}}", "[", "]",
                 "[{series}]", "[A {studio}]", "{", "/", "..", " ", "❤", "：", "\\", "／", "〆"]

        def render(value, directory):
            try:
                return names.render(value, fields, directory=directory)
            except names.TemplateError as error:
                return str(error)

        for _ in range(1024):
            value = "".join(rng.choices(atoms, k=rng.randrange(1, 14)))
            directory = rng.choice([True, False])
            with patch.object(native_stream, "extension", return_value=None):
                expected = render(value, directory)
            self.assertEqual(render(value, directory), expected, value)
        self.assertTrue(self.spy.organize_template.called)


class OrganizePage(unittest.TestCase):
    @windows_ledger_roots
    def test_preview_apply_restart_rollback_preserves_movie_and_ledger_identity(self):
        import hashlib
        from support.native_stream import playback_sample
        server, movie = playback_sample(self)
        target = movie.with_name("Demo-480p.mp4")
        digest = hashlib.sha256(movie.read_bytes()).digest()
        with closing(sqlite3.connect(server.db)) as db, db:
            db.execute("UPDATE asset SET rating=4, feedback='like' WHERE id=1")
        for action, existing, absent in [("apply", target, movie), ("rollback", movie, target)]:
            server.visit("organize-" + action, released=existing)
            self.assertFalse(absent.exists())
            self.assertEqual(hashlib.sha256(existing.read_bytes()).digest(), digest)
            with closing(sqlite3.connect(server.db)) as db:
                self.assertEqual(db.execute("SELECT id,path,name,rating FROM asset").fetchall(),
                                 [(1, str(existing), existing.name, 4)])
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            logs = list(server.data.rglob("organize-batches/organize-*.json"))
            if action == "apply":
                self.assertEqual(len(logs), 1)
                receipt = json.loads(logs[0].read_text(encoding="utf-8"))
                self.assertEqual([entry["asset_id"] for entry in receipt["entries"]], [1])
                self.assertTrue(receipt["entries"][0]["identity"])
                self.assertFalse(receipt["pending"])
            else:
                self.assertFalse(logs)
        self.assertGreaterEqual(len(list(server.data.rglob("ledger.pre-organize-*.db"))), 2)
