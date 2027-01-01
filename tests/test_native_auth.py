"""在本机临时配置里核对首次设置、登录及撤销后的可见状态。"""
from collections import OrderedDict
from contextlib import ExitStack
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from peach import access, library_sharing, native_stream, routes_auth, routes_configuration, routes_pages
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_access, native_calls
from support.native_stream import playback_module, playback_sample
from tests.test_onboarding import _SetupHttpCase

LOCAL = "http://127.0.0.1"
DEVICES = "/api/configuration/access/sessions"


class AccessContractTests(TestCase):
    def exercise(self, module):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
            path = root / "access.json"
            stack.enter_context(patch.object(native_stream, "extension", return_value=module))
            app = FastAPI()
            app.include_router(routes_auth.router)
            app.include_router(routes_configuration.router)
            app.state.settings = SimpleNamespace(configured=True, access_path=path, token="local-test", mdns_name="peach")
            policy = access.save(path, "local-sample")
            seen = []

            def check(response, status):
                self.assertEqual(response.status_code, status)
                seen.append((status, response.headers.get("cache-control"), response.headers.get("content-type")))
                return response

            def device():
                client = stack.enter_context(TestClient(app, base_url=LOCAL, client=("127.0.0.1", 5100),
                                                        headers={"Origin": LOCAL}, follow_redirects=False))
                check(client.get(DEVICES), 401)
                check(client.get("/login"), 200)
                check(client.post("/login", data={"token": "local-sample", "days": "0"}), 303)
                return client

            with patch.object(routes_auth, "_ATTEMPTS", OrderedDict()):
                first, other = device(), device()
                rows = check(first.get(DEVICES), 200).json()["sessions"]
                self.assertEqual([row["current"] for row in rows], [True, False])
                self.assertEqual(check(other.get(DEVICES), 200).json()["sessions"][0]["id"], rows[1]["id"])
                request = {"revision": policy["revision"], "id": rows[1]["id"]}
                check(first.post(DEVICES + "/revoke", json={**request, "id": ""}), 400)
                check(other.get(DEVICES), 200)
                check(first.post(DEVICES + "/revoke", json={**request, "revision": "previous"}), 409)
                result = check(first.post(DEVICES + "/revoke", json=request), 200).json()
                self.assertEqual(result["removed"], 1)
                check(first.post(DEVICES + "/revoke", json=request), 404)
                check(other.get(DEVICES), 401)
                self.assertEqual(len(check(first.get(DEVICES), 200).json()["sessions"]), 1)
                self.assertEqual(len(access.Sessions(access.sessions_path(path)).rows(policy["revision"])), 1)
                return seen

    def test_selecting_a_device_only_revokes_the_confirmed_login(self):
        baseline = self.exercise(None)
        module = Mock(wraps=playback_module())
        self.assertEqual(self.exercise(module), baseline)
        for name in ("access_login", "access_sessions", "access_revoke", "access_session"):
            self.assertTrue(getattr(module, name).called, name)

    def test_existing_sharing_choices_never_grant_consent_during_setup(self):
        module = Mock(wraps=playback_module())
        for implementation in (None, module):
            with patch.object(native_stream, "extension", return_value=implementation):
                for value, existing, fresh in (
                    ({"schema": 6}, True, False), ({"consent_schema": 5}, True, True),
                    ({"consent_schema": None, "schema": 5}, False, False),
                    ({"consent_schema": 6}, False, False), ({"consent_schema": True}, False, False),
                ):
                    self.assertEqual(library_sharing.valid_consent_version(value), existing)
                    body = {"library_sharing": dict(value, consent=True)}
                    self.assertEqual(routes_pages._setup_library_sharing_choice(body, {}), fresh)
                self.assertFalse(routes_pages._setup_library_sharing_choice({}, {}))
        self.assertTrue(module.access_consent.called)

    @desktop_playback
    def test_revoking_a_login_in_settings_leaves_the_original_browser_active(self):
        from tests.test_native_follow_cycle import local_source_images
        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_access) as requests:
            server.visit("device-access")
        self.assertFalse(requests)
        self.assertGreaterEqual(set(native_calls(server.data)), {
            "access_login", "access_lifetime", "access_session", "access_sessions", "access_revoke", "access_tutorial",
        })


class FirstSetupTests(_SetupHttpCase):
    def test_setup_guard_applies_before_loading_or_saving_any_choices(self):
        module = Mock(wraps=playback_module())
        for implementation in (None, module):
            with patch.object(native_stream, "extension", return_value=implementation):
                for method, path in (("GET", "/api/setup/questions"), ("GET", "/api/setup/mount-dependencies"),
                                     ("POST", "/api/setup"), ("POST", "/api/setup/restore")):
                    self.assertEqual(self._send(method, path, configured=True).status_code, 404)
                    self.assertEqual(self._send(method, path, client=("192.0.2.1", 7000)).status_code, 403)
                self.assertEqual(self._get("/api/setup/questions").status_code, 200)
                self.assertFalse((self.data_root / "config.toml").exists())
        self.assertTrue(module.access_setup.called)

    def test_first_setup_can_skip_media_and_preserves_the_access_choice(self):
        body = {"data_root": str(self.data_root), "media_dir": [], "host": "1", "port": "8900", "mdns_name": "peach",
                "scan_now": True, "skip_media": True, "access_enabled": True, "access_password": "local-sample",
                "access_confirm": "local-sample"}
        module = Mock(wraps=playback_module())
        with patch.object(native_stream, "extension", return_value=module):
            response = self._send("POST", "/api/setup", json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["scan_requested"])
            self.assertEqual(self._send("POST", "/api/setup", json=body).status_code, 409)
        self.assertTrue(module.access_setup.called)
        self.assertEqual(access.load(self._loaded().directory("secrets") / "access.json")["mode"], "password")
