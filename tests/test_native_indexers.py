"""索引器使用内存替身。只验证本机设置和候选，不提交下载。"""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import httpx

from peach import native_stream, resource_search as search
from peach.follow_secrets import CredentialStore
from peach.user_messages import UserValueError
from support.conditions import desktop_playback
from support.native_stream import playback_sample, playback_module
from support.native_release import catalog_server, install_indexer
from tests.test_downloads_resource_search import CAPS, feed, item

SOURCE = dict(key="sample", name="Lake", enabled=True, url="https://fixture.test/api")
EXAMPLE = "TEST-NONFUNCTIONAL-ONLY"


class ResourceIndexers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def compare(self, run):
        self.trace = Mock(wraps=self.native)
        results = []
        for host in (None, self.trace):
            with tempfile.TemporaryDirectory() as tmp, patch.object(native_stream, "extension", return_value=host):
                results.append(run(Path(tmp)))
        self.assertEqual(*results)
        self.assertNotIn(EXAMPLE, repr(self.trace.mock_calls))
        self.assertNotIn(EXAMPLE, repr(results))

    def test_form_updates_are_bound_to_the_revision_and_location_that_the_user_saw(self):
        def scenario(root):
            settings = search.Indexers(CredentialStore(root))
            first = settings.public()
            self.assertEqual(first["indexers"], [])
            store = dict(SOURCE, api_key=EXAMPLE)
            result = settings.save(dict(indexers=[store], revision=first["revision"]))
            self.assertNotIn(EXAMPLE, json.dumps(result))
            self.assertTrue(result["indexers"][0]["api_key_set"])
            self.assertNotEqual(first["revision"], result["revision"])
            second = settings.save(dict(indexers=[dict(SOURCE, enabled=False)], revision=result["revision"]))
            self.assertTrue(second["indexers"][0]["api_key_set"])
            for args in (dict(indexers=[]), dict(action="remove_api_key", key="sample")):
                with self.assertRaises(UserValueError) as old:
                    settings.save({**args, "revision": result["revision"]})
                self.assertEqual(old.exception.status_code, 409)
                self.assertEqual(settings.public(), second)
            final = settings.save(
                dict(indexers=[dict(SOURCE, url="https://changed.test/api")], revision=second["revision"])
            )
            self.assertFalse(final["indexers"][0]["api_key_set"])
            return final["indexers"]

        self.compare(scenario)
        self.assertTrue(self.trace.indexer_retain.called)

    def test_two_updates_of_the_same_snapshot_have_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        def scenario(root):
            settings = search.Indexers(CredentialStore(root))
            base = settings.save({"indexers": [SOURCE]})
            start = Barrier(2)

            def save(name):
                start.wait(10)
                try:
                    result = settings.save({"indexers": [dict(SOURCE, name=name)], "revision": base["revision"]})
                except UserValueError as rejected:
                    return rejected.status_code
                return result["indexers"][0]["name"]

            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(save, ("Lake", "Hill")))
            current = settings.public()["indexers"][0]["name"]
            self.assertCountEqual(outcomes, [409, current])
            self.assertIn(current, ["Lake", "Hill"])
            return len(outcomes)

        self.compare(scenario)

    def test_invalid_field_types_do_not_change_saved_choices(self):
        def scenario(root):
            config = search.Indexers(CredentialStore(root))
            start = config.save(dict(indexers=[dict(SOURCE, api_key=EXAMPLE)]))
            for field, value in [
                ("key", True),
                ("key", ""),
                ("name", []),
                ("enabled", "false"),
                ("clear_api_key", "false"),
                ("api_key", {}),
            ]:
                with self.subTest(field=field), self.assertRaises(UserValueError):
                    config.save(dict(indexers=[{**SOURCE, field: value}]))
                self.assertEqual(config.public(), start)
            return start["indexers"]

        self.compare(scenario)

    def test_request_spelling_is_independent_from_the_canonical_item_and_cache_is_not_mutable(self):
        cases = [
            ("SSIS-950C", "SSIS-950C", "SSIS-950C", "SSIS-950"),
            ("FC2-PPV-1234567", "1234567", "FC2-PPV-1234567", "FC2-PPV-1234568"),
            ("092415_001", "092415_001", "092415_001", "092415-001"),
            ("MCDV-024", "MCDV-024", "MCDV-024", "MCDV-24"),
            ("865TEST-03201", "865TEST-3201", "865TEST-3201", "TEST-3201"),
        ]

        def scenario(_root):
            hits = []

            def respond(request):
                self.assertEqual(request.url.host, "fixture.test")
                if request.url.params["t"] == "caps":
                    return httpx.Response(200, text=CAPS)
                hits.append(request.url.params["q"])
                return httpx.Response(200, text=feed(item(title=accepted + " 1080p"), item(title=other + " 4K")))

            sources = [dict(SOURCE, api_key=EXAMPLE)]
            for raw, query, accepted, other in cases:
                index = search.Search(transport=httpx.MockTransport(respond))
                shown = index.run(sources, raw, search.Filters())
                self.assertEqual(hits[-1], query)
                self.assertEqual([row["name"] for row in shown["items"]], [accepted + " 1080p"])
                self.assertEqual(shown["rejected"], {"code": 1})
                self.assertNotIn(EXAMPLE, repr(index.cache))
                original = deepcopy(shown)
                shown["items"][0]["name"] = "edited"
                shown["items"][0]["origins"].append("other")
                shown["warnings"].append("other")
                self.assertEqual(index.run(sources, raw, search.Filters()), original)
                self.assertEqual(
                    index.run(sources, raw, search.Filters(), [original["items"][0]["info_hash"]])["items"], []
                )
                with self.assertRaises(ValueError):
                    index.run(sources, "MCSR-640-02", search.Filters())
            self.assertEqual(len(hits), len(cases))
            return hits

        self.compare(scenario)
        self.assertTrue(self.trace.indexer_query.called)
        self.assertTrue(self.trace.indexer_candidates.called)

    def test_invalid_source_counts_do_not_hide_other_matches_or_wrap_in_the_browser(self):
        def scenario(_root):
            def respond(request):
                if request.url.params["t"] == "caps":
                    return httpx.Response(200, text=CAPS)
                valid = item(title="ABC-123 720p", info_hash="9" * 40, seeders=4)
                high = item(title="ABC-123 1080p", info_hash="8" * 40, seeders=2**53 - 1)
                high = high.replace('name="peers" value="7"', f'name="peers" value="{10**110}"')
                return httpx.Response(
                    200,
                    text=feed(
                        item(info_hash="1" * 40, seeders=2**53),
                        item(info_hash="2" * 40, seeders=2**128),
                        valid,
                        high,
                    ),
                )

            client = search.Search(transport=httpx.MockTransport(respond))
            result = client.run([SOURCE], "ABC-123", search.Filters())
            self.assertEqual(result["state"], "ready")
            self.assertEqual(result["rejected"], {"seeders": 2})
            self.assertEqual([(hit["seeders"], hit["peers"]) for hit in result["items"]], [(2**53 - 1, None), (4, 7)])
            return result["items"]

        self.compare(scenario)

    def test_generated_origins_and_priorities_agree_before_the_result_limit(self):
        def scenario(_root):
            rng = random.Random(830)
            result = []
            for _ in range(80):
                rows = []
                for index in range(100):
                    label = rng.choice(["Hill", "Lake", "Ocean", "Moon"])
                    rows.append(
                        dict(
                            info_hash=f"{rng.randrange(40):040x}",
                            source=label,
                            origins=[label],
                            seeders=rng.randrange(1, 100),
                            size=rng.randrange(100, 1000),
                            chinese=rng.choice([True, False]),
                            uncensored=rng.choice([True, False]),
                            resolution=rng.choice([0, 720, 1080, 2160]),
                        )
                    )
                for goal in ("quality", "chinese", "uncensored"):
                    arranged = search._index_candidates(rows, goal)
                    self.assertEqual(len(arranged), len({row["info_hash"] for row in rows}))
                    self.assertGreater(len(arranged), 5)
                    result.append([(row["info_hash"], row["origins"], row["seeders"]) for row in arranged])
            return result

        self.compare(scenario)


class SearchPage(unittest.TestCase):
    @desktop_playback
    def test_settings_and_resource_search_use_synthetic_responses_and_create_no_download(self):
        from tests.test_native_follow_cycle import local_source_images
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_indexer) as paths:
            server.visit("index-search")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM download_task").fetchone()[0], 0)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
