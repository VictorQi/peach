"""从设置页保存目录的提交边界。在隔离配置上验证失败、补交及旧表单。"""
from dataclasses import replace
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from peach import media_configuration, media_imports, onboarding, routes_configuration, settings_file
from support.conditions import without_capacity_reserve


class SaveFolders(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, PEACH_DATA_ROOT=str(self.root)))
        self.enterContext(without_capacity_reserve())
        settings_file.reset_cache()
        self.addCleanup(settings_file.reset_cache)
        config = replace(settings_file.load_config(), present=True)
        for name in ("First", "Second", "Third"):
            folder = self.root / name
            folder.mkdir()
            config, _ = media_imports.prepare(config, str(folder))
        settings_file.write(config)
        self.config = config = settings_file.load_config()
        self.original = config.path.read_bytes()
        self.scan = onboarding.scan_request_path(config)
        self.reload = config.directory("state") / onboarding.RELOAD_NAME
        self.scan.parent.mkdir(parents=True, exist_ok=True)
        self.sources = media_configuration.rows(config, windows=os.name == "nt")
        self.fourth = self.root / "Fourth"
        self.fourth.mkdir()
        self.sources.append(dict(location="local", path=str(self.fourth), cost="free", library_policy="local"))
        self.body = dict(revision=routes_configuration.revision(config), media_sources=self.sources,
                         port=config.server.port, scan_now=True)
        app = FastAPI()
        app.include_router(routes_configuration.router)
        app.state.settings = SimpleNamespace(token="test", access_path=self.root / "access.json",
                                             db_path=config.directory("database") / "ledger.db", mdns_name="peach")
        self.enterContext(patch.object(routes_configuration, "managed_configuration", return_value=True))
        self.client = self.enterContext(TestClient(app, client=("127.0.0.1", 51515), base_url="http://127.0.0.1"))
        self.client.headers["X-Token"] = "test"

    def save(self):
        return self.client.post("/api/configuration", json=self.body)

    def assert_original(self):
        self.assertEqual(self.config.path.read_bytes(), self.original)
        self.assertEqual(settings_file.load_config().storage_roots, self.config.storage_roots)
        self.assertFalse(self.config.path.with_suffix(".pending.toml").exists())
        self.assertFalse(list(self.root.rglob("*.tmp*")))
        self.assertFalse((self.config.directory("database") / "ledger.db").exists())

    def assert_retry_once(self):
        result = self.save()
        self.assertEqual(result.status_code, 200, result.text)
        saved = settings_file.load_config()
        self.assertEqual(len(saved.storage_roots), 4)
        for key, value in self.config.storage_roots.items():
            self.assertEqual(saved.storage_roots[key], value)
        self.assertEqual(self.config.path.with_suffix(".previous.toml").read_bytes(), self.original)
        self.assertEqual(self.reload.read_text(encoding="utf-8"), "reload")
        self.assertEqual(onboarding.take_first_scan_request(saved), "configured")
        self.assertIsNone(onboarding.take_first_scan_request(saved))
        self.assertEqual(self.save().status_code, 409)
        self.assertIsNone(onboarding.take_first_scan_request(saved))

    def test_unwritable_scan_marker_leaves_three_roots_and_no_reload(self):
        self.scan.mkdir()
        self.assertEqual(self.save().status_code, 500)
        self.assert_original()
        self.assertFalse(self.reload.exists())
        self.scan.rmdir()
        self.assert_retry_once()

    def test_reload_failure_keeps_a_previous_scan_request_and_all_identities(self):
        self.reload.mkdir()
        self.scan.write_text("local", encoding="utf-8")
        self.assertEqual(self.save().status_code, 500)
        self.assert_original()
        self.assertEqual(self.scan.read_text(encoding="utf-8"), "local")
        self.reload.rmdir()
        self.assert_retry_once()

    def test_replace_failure_cleans_staging_and_does_not_publish_a_request(self):
        replace_file = os.replace

        def fail(source, dest):
            if Path(dest) == self.config.path:
                raise OSError("synthetic failed publish")
            return replace_file(source, dest)

        with patch.object(routes_configuration.os, "replace", side_effect=fail):
            self.assertEqual(self.save().status_code, 500)
        self.assert_original()
        self.assertFalse(self.scan.exists())
        self.assertFalse(self.reload.exists())
        self.assert_retry_once()

    def test_stale_and_overlapping_edits_never_reach_the_writer(self):
        with patch.object(settings_file, "render", side_effect=AssertionError("unexpected render")):
            self.body["revision"] = "old"
            self.assertEqual(self.save().status_code, 409)
            self.body["revision"] = routes_configuration.revision(self.config)
            self.sources[-1]["path"] = str(self.root / "First" / "child")
            self.assertEqual(self.save().status_code, 400)
            self.client.headers.pop("X-Token")
            self.assertEqual(self.save().status_code, 401)
        self.assert_original()
        self.assertFalse(self.scan.exists())
        self.assertFalse(self.reload.exists())

    def test_failed_reload_publish_restores_previous_request_and_list(self):
        self.scan.write_text("local", encoding="utf-8")
        replace_file = os.replace

        def fail(source, dest):
            if Path(dest) == self.reload:
                raise OSError("reload publish")
            return replace_file(source, dest)

        with patch.object(routes_configuration.os, "replace", side_effect=fail):
            self.assertEqual(self.save().status_code, 500)
        self.assert_original()
        self.assertEqual(self.scan.read_text(encoding="utf-8"), "local")
        self.assertFalse(self.reload.exists())
        self.assert_retry_once()

    def test_manual_change_during_validation_is_not_overwritten(self):
        render = settings_file.render
        external = self.original + b"\n# external edit\n"

        def change(config):
            rendered = render(config)
            config.path.write_bytes(external)
            return rendered

        with patch.object(settings_file, "render", side_effect=change):
            self.assertEqual(self.save().status_code, 409)
        self.assertEqual(self.config.path.read_bytes(), external)
        self.assertFalse(self.scan.exists())
        self.assertFalse(self.reload.exists())
        self.assertFalse(list(self.root.rglob("*.tmp*")))

    def test_supervisor_cannot_consume_the_request_until_the_reload_is_published(self):
        from concurrent.futures import ThreadPoolExecutor

        replace_file = os.replace
        observations = []

        def intercept(source, dest):
            if Path(dest) == self.reload:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    observations.append(pool.submit(onboarding.take_first_scan_request, self.config).result(5))
            return replace_file(source, dest)

        with patch.object(routes_configuration.os, "replace", side_effect=intercept):
            self.assertEqual(self.save().status_code, 200)
        self.assertEqual(observations, [None])
        self.assertEqual(onboarding.take_first_scan_request(self.config), "configured")
        self.assertIsNone(onboarding.take_first_scan_request(self.config))
