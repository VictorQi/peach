"""隔离的命令行与打包入口。配置、账本和后继任务都位于临时目录。"""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from peach import cli, native_stream, settings_file
from support.ledger import fresh_ledger
from support.native_stream import playback_module
from tests.test_cli import load_script


class CommandTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.db = fresh_ledger(self.root)
        self.config = settings_file.PeachConfig(self.root, self.root / "config.toml", present=True)
        self.enterContext(patch.object(settings_file, "active", return_value=self.config))
        self.enterContext(patch.object(cli, "SETTINGS_ERROR", None))

    def process(self, path=None):
        output = io.StringIO()
        with redirect_stdout(output):
            result = cli.main(["process", "configured", "--db", str(path or self.db)])
        return result, output.getvalue()

    def runs(self):
        with closing(sqlite3.connect(self.db)) as connection:
            return connection.execute("SELECT task_key,status FROM task_run ORDER BY id").fetchall()

    def test_processing_an_uninitialized_library_leaves_the_path_alone(self):
        self.enterContext(patch.object(native_stream, "extension", return_value=playback_module()))
        path = self.root / "missing.db"
        with patch("peach.library_processing.process_library", return_value={"status": "complete"}) as work:
            self.assertEqual(self.process(path)[0], 4)
            self.assertFalse(path.exists())
            path.touch()
            self.assertEqual(self.process(path)[0], 4)
            self.assertEqual(path.stat().st_size, 0)
        work.assert_not_called()

    def test_repeated_process_does_not_queue_a_second_scan(self):
        self.enterContext(patch.object(native_stream, "extension", return_value=playback_module()))
        calls = []

        def scan(*_args, **kwargs):
            calls.append(kwargs["location"])
            if len(calls) == 1:
                nested, text = self.process()
                self.assertEqual(nested, 0)
                self.assertTrue(text)
            return {"status": "complete"}

        with patch("peach.library_processing.process_library", side_effect=scan):
            self.assertEqual(self.process()[0], 0)
            self.assertEqual(calls, ["configured"])
            self.assertEqual(self.process()[0], 0)
        self.assertEqual(self.runs(), [("library-processing", "succeeded")] * 2)

    def test_cancellation_returns_130_without_queueing_declared_work(self):
        self.enterContext(patch.object(native_stream, "extension", return_value=playback_module()))
        stopped = {"status": "cancelled", "followups": [{"key": "alias:1", "task_key": "performer-alias"}]}
        with patch("peach.library_processing.process_library", return_value=stopped):
            self.assertEqual(self.process()[0], 130)
        with patch("peach.library_processing.process_library", side_effect=KeyboardInterrupt):
            self.assertEqual(self.process()[0], 130)
        self.assertEqual(self.runs(), [("library-processing", "cancelled")] * 2)

    def test_registered_commands_and_maintenance_receipts_match_in_both_modes(self):
        entry = load_script("build_app_entry")
        module = Mock(wraps=playback_module())
        results = []
        for implementation in (None, module):
            with patch.object(native_stream, "extension", return_value=implementation):
                for name in cli.subcommands() | {"-h", "--help"}:
                    self.assertTrue(entry.wants_cli(["peach", name]), name)
                self.assertFalse(entry.wants_cli(["peach"]))
                self.assertFalse(entry.wants_cli(["peach", "--tray"]))
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                    cli.main(["process", "--unknown-option"])
                self.assertEqual(raised.exception.code, 2)
                output = io.StringIO()
                db = fresh_ledger(self.root, name="second.db" if implementation else "first.db")
                with redirect_stdout(output):
                    code = cli.main(["migrate", "status", "--db", str(db)])
                    status = cli.main(["status", "--db", str(db), "--shared-db", str(self.root / "shared.db")])
                self.assertEqual((code, status), (0, 0))
                with patch("peach.library_processing.process_library", return_value={"status": "complete"}):
                    self.assertEqual(self.process(db)[0], 0)
                results.append(output.getvalue().replace(str(db), "ledger"))
        self.assertEqual(*results)
        self.assertTrue(module.cli_entry.called)
        self.assertTrue(module.cli_process.called)
        self.assertTrue(module.cli_outcome.called)
