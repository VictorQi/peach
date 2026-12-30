"""资源候选按完整发行身份核对。只使用合成标识，不请求下载。"""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import random
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from peach import downloads, jav_browser, magnet_chain as chain, native_stream, resource_search, wants_magnets
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_resources
from support.native_stream import media_server, playback_module
from tests.test_native_work_detail import detail_pages


def resource_pages():
    pages = detail_pages()
    pages.pop("/v1/movies/Sample1/reviews?page=1")

    def row(key, name, seeds):
        return {"uri": "magnet:?xt=urn:btih:" + key * 40, "name": name, "size": "2 GiB", "seeders": seeds}

    entries = {
        "manko": [row("1", "259LUXU-891-CH FHD", 3), row("2", "259LUXU-891 XYZ-999 2160p", 19)],
        "javdb": [row("1", "LUXU-891-CH FHD", 5)],
        "sukebei": [row("3", "259LUXU-891-CD1.mp4", 2)],
        "javbus": [row("4", "259LUXU-892 720p", 3)],
    }
    for site, rows in entries.items():
        pages["/public/" + site] = json.dumps(rows).encode()
    return pages


def item(name, mark="a", **fields):
    return {"name": name, "uri": "magnet:?xt=urn:btih:" + mark * 40, "size": "2 GiB", **fields}


