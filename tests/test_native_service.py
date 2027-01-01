"""在临时端口、账本和本机配置中核实服务启动、请求分派、保存和退出。"""
from contextlib import ExitStack, closing
from pathlib import Path
import socket
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from peach import cli, listening, native_stream, peach_proxy, settings_file
from peach.api import create_app
from peach.config import PeachSettings
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_service, native_calls
from support.native_stream import playback_module, playback_sample

LOCAL = "http://127.0.0.1"
PROXY = "/api/configuration/peach-proxy"


class ServiceTests(TestCase):
    @desktop_playback
    def test_network_settings_survive_restart_on_the_same_port(self):
        from tests.test_native_follow_cycle import local_source_images

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_service) as requests:
            for step in ("service-save", "service-restart"):
                server.visit(step)
                with socket.socket() as probe:
                    probe.settimeout(2)
                    self.assertNotEqual(probe.connect_ex(("127.0.0.1", server.port)), 0)
        self.assertFalse(requests)
        calls = native_calls(server.data)
        self.assertGreaterEqual(calls.count("service_bind"), 2)
        self.assertGreaterEqual(set(calls), {"service_ready", "service_proxy", "service_order", "service_route"})

    def test_failed_assembly_releases_the_bound_port_before_returning(self):
        sock, _ = listening.bind("127.0.0.1", 0)
        self.addCleanup(sock.close)
        port = sock.getsockname()[1]
        with patch.object(cli, "_require_readable_settings"), patch.object(cli, "_build_sync", return_value=None), \
                patch.object(listening, "bind", return_value=(sock, False)), \
                patch("peach.api.create_app", side_effect=RuntimeError("assembly failed")), \
                self.assertRaisesRegex(RuntimeError, "assembly failed"):
            cli.main(["serve", "--host", "127.0.0.1", "--port", str(port), "--setup", "--no-mdns"])
        self.assertEqual(sock.fileno(), -1)
        rebound, _ = listening.bind("127.0.0.1", port)
        rebound.close()

    def test_the_native_listener_has_one_owner_until_shutdown(self):
        module = Mock(wraps=playback_module())
        with patch.object(native_stream, "extension", return_value=module):
            sock, ipv6 = listening.bind("127.0.0.1", 0)
            with sock:
                self.assertFalse(ipv6)
                address = sock.getsockname()
                with self.assertRaises(OSError):
                    duplicate, _ = listening.bind(*address)
                    duplicate.close()
                sock.settimeout(3)
                with socket.create_connection(address, timeout=3) as client:
                    conn, _ = sock.accept()
                    with conn:
                        conn.settimeout(3)
                        client.sendall(b"Peach")
                        self.assertEqual(conn.recv(5), b"Peach")
            rebound, _ = listening.bind(*address)
            rebound.close()
        self.assertTrue(module.service_bind.called)

    def exercise(self, implementation):
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
            config = settings_file.PeachConfig(root, root / "config.toml", present=True)
            secrets = config.directory("secrets")
            stack.enter_context(patch.object(native_stream, "extension", return_value=implementation))
            stack.enter_context(patch.object(settings_file, "load_config", return_value=config))
            stack.enter_context(patch("peach.web_state.SECRETS_DIR", secrets))
            settings = PeachSettings(db_path=fresh_ledger(root), configured=True, token="local-sample",
                                     access_path=secrets / "access.json")
            app = create_app(settings)
            stack.callback(app.state.web_contract.stop_background_jobs)
            network = app.state.network_reachability = Mock()
            network.summary.return_value = {"status": "online"}
            client = stack.enter_context(closing(TestClient(app, base_url=LOCAL, client=("127.0.0.1", 8000),
                                                            headers={"Origin": LOCAL}, follow_redirects=False)))
            results = []

            def check(method, url, status=200, **kwargs):
                response = client.request(method, url, **kwargs)
                self.assertEqual(response.status_code, status, (url, response.text[:160]))
                results.append((status, response.headers.get("content-type"), response.headers.get("cache-control")))
                return response

            self.assertEqual(check("HEAD", "/healthz").content, b"")
            self.assertTrue(check("GET", "/healthz").json()["ok"])
            app.state.ledger_background_ready = True
            self.assertTrue(check("GET", "/healthz?ready=1").json()["ready"])
            app.state.ledger_background_ready = False
            self.assertFalse(check("GET", "/healthz?ready=1", 503).json()["ready"])
            check("GET", "/api/settings", 401)
            check("GET", "/?t=local-sample", 303)
            check("GET", "/api/no-such-route", 404)
            check("POST", "/api/no-such-route", 404, json={})
            check("POST", "/api/settings", json={"sidebarOrder": ["stats", "stats", "unknown"]})
            order = check("GET", "/api/settings").json()["sidebarOrder"]
            self.assertEqual(order, ["stats"])
            check("GET", "/api/network-status")
            check("POST", "/api/network-status/check")
            network.tick.assert_called_once_with()
            body = {"mode": "environment", "website_mode": "peach"}
            saved = check("POST", PROXY, json=body).json()
            self.assertEqual(saved["website_mode"], "peach")
            self.assertNotIn("proxy", saved)
            check("POST", PROXY, 400, json={"mode": "unknown"})
            check("POST", PROXY, 400, json={"mode": "environment", "website_mode": None})
            self.assertEqual(peach_proxy.describe(secrets), saved)
            network.refresh.assert_called_once_with()
            return results, order, saved

    def test_health_settings_network_and_fallback_routes_agree(self):
        expected = self.exercise(None)
        module = Mock(wraps=playback_module())
        self.assertEqual(self.exercise(module), expected)
        for name in ("service_ready", "service_route", "service_order", "service_proxy"):
            self.assertTrue(getattr(module, name).called, name)
