"""用临时状态目录、进程替身与原设置页验证桌面生命周期。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from peach import automatic_updates, desktop_startup, native_stream, settings_file, tray
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_desktop, native_calls
from support.native_stream import playback_module, playback_sample


class DesktopTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = settings_file.load_config(
            project_root=self.root / "app", environ={"PEACH_DATA_ROOT": str(self.root / "data")})
        self.config.directory("state").mkdir(parents=True)

    @desktop_playback
    def test_original_maintenance_form_remembers_disabling_update_checks(self):
        from tests.test_native_follow_cycle import local_source_images

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_desktop) as requests:
            server.visit("desktop-updates")
        self.assertFalse(requests)
        self.assertIn("desktop_settings", native_calls(server.data))

    def test_login_and_desktop_shortcuts_keep_separate_launch_flags(self):
        program = self.root / "tray.exe"
        program.touch()
        for module in (None, playback_module()):
            with patch.object(native_stream, "extension", return_value=module), patch.object(
                    desktop_startup.distribution, "desktop_host", return_value=True), patch.object(
                    desktop_startup.sys, "platform", "win32"), patch.object(
                    desktop_startup, "target", return_value=(program, [], self.root)), patch.object(
                    desktop_startup, "desktop_entry", return_value=(self.root / "icon", {})), patch.object(
                    desktop_startup, "windows_entry", return_value=(self.root / "login", {})), patch.object(
                    desktop_startup, "shortcut") as shortcut:
                desktop_startup.save(self.config, enabled=True, silent=True, desktop=True)
                desktop_startup.save(self.config, enabled=False, silent=False, desktop=True)
                self.assertEqual([(call.args[0], call.kwargs["arguments"]) for call in shortcut.call_args_list],
                                 [("write", "--show"), ("write", "--silent"),
                                  ("write", "--show"), ("remove", "--show")])

    def test_single_instance_and_exit_leave_the_external_service_alone(self):
        path = self.root / "tray.lock"
        first = tray.SingleInstance(path)
        first.acquire()
        try:
            with self.assertRaises(tray.AlreadyRunning):
                tray.SingleInstance(path).acquire()
        finally:
            first.close()
        second = tray.SingleInstance(path)
        second.acquire()
        second.close()
        spec = tray.ServiceSpec("http", "http://127.0.0.1/healthz", ("peach", "serve"), True)
        for module in (None, playback_module()):
            popen = Mock()
            popen.return_value.poll.return_value = None
            manager = tray.ServiceManager((spec,), log_dir=self.root, popen=popen)
            with patch.object(native_stream, "extension", return_value=module), patch.object(
                    tray, "create_kill_on_close_job"), patch.object(tray, "assign_to_job"), patch.object(
                    manager, "healthy", side_effect=[True, False]) as healthy:
                manager.start_missing()
                popen.assert_not_called()
                manager.start_missing()
                manager.start_missing()
                manager.stop_owned(exiting=True)
                manager.start_missing()
                self.assertEqual(healthy.call_count, 2)
                popen.assert_called_once()
                popen.return_value.terminate.assert_called_once()
                popen.return_value.wait.assert_called_once()

    def test_setup_can_retry_after_starting_regular_services_fails(self):
        manager = Mock()
        manager.start_missing.side_effect = [OSError("busy"), None]
        gate = tray.SetupGate(manager, self.config, waiting=True, load=lambda: self.config)
        with patch.object(tray, "needs_setup", return_value=False), patch.object(
                tray, "configured_service_specs", return_value=()), patch.object(
                tray, "normal_url", return_value="http://localhost/"), patch.object(gate, "start_first_scan") as scan:
            with self.assertRaises(OSError):
                gate.poll()
            self.assertTrue(gate.waiting)
            scan.assert_not_called()
            self.assertTrue(gate.poll())
            self.assertFalse(gate.poll())
            scan.assert_called_once_with(self.config)

    def test_stopping_during_an_update_check_prevents_download_and_a_second_check(self):
        updates = automatic_updates.AutomaticUpdates(self.root, available=True)

        def stop_during_check():
            updates.stop()
            return {"state": "available", "latest_version": "v2"}

        with patch.object(automatic_updates.distribution, "in_app_update", return_value=True), patch.object(
                automatic_updates.release_updates, "check", side_effect=stop_during_check) as check, patch.object(
                automatic_updates.standalone_update, "public", return_value={"state": "idle"}), patch.object(
                automatic_updates.standalone_update, "ensure_space"), patch.object(
                automatic_updates.standalone_update, "start") as download:
            updates.save({"mode": "download", "interval_hours": 6})
            updates.tick()
            download.assert_not_called()
            self.assertIsNone(updates.tick())
            restarted = automatic_updates.AutomaticUpdates(self.root, available=True)
            self.assertGreater(restarted.tick(), 0)
            check.assert_called_once()

    def test_crash_backoff_remains_bounded_after_a_long_outage(self):
        manager = tray.ServiceManager((), log_dir=self.root)
        manager._crash_backoff["http"] = (1100, 0, None)
        with patch.object(tray.time, "monotonic", return_value=1):
            self.assertTrue(manager._defer_crashed("http", object(), 1))
        self.assertEqual(manager._crash_backoff["http"][1], 1 + tray.RESTART_BACKOFF_MAX)
