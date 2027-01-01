"""在独立账本上核对迁移、备份和中断恢复。"""
from contextlib import closing
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from peach import cli, ledger_backups as backups, migrations, native_stream, routes_configuration, settings_file
from peach.routes_auth import require_auth
from peach.task_runs import TaskRunStore
from support.conditions import desktop_playback
from support.ledger import MIGRATIONS_DIR, fresh_ledger
from support.native_release import catalog_server, install_backups, native_calls
from support.native_stream import playback_module, playback_sample
from tests.test_ledger_backups import note, notes, task_row

URL = "/api/configuration/ledger-backups"


class BackupSafetyTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.live = fresh_ledger(self.root)
        note(self.live, "old")

    def test_history_failure_leaves_current_data_and_running_tasks_in_place(self):
        backup = backups.create(self.live)
        note(self.live, "current")
        task_row(self.live, "ledger-restore", "running")
        with patch.object(backups, "_carry_operational", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                backups.restore(self.live, backup, migrations_dir=MIGRATIONS_DIR)
        self.assertEqual(notes(self.live), ["old", "current"])
        self.assertFalse((self.root / backups.MARKER_NAME).exists())
        self.assertFalse((self.root / backups.STAGING_NAME).exists())
        self.assertEqual(notes(backup), ["old"])

    def test_unrelated_or_empty_database_never_replaces_a_ledger(self):
        other = self.root / "ledger.pre-manual-1.db"
        other.touch()
        for i in range(2):
            with self.subTest(i=i), self.assertRaises(backups.BackupRejected):
                backups.restore(self.live, other, migrations_dir=MIGRATIONS_DIR)
            note(other, "unrelated")
        self.assertEqual(notes(self.live), ["old"])
        self.assertEqual(backups.list_backups(self.root), [other])

    def test_unresolved_recovery_cannot_create_an_empty_ledger_on_retry(self):
        marker = self.root / backups.MARKER_NAME
        marker.write_text("{}", encoding="utf8")
        self.live.unlink()
        args = SimpleNamespace(db=self.live, action="upgrade", yes=True)
        with patch.object(cli, "_require_readable_settings"), patch("sys.stdout", new=io.StringIO()):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    cli._migrate(args)
                self.assertFalse(self.live.exists())
                self.assertTrue(marker.exists())
        self.assertEqual(backups.read_result(self.live)["outcome"], "unresolved")

    def test_broken_staged_references_fall_back_to_the_readable_snapshot(self):
        saved = self.root / "ledger.pre-restore-1.db"
        shutil.copyfile(self.live, saved)
        staged = self.root / backups.STAGING_NAME
        self.live.rename(staged)
        with closing(sqlite3.connect(staged)) as db:
            db.executescript("PRAGMA foreign_keys=OFF; CREATE TABLE broken(a REFERENCES asset(id));"
                             "INSERT INTO broken VALUES(101);")
        (self.root / backups.MARKER_NAME).write_text(json.dumps({"saved": str(saved)}), encoding="utf8")
        self.assertEqual(backups.recover(self.live)["outcome"], "rolled-back")
        self.assertEqual(backups.integrity(self.live, foreign_keys=True), "ok")
        self.assertEqual(notes(self.live), ["old"])

    def test_interrupted_copy_does_not_publish_a_partial_migration_backup(self):
        target = self.root / "ledger.pre-migrate-1.db"
        with self.assertRaises(OSError):
            migrations.sqlite_backup(self.live, target, pages=1, progress=Mock(side_effect=OSError("disk full")))
        self.assertFalse(target.exists())
        self.assertEqual(notes(self.live), ["old"])

    def test_read_only_destination_leaves_the_source_and_existing_backup_untouched(self):
        target = backups.create(self.live)
        note(self.live, "current")
        with self.assertRaises(FileExistsError):
            migrations.sqlite_backup(self.live, target)
        with patch.object(backups, "_copy", side_effect=PermissionError("read only")), self.assertRaises(PermissionError):
            backups.create(self.live)
        self.assertEqual(notes(target), ["old"])
        self.assertEqual(notes(self.live), ["old", "current"])
        self.assertEqual(backups.list_backups(self.root), [target])


class NativeBackupTests(TestCase):
    def exercise(self, module):
        with tempfile.TemporaryDirectory() as folder, patch.object(native_stream, "extension", return_value=module):
            root = Path(folder).resolve()
            (root / "database").mkdir()
            (root / "config.toml").write_text("", encoding="utf8")
            live = fresh_ledger(root / "database")
            note(live, "before")
            config = settings_file.load_config(environ={settings_file.DATA_ROOT_ENV: str(root)})
            manager = backups.LedgerBackups(config, runs=TaskRunStore(live), migrations_dir=MIGRATIONS_DIR)
            app = FastAPI()
            app.include_router(routes_configuration.router)
            app.dependency_overrides[require_auth] = lambda: None
            app.state.ledger_backups = manager
            seen = []

            def check(response, expected=200):
                self.assertEqual(response.status_code, expected, response.text)
                seen.append((expected, response.headers["content-type"], sorted(response.json())))
                return response.json()

            def finish(job):
                job.thread.join(30)
                self.assertFalse(job.thread.is_alive())
                self.assertEqual(job.snapshot()["status"], "complete", job.snapshot())

            with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 123)) as client, \
                    patch.object(settings_file, "load_config", return_value=config):
                self.assertEqual(check(client.get(URL))["backups"], [])
                check(client.post(URL + "/backup", headers={"origin": "https://other.invalid"}), 403)
                check(client.post(URL + "/restore", json={"confirm": 1}), 400)
                for name in ("../ledger.pre-a.db", "ledger.pre-x\\y.db", "ledger.pre-x:y.db", "ledger.pre-gone.db"):
                    check(client.post(URL + "/restore", json={"id": "database/" + name, "confirm": True}), 409)
                check(client.post(URL + "/backup"))
                finish(manager.backup_job)
                entry, = check(client.get(URL))["backups"]
                self.assertIsInstance(entry["modified_at"], float)
                self.assertGreater(entry["bytes"], 0)
                note(live, "after")
                check(client.post(URL + "/restore", json={"id": entry["id"], "confirm": True}))
                finish(manager.restore_job)
                snapshot = check(client.get(URL))
                seen.append([(item["purpose_code"], item["source"]) for item in snapshot["backups"]])
                self.assertEqual(notes(live), ["before"])
                self.assertEqual(notes(live.parent / snapshot["restore"]["saved"]), ["before", "after"])
                with closing(sqlite3.connect(live)) as db:
                    rows = db.execute("SELECT task_key, status FROM task_run ORDER BY id").fetchall()
                    self.assertEqual(rows, [("ledger-backup", "succeeded"), ("ledger-restore", "succeeded")])
                    seen.append(rows)
            (live.parent / backups.MARKER_NAME).write_text("{}", encoding="utf8")
            self.assertEqual(backups.recover(live)["outcome"], "kept")
            self.assertIsNone(backups.recover(live))
            return seen

    def test_routes_keep_the_original_response_and_restore_history(self):
        baseline = self.exercise(None)
        module = Mock(wraps=playback_module())
        self.assertEqual(self.exercise(module), baseline)
        for name in ("backup_plan", "backup_retention", "backup_history", "backup_name", "backup_recovery"):
            self.assertTrue(getattr(module, name).called, name)

    @desktop_playback
    def test_settings_can_cancel_confirmation_then_restore_and_keep_both_jobs(self):
        from tests.test_native_follow_cycle import local_source_images
        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_backups) as requests:
            server.visit("ledger-backup")
        self.assertFalse(requests)
        self.assertGreaterEqual(set(native_calls(server.data)), {
            "backup_plan", "backup_retention", "backup_history", "backup_name",
        })
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            jobs = db.execute("SELECT task_key, status FROM task_run WHERE task_key IN "
                              "('ledger-backup','ledger-restore') ORDER BY id").fetchall()
            self.assertEqual(jobs, [("ledger-backup", "succeeded"), ("ledger-restore", "succeeded")])