class ResourceIdentities(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def compare(self, scenario):
        with patch.object(native_stream, "extension", return_value=None):
            expected = scenario()
        with patch.object(native_stream, "extension", return_value=self.spy):
            actual = scenario()
        self.assertEqual(expected, actual)

    def test_public_titles_use_product_suffixes_and_only_independent_edition_marks(self):
        examples = [
            ("DANDY-851C", "DANDY-851C 1080p", True),
            ("DANDY-851C", "DANDY-851 1080p", False),
            ("DANDY-851", "DANDY-851C 1080p", False),
            ("DANDY-851C", "DANDY-851CH 1080p", False),
            ("ABC-123", "ABC-123-CH UHD", True),
            ("ABC-123", "[HD] ABC-123-UC FHD", True),
            ("ABC-123", "ABC-123-1080p", True),
            ("ABC-123", "ABC-123-2", True),
            ("ABC-123", "ABC-123 ABC-141", False),
            ("ABC-123", "ABC-123_ABC-141", False),
            ("ABC-123", "ABC-123 ABC-123 4K", True),
            ("ABC-123", "ABC-123 ABC-124.mkv", False),
            ("ABC-123", "ABC-123 FC2 PPV 1234567", False),
            ("ABC-123", "ABC-123 H.264 1920x1080 10bit AAC", True),
            ("ABC-123", "ABC-141 ABC-123", False),
            ("ABC-123", "XABC-123", False),
            ("ABC-123", "ABC-123 ABC-124CD1.mp4", False),
            ("ABC-123", "ABC-123CD1.mp4", True),
            ("ABC-123", "HHD800@ABC-123.mp4", True),
            ("ABC-123", "ABC-123 [HD-1080p] CD-01.mkv", True),
            ("ABC-123", "ABC-123_ABC124.avi", False),
            ("ABC-123", "ABC-123 092415_001", False),
            ("PCHX-701", "PCHX-701-CD1.mp4", True),
            ("PCHX-701", "PCHX-701 CD-01.mp4", True),
            ("PCHX-701", "PCHX-701 CD-01 XYZ-003.mp4", False),
            ("FC2-PPV-1234567", "FC2-PPV-1234567 1080p", True),
            ("FC2-PPV-1234567", "FC2-PPV-1234568", False),
            ("092415_001", "092415-001 1080p", False),
            ("092415_001", "092415_001 1080p", True),
            ("259LUXU-891", "LUXU-891 FHD", True),
            ("390JAC-040", "JAC-040 FHD", False),
            ("200GANA-98761", "GANA-98761", False),
            ("300MIUM-98763", "MIUM-98763", False),
            ("107STARS-325", "STARS-325", True),
            ("STARS-325", "107STARS-325", True),
            ("865TEST-3201", "865TEST-03201", True),
            ("865TEST-3201", "TEST-03201", False),
            ("MCDV-24", "MCDV-024", False),
            ("T28-612", "T28-612", True),
            ("MKBD-S121", "MKBD-S121", True),
        ]

        def scenario():
            results = []
            for code, title, good in examples:
                with self.subTest(code=code, title=title):
                    selected = resource_search.matches_resource_code(title, code)
                    self.assertEqual(selected, good)
                    self.assertEqual(bool(jav_browser._download_candidate([item(title)], code)), good)
                    self.assertEqual(bool(chain._normalise(item(title), chain.CHAIN[0], code)), good)
                    results.append(selected)
            return results

        self.compare(scenario)
        self.assertTrue(self.spy.resource_titles.called)

    def test_same_site_cannot_override_two_conflicting_explicit_titles(self):
        def scenario():
            def marked(title):
                return item(title, source="JavBus", source_url="https://www.javbus.com/EXM-001")

            for title in ("第一會所新片@SIS001@546EXM-001", "546EXM-001J", "EXM-001-UNCENSORED-LEAK"):
                self.assertIsNotNone(jav_browser._download_candidate([marked(title)], "EXM-001"))
            for title in ("EXM-001 NEW-002", "EXM-002", "EXM-001C", "EXM-001 sample"):
                self.assertIsNone(jav_browser._download_candidate([marked(title)], "EXM-001"))
            self.assertIsNotNone(jav_browser._download_candidate([item("SDJS-304V")], "SDJS-304", edition="bonus"))
            self.assertIsNone(
                jav_browser._download_candidate([item("SDJS-304V ABC-901")], "SDJS-304", edition="bonus")
            )

        self.compare(scenario)

    def test_search_lists_reject_conflicts_before_requesting_files_and_admit_verified_short_codes(self):
        def scenario():
            def row(key, name, display):
                link = item(name, key)["uri"] + "&amp;dn=" + display
                return (
                    f'<tr><td><a href="/view/{key}">{name}</a></td><td><a href="{link}">magnet</a></td>'
                    "<td>3 GiB</td><td>4</td><td>1</td><td>0</td></tr>"
                )

            table = (
                "<table><tbody>"
                + "".join(
                    [
                        row("a", "259LUXU-891 XYZ-999", "259LUXU-891"),
                        row("b", "259LUXU-891", "OTHER-551"),
                        row("c", "LUXU-891 FHD", "259LUXU-891"),
                    ]
                )
                + "</tbody></table>"
            )
            calls = []

            def get(url, **kwargs):
                calls.append(url)
                return SimpleNamespace(text=table if len(calls) == 1 else "", url=url)

            fetcher = chain.Fetcher(Path("."), transport=object())
            fetcher.session = SimpleNamespace(get=get)
            selected = fetcher.sukebei("259LUXU-891")
            self.assertEqual([candidate["info_hash"] for candidate in selected], ["c" * 40])
            self.assertEqual([url.split("/")[-1] for url in calls[1:]], ["c"])
            self.assertIn("q=259LUXU-891", calls[0])
            return selected

        self.compare(scenario)

    def test_search_provider_and_indexer_preserve_an_explicit_bonus_choice(self):
        def scenario():
            def respond(url, _key):
                if "searchBy" in url:
                    return {
                        "data": [
                            {"title": "SDJS-304V", "_id": "Sample1"},
                            {"title": "SDJS-304V NOPE-123", "_id": "Other"},
                        ]
                    }
                self.assertTrue(url.endswith("/Sample1"))
                return {"data": {"torrent_url_2": item("SDJS-304V")["uri"], "file_size_2": "2 GB"}}

            def direct(choice):
                with patch.object(chain.Fetcher, "json", side_effect=respond) as fake:
                    found = chain.search(Path("."), "SDJS-304", retry_source="manko", include_bonus=choice)
                    self.assertEqual(fake.call_count, 2 if choice else 1)
                    return found["items"]

            self.assertFalse(direct(False))
            selected = direct(True)
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["name"], "SDJS-304V")
            self.assertIsNotNone(jav_browser._download_candidate(selected, "SDJS-304", edition="bonus"))
            hit = SimpleNamespace(
                title="SDJS-304V",
                size=200,
                seeders=2,
                peers=1,
                magnet_url=item("any")["uri"],
                guid="",
                link="",
                infohash="",
                tags=[],
                pub_date="",
            )
            for enabled in (False, True):
                actual = resource_search.candidate(
                    hit,
                    {"name": "example", "key": "test"},
                    "SDJS-304",
                    resource_search.Filters(include_bonus=enabled),
                )
                self.assertEqual(bool(actual), enabled)
            return selected

        self.compare(scenario)

    def test_one_resource_has_one_identity_even_after_normalization(self):
        def scenario():
            known = item("ABC-123")["uri"]
            self.assertEqual(downloads.parse_magnet("A" * 40).info_hash, "a" * 40)
            for extra in (
                "&xt=urn:btih:" + "A" * 40,
                "&xt=urn:btih:" + "b" * 40,
                "&XT=urn:btih:" + "b" * 40,
                "&dn=ABC-123&dn=ABC-124",
            ):
                with self.subTest(extra=extra[:15]), self.assertRaises(ValueError):
                    downloads.parse_magnet(known + extra)
            candidate = SimpleNamespace(
                title="ABC-123",
                size=200,
                seeders=2,
                peers=1,
                magnet_url=known,
                guid="",
                link="",
                infohash="b" * 40,
                tags=[],
                pub_date="",
            )
            remote = Mock()
            self.assertIsNone(
                resource_search.candidate(
                    candidate, {"name": "mock"}, "ABC-123", resource_search.Filters(), fetch=remote
                )
            )
            candidate.infohash = ""
            candidate.magnet_url = known + "&dn=XYZ-999"
            self.assertIsNone(
                resource_search.candidate(
                    candidate, {"name": "mock"}, "ABC-123", resource_search.Filters(), fetch=remote
                )
            )
            remote.assert_not_called()

        self.compare(scenario)

    def test_rank_does_not_mutate_reused_source_rows_or_lose_other_sites(self):
        def scenario():
            rng = random.Random(0x4A0035)
            candidates = []
            for i in range(512):
                row = item(
                    "ABC-123" if i % 3 else "ABC-123-UC",
                    mark="a",
                    seeders=rng.randrange(50),
                    resolution=rng.choice((720, 1080, 2160)),
                )
                row["uri"] = "magnet:?xt=urn:btih:" + f"{i % 32:040x}"
                candidates.append(chain._normalise(row, chain.CHAIN[i % 3], "ABC-123"))
            snapshot = deepcopy(candidates)
            results = []
            for goal in ["quality", "chinese", "uncensored"]:
                for editions in [(), ("uncensored-crack", "chinese-subtitles")]:
                    selected = chain.rank_candidates(
                        candidates, goal=goal, code="ABC-123", edition_preferences=editions
                    )
                    self.assertEqual(len(selected), 8)
                    self.assertEqual(len({r["info_hash"] for r in selected}), 8)
                    self.assertTrue(all(len(r["origins"]) == 3 for r in selected))
                    results.append(selected)
            self.assertEqual(candidates, snapshot)
            return results

        self.compare(scenario)
        self.assertTrue(self.spy.resource_order.called)

    def test_a_comment_result_cannot_reintroduce_an_unrelated_magnet(self):
        def scenario():
            def link(name, key):
                return dict(
                    item(name, key),
                    id="magnet:" + key * 40,
                    protocol="magnet",
                    info_hash=key * 40,
                    files="",
                    attributes=[],
                    origins=["JavDB"],
                    source="JavDB",
                )

            valid = link("ABC-123", "a")
            linked = [valid, link("ABC-123 ABC-124", "b"), link("ABC-124", "c")]
            with patch("peach.magnet_chain.search", return_value={"items": [], "linked_resources": linked}):
                result = wants_magnets.fetch(Path("."), "ABC-123")
            self.assertEqual(result["items"], [valid])
            return result

        self.compare(scenario)

    def test_saved_results_are_validated_on_restart_and_partial_retry(self):
        def scenario():
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                cache = root / "cache" / "want-resources.json"
                cache.parent.mkdir()

                def link(name, key):
                    return dict(
                        item(name, key),
                        id="magnet:" + key * 40,
                        protocol="magnet",
                        info_hash=key * 40,
                        files="",
                        attributes=[],
                        origins=["JavDB"],
                        source="JavDB",
                    )

                kept = link("ABC-123", "a")
                conflict = link("ABC-123 ABC-124", "b")
                different = {**link("ABC-123", "c"), "info_hash": "d" * 40}
                unrelated = link("ABC-123", "e")
                unrelated["uri"] += "&dn=XYZ-999"
                rows = [kept, conflict, different, unrelated]
                result = dict(
                    items=rows,
                    state="ready",
                    complete=False,
                    retry_sources=["javdb"],
                    warnings=["test"],
                    warning_sources=["javdb"],
                )
                cache.write_text(
                    json.dumps(dict(version=2, entries=[dict(code="ABC-123", saved=101, result=result)])),
                    encoding="utf-8",
                )
                fetcher = Mock(return_value={"items": rows, "complete": True})
                search = wants_magnets.MagnetSearch(root, fetcher=fetcher, wallclock=lambda: 102)
                self.assertEqual(search.query("ABC-123")["items"], [kept])
                fetcher.assert_not_called()
                updated = search.query("ABC-123", retry_source="javdb")
                self.assertEqual(updated["items"], [kept])
                fetcher.assert_called_once_with(root, "ABC-123", retry_source="javdb")
                return updated["items"]

        self.compare(scenario)

    def test_raw_filenames_never_reach_a_source_before_identity_validation(self):
        from contextlib import nullcontext
        from peach import web_resource_search, web_jav_detail

        def scenario():
            with tempfile.TemporaryDirectory() as folder, closing(sqlite3.connect(":memory:")) as db:
                db.execute("CREATE TABLE download_task(info_hash TEXT,blocked_at TEXT)")
                root = Path(folder).resolve()
                contract = SimpleNamespace(
                    database=SimpleNamespace(read_connection=lambda: nullcontext(db)),
                    downloads=SimpleNamespace(),
                    follow_secrets_root=root,
                    cover_root=root / "covers",
                )
                denied = [
                    "movie.mp4",
                    "ABC-123 private title",
                    "ABC-123 XYZ-456",
                    r"B:\Library\ABC-123.avi",
                    "FC2-PPV-1234567 Other",
                    "ABC-123?key=test",
                    "UNKNOWN",
                    "abc" * 50,
                    "VIDEO-2024",
                ]
                fake = dict(items=[], complete=True)
                with (
                    patch.object(web_resource_search, "direct_search", return_value=fake) as direct,
                    patch("peach.wants_magnets.search_for") as wanted,
                    patch.object(chain, "Fetcher") as provider,
                ):
                    for raw in denied:
                        with self.subTest(entry="direct", raw=raw), self.assertRaises(ValueError):
                            web_resource_search.q_resource_search(contract, {"code": raw, "retry_source": "javdb"})
                        with self.subTest(entry="page", raw=raw), self.assertRaises(ValueError):
                            web_jav_detail.q_jav_resources(contract, {"code": raw})
                        with self.subTest(entry="chain", raw=raw), self.assertRaises(ValueError):
                            chain.search(root, raw, transport=object(), retry_source="javdb")
                    direct.assert_not_called()
                    wanted.assert_not_called()
                    provider.assert_not_called()
                    for raw, code in [
                        (" abc0123 ", "ABC-123"),
                        ("259luxu-891", "259LUXU-891"),
                        ("FC2-1234567", "FC2-PPV-1234567"),
                        ("DANDY-851C", "DANDY-851C"),
                        ("092415_001", "092415_001"),
                        ("MCDV-24", "MCDV-24"),
                        ("T28-612", "T28-612"),
                    ]:
                        web_resource_search.q_resource_search(contract, {"code": raw, "retry_source": "javdb"})
                        self.assertEqual(direct.call_args.args[1], code)
                    return direct.call_count

        self.compare(scenario)

    def test_a_partial_match_does_not_consume_the_start_of_another_identifier(self):
        tokens = [
            "ABC-123",
            "ABC123",
            "dandy-851c",
            "S2M-003",
            "s2mbd-242",
            "DANDY-851",
            "DANDY-851CH",
            "ABC-991",
            "T28-612",
            "ABC-1234",
            "FC2-PPV-1234567",
            "092415-001",
            "092415_001",
            "cd-01",
            "x264",
            "HD-1080p",
            "ABC-123CD1",
            "H_012ABC-123",
            "201AAA101",
            "ABCD0001",
            "703LUXU-1678",
            "Tokyo-Hot-N0912",
            "MKBD-S121",
            "A1",
            "sample",
            "1234567890123456",
            "ABCCD1",
            "XYZ",
            "ABC-123_ABC-124",
        ]
        marks = ["-", "_", "+", " ", ".", "[", "][", "~", "@", "/", "→", "-CD1.mkv", "-2160p", "-UC", " - ", ""]
        rng = random.Random(68479)
        titles = [
            "".join(rng.choice(tokens) + rng.choice(marks) for _ in range(rng.randrange(1, 6))) for _ in range(8192)
        ]
        with patch.object(native_stream, "extension", return_value=None):
            expected = [
                (resource_search._resource_titles(title), resource_search.matches_resource_code(title, "ABC-123"))
                for title in titles
            ]
        with patch.object(native_stream, "extension", return_value=self.module):
            for title, result in zip(titles, expected):
                self.assertEqual(resource_search._resource_titles(title), result[0], title)
                self.assertEqual(resource_search.matches_resource_code(title, "ABC-123"), result[1], title)

    def test_generated_multi_title_rows_are_order_independent(self):
        def scenario():
            rng = random.Random(0xAD011)
            labels = ("ABC", "PCHX", "T28", "MIMK", "DANDY")
            results = []
            for _ in range(1024):
                code = f"{rng.choice(labels)}-{rng.randrange(100, 850)}"
                other = code if rng.randrange(4) == 0 else f"{rng.choice(labels)}-{rng.randrange(851, 999)}"
                join = rng.choice((" + ", "_", "【", "/", " ", "] ["))
                title = join.join(rng.sample([code, other], 2)) + rng.choice(("-CH", "-CD1.mp4", " UHD", "-UC"))
                verdict = resource_search.matches_resource_code(title, code)
                self.assertEqual(verdict, other == code, title)
                results.append(verdict)
            return results

        self.compare(scenario)


class ResourcePage(unittest.TestCase):
    @desktop_playback
    def test_original_detail_excludes_wrong_releases_before_ranking_and_reuses_the_result(self):
        from tests.test_web_e2e import offline_attempts

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        pages = resource_pages()
        with catalog_server(pages, installer=install_resources) as paths:
            server.visit("work-resources")
        self.assertEqual(paths, list(pages))
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM want_item").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM download_task").fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
