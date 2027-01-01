"""用迁移清单中的页面和资源请求对照两个独立的应用实例。"""
from contextlib import ExitStack, closing
import csv
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from peach import native_stream, routes_pages
from peach.api import create_app
from peach.config import PeachSettings
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_pages, native_calls
from support.native_stream import playback_module, playback_sample


def page_requests():
    table = Path(__file__).resolve().parents[1] / "docs/dev/NATIVE_ROUTES.tsv"
    with table.open(encoding="utf8") as source:
        for row in csv.DictReader(source, delimiter="\t"):
            if row["module"] != "pages":
                continue
            path = row["path"].replace("{name:path}", "Example").replace("{path:path}", "player.js")
            name = "github.png" if path.startswith("/site-icon/") else "peach-app.Ab-01_.js"
            yield row["method"], path.format(item_id=22, seed_id=17, section="network", code="ABC-123", name=name)


def web_fixture(stack):
    root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
    (root / "css").mkdir()
    (root / "dist").mkdir()
    (root / "vendor").mkdir()
    for name in ("index.html", "board.css", "css/01-base.css", "vendor/player.js", "dist/peach-app.js",
                 "dist/peach-app.Ab-01_.js", "dist/peach-pages.js", "dist/peach-pages.css"):
        path = root / name
        path.write_text("<head></head><body>Peach</body>" if name == "index.html" else "Peach " * 300,
                        encoding="utf8")
        os.utime(path, (1700000000, 1700000000))
    settings = PeachSettings(db_path=fresh_ledger(root), configured=True, token="local-sample",
                             page_path=root / "index.html", vendor_path=root / "vendor",
                             agentation_path=root / "agentation.js", access_path=root / "access.json")
    with patch("peach.web_state.SECRETS_DIR", root / "secrets"):
        app = create_app(settings)
    stack.callback(app.state.web_contract.stop_background_jobs)
    return root, stack.enter_context(closing(TestClient(app, base_url="http://127.0.0.1",
                                                       client=("127.0.0.1", 8000), follow_redirects=False)))


class PageTests(TestCase):
    @desktop_playback
    def test_original_settings_page_loads_from_an_old_link_and_reloads_in_place(self):
        from tests.test_native_follow_cycle import local_source_images

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_pages) as requests:
            server.visit("page-links")
        self.assertFalse(requests)
        self.assertGreaterEqual(set(native_calls(server.data)), {
            "pages_shell", "pages_redirect", "pages_bundle", "pages_asset",
        })

    def exercise(self, implementation):
        with ExitStack() as stack:
            stack.enter_context(patch.object(native_stream, "extension", return_value=implementation))
            stack.enter_context(patch.object(routes_pages, "_copy_editor_available", return_value=False))
            _, client = web_fixture(stack)
            denied = client.get("/settings/network")
            self.assertEqual((denied.status_code, denied.headers["location"]), (303, "/login?next=/settings/network"))
            self.assertEqual(client.get("/dist/peach-app.js").status_code, 401)
            self.assertEqual(client.get("/dist/peach-pages.js").status_code, 200)
            self.assertEqual(client.get("/?t=local-sample").status_code, 303)
            records = {}
            for method, path in page_requests():
                response = client.request(method, path, headers={"Accept-Encoding": "identity"})
                if path.startswith("/dev/"):
                    self.assertEqual(response.status_code, 404, path)
                else:
                    self.assertIn(response.status_code, (200, 307), path)
                if method == "HEAD":
                    self.assertEqual(response.content, b"", path)
                fields = ("location", "content-type", "cache-control", "content-encoding", "etag", "content-length")
                records[method, path] = (response.status_code, tuple(response.headers.get(k) for k in fields),
                                         response.content)
            moved = client.get("/playlists/7/23?a=1&playlist=4&a=2")
            self.assertEqual(moved.headers["location"], "/assets/23?a=1&a=2&playlist=7")
            for path in ("/dist/peach-app.js.map", "/dist/peach-app.css", "/dist/peach-app.extra.js",
                         "/dist/folder%2Fpeach-app.js", "/settings/unknown"):
                self.assertEqual(client.get(path).status_code, 404, path)
            return records

    def test_deep_links_and_resources_keep_their_headers_and_content(self):
        expected = self.exercise(None)
        self.assertTrue(expected)
        module = Mock(wraps=playback_module())
        actual = self.exercise(module)
        self.assertEqual(expected.keys(), actual.keys())
        for key, response in expected.items():
            self.assertEqual(actual[key], response, key)
        for name in ("pages_shell", "pages_asset", "pages_redirect", "pages_editor", "pages_bundle"):
            self.assertTrue(getattr(module, name).called, name)

    def test_explicit_encoding_choices_survive_revalidation_and_file_replacement(self):
        for implementation in (None, playback_module()):
            with ExitStack() as stack:
                stack.enter_context(patch.object(native_stream, "extension", return_value=implementation))
                root, client = web_fixture(stack)
                path = "/dist/peach-pages.js"
                packed = {"Accept-Encoding": "gzip"}
                plain = {"Accept-Encoding": "*;q=1, gzip;q=0"}
                first = client.get(path, headers=packed)
                head = client.head(path, headers=packed)
                self.assertEqual(first.headers["content-encoding"], "gzip")
                self.assertEqual(head.headers["content-length"], first.headers["content-length"])
                cached = {**packed, "If-None-Match": first.headers["etag"]}
                self.assertEqual(client.get(path, headers=cached).status_code, 304)
                original = client.get(path, headers=plain)
                self.assertNotIn("content-encoding", original.headers)
                self.assertNotEqual(original.headers["etag"], first.headers["etag"])
                self.assertEqual(original.content, first.content)
                (root / "dist/peach-pages.js").write_bytes(b"changed" * 300)
                replaced = client.get(path, headers=cached)
                self.assertEqual((replaced.status_code, replaced.content), (200, b"changed" * 300))
