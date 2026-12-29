"""原配置限定的来源、候选顺序与官方样张共用一份资料账本。"""
from contextlib import closing
import io
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from peach import jav_cover_fetch as covers, metadata_policy as policy, native_stream
from peach import sample_images as samples, scraping_access as access, web_scraping
from peach.http import HttpRequest, HttpResponse
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_module, link_directory


def sample(n):
    return f"https://pics.dmm.co.jp/digital/video/pchx00702/pchx00702jp-{n}.jpg"


def jpeg(size=(980, 480)):
    out = io.BytesIO()
    Image.new("RGB", size, (12, 109, 167)).save(out, format="JPEG")
    return out.getvalue()


class Collection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spy = Mock(wraps=self.module)
        self.enterContext(patch.object(native_stream, "extension", return_value=self.spy))

    def test_every_field_and_source_keep_their_chain_and_stable_display_order(self):
        rng = random.Random(1103450)
        sources = list(policy.SOURCE_SPECS) + ["local_nfo", "unknown", "javdb", "fc2ppvdb", "javbus"]

        def plan(field, code, rows):
            return ([(policy.chain_rank(field, name, code=code), policy.field_rank(field, name, code=code))
                     for name in sources], policy.sort_candidates(field, rows, code=code))

        for field in policy.PEACH_FIELDS:
            for code in ("SYN-702", "FC2-PPV-5167391", "348NTR-076", None):
                rng.shuffle(sources)
                rows = [dict(source=name, confidence=rng.randrange(4) / 4, index=i)
                        for i, name in enumerate(sources + sources[:6])]
                with patch.object(native_stream, "extension", return_value=None):
                    expected = plan(field, code, rows)
                self.assertEqual(plan(field, code, rows), expected, (field, code))
        self.assertTrue(self.spy.source_ranks.called)
        self.assertTrue(self.spy.source_order.called)

    def test_eligible_cover_improves_role_or_area_and_keeps_order_on_ties(self):
        rng = random.Random(1103451)
        items = [covers.Candidate("demo", sample(n), kind=rng.choice(["product", "cover", "preview"]))
                 for n in range(128)]
        for item in items:
            args = rng.randrange(100), rng.randrange(3), rng.randrange(100)
            with patch.object(native_stream, "extension", return_value=None):
                expected = covers.candidate_improves(item, *args)
            self.assertEqual(covers.candidate_improves(item, *args), expected)
        self.assertTrue(self.spy.cover_improves.called)
        groups = [(rng.randrange(3), bool(rng.randrange(2)), rng.randrange(6)) for _ in range(512)]
        expected = sorted(range(len(groups)), key=lambda i: (
            groups[i][0] > 0, groups[i][1], groups[i][2], groups[i][0]), reverse=True)
        self.assertEqual(self.module.cover_order(groups), expected)

    def test_transport_budget_has_the_same_boundary_and_never_retries_during_cooldown(self):
        call = HttpRequest("GET", sample(1), {})
        transport = access.SourceTransport(self.root, max_requests=3, max_bytes=64, max_seconds=30)
        self.addCleanup(transport.close)
        reply = Mock(side_effect=[HttpResponse(429, {"retry-after": "270"}, b"pause"),
                                  HttpResponse(200, {}, b"ok"), HttpResponse(200, {}, b"again")])
        transport.transports["dmm"] = reply
        with patch.object(access.time, "time", return_value=1200):
            for _ in range(2):
                with self.assertRaises(access.SourcePaused):
                    transport(call, 5, 128)
            self.assertEqual(reply.call_count, 1)
            self.assertEqual(access.paused_until(self.root, "dmm"), 1470)
        with patch.object(access.time, "time", return_value=1471):
            self.assertEqual(transport(call, 5, 128).status, 200)
            self.assertEqual(reply.call_args.args[2], 58)
            self.assertEqual(transport(call, 5, 128).status, 200)
            with self.assertRaises(access.SourceBudgetExhausted):
                transport(call, 5, 128)
        self.assertEqual((transport.requests, transport.bytes), (3, 12))
        self.assertTrue(self.spy.source_budget.called)
        self.assertTrue(self.spy.source_cooldown.called)

    def test_redirects_enforce_the_selected_source_and_use_no_account_data_on_another_origin(self):
        transport = access.SourceTransport(self.root, redirect_hosts=frozenset({"pics.dmm.co.jp"}))
        self.addCleanup(transport.close)
        call = HttpRequest("GET", "https://r18.dev/fixture", {"Accept": "image/jpeg",
                           "Cookie": "fixture", "Authorization": "fixture", "Host": "r18.dev"})
        for location in ("http://pics.dmm.co.jp/fixture", "https://other.invalid/image"):
            with patch.object(transport, "_request", return_value=HttpResponse(302, {"location":location}, b"")) as send:
                with self.assertRaises(ValueError):
                    transport(call, 1, 20)
                send.assert_called_once()
        with patch.object(transport, "_request", side_effect=[
                HttpResponse(303, {"location": sample(3)}, b""), HttpResponse(200, {}, b"ok")]) as send:
            self.assertEqual(transport(call, 2, 32).body, b"ok")
            self.assertEqual(send.call_args_list[1].args[0].headers, {"Accept": "image/jpeg"})
        self.assertTrue(self.spy.source_redirect.called)

    def test_retry_failed_ignores_healthy_unconfigured_and_rate_limited_checks(self):
        rng = random.Random(1103452)
        for _ in range(256):
            results = [{"source": name, "results": [
                dict(target=str(i), outcome=rng.choice(["http", "network", "ok", "skipped"]),
                    reason=rng.choice(["rate_limited", "other", "not_configured"]))
                for i in range(rng.randrange(7))]} for name in ("dmm", "r18dev", "javbus")]
            with patch.object(native_stream, "extension", return_value=None):
                expected = web_scraping._failed_source_targets({"results": results})
            self.assertEqual(web_scraping._failed_source_targets({"results": results}), expected)
        self.assertTrue(self.spy.source_retries.called)

    def test_sample_urls_are_deduplicated_in_order_and_unknown_hosts_are_rejected(self):
        rng = random.Random(1103453)
        options = [sample(i) for i in range(40)]
        options += [u.replace("jp-", "-") + "?scale=2" for u in options]
        options += ["", "https://other.invalid/a", "http://pics.dmm.co.jp/img"]
        for _ in range(128):
            values = rng.choices(options, k=rng.randrange(130))
            with patch.object(native_stream, "extension", return_value=None):
                expected = samples.usable(values)
            self.assertEqual(samples.usable(iter(values)), expected)
        self.assertTrue(self.spy.sample_original.called)
        self.assertEqual(samples.usable(["https://[bad", "https://demo@pics.dmm.co.jp/x",
                                         "https://pics.dmm.co.jp:9432/a.jpg", sample(4)]), [sample(4)])

    def test_sample_landing_is_one_write_and_conflicts_never_leave_half_a_gallery(self):
        with closing(sqlite3.connect(fresh_ledger(self.root))) as conn:
            conn.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON code_sample_image
                            WHEN NEW.position=2 BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
            with conn:
                with self.assertRaises(sqlite3.IntegrityError):
                    samples.land(conn, "PCHX-702", "dmm", [sample(1), sample(2)], source="auto:sample-images@3")
            self.assertEqual(samples.detail_refs(conn, "PCHX-702"), [])
            conn.execute("DROP TRIGGER fail_second")
            with conn:
                self.assertEqual(samples.land(conn, "PCHX-702", "dmm", [sample(1), sample(2)],
                                              source="auto:sample-images@4"), 2)
                self.assertEqual(samples.land(conn, "PCHX-702", "dmm", [sample(3)],
                                              source="auto:sample-images@5"), 0)
            self.assertEqual(samples.official_refs(conn, "PCHX-702"), [(1, sample(1)), (2, sample(2))])
            self.assertEqual(samples.sample_url(conn, "PCHX-702", 1), sample(1))
            self.assertEqual(samples.detail_refs(conn, "PCHX-702"), [{"n": 1}, {"n": 2}])
            self.assertTrue(self.spy.sample_land.called)
            with conn:
                self.assertEqual(samples.revert(conn, "auto:sample-images", "auto:sample-images@5"), 0)
                self.assertEqual(samples.revert(conn, "auto:sample-images", "auto:sample-images@4"), 2)
            self.assertFalse(samples.detail_refs(conn, "PCHX-702"))

    def test_gallery_cache_cannot_publish_to_a_redirected_parent(self):
        root = self.root / "cache"
        root.mkdir()
        other = self.root / "outside"
        other.mkdir()
        link_directory(root / "PCHX-702", other)
        cache = samples.SampleCache(root)
        download = Mock(return_value=jpeg())
        self.assertIsNone(cache.fetch("PCHX-702", 1, sample(1), download, thumb=True))
        self.assertFalse(list(other.iterdir()))
        download.assert_not_called()

    def test_only_a_fully_decoded_sample_can_be_cached_and_reused(self):
        cache = samples.SampleCache(self.root)
        raw = jpeg()
        self.assertIsNone(cache.fetch("PCHX-702", 1, sample(1), lambda _: raw[:-400], thumb=False))
        self.assertIsNone(cache.cached("PCHX-702", 1, thumb=False))
        self.assertTrue(cache.failed_recently("PCHX-702", 1))
        download = Mock(side_effect=[None, raw])
        self.assertIsNone(cache.fetch("PCHX-702", 2, sample(2), download, thumb=False))
        self.assertFalse(cache.failed_recently("PCHX-702", 2))
        thumb = cache.fetch("PCHX-702", 2, sample(2), download, thumb=True)
        with Image.open(thumb) as image:
            self.assertEqual(image.size, (640, 313))
        self.assertEqual(cache.fetch("PCHX-702", 2, sample(2), download, thumb=False).read_bytes(), raw)
        self.assertEqual(download.call_count, 2)
        self.assertTrue(self.spy.sample_preview.called)

    def test_cover_choice_keeps_orientation_and_official_dvd_preference(self):
        from peach import cover_review
        rng = random.Random(1103454)
        pool = [Image.new("RGB", size) for size in [(400, 640), (820, 420), (420, 820), (1680, 920), (640, 640)]]
        urls = ["https://pics.dmm.co.jp/mono/movie/adult/pchx00702/pchx00702pl.jpg",
                "https://pics.dmm.co.jp/digital/video/pchx00702/pchx00702pl.jpg", sample(1)]
        with patch.object(cover_review, "_panels", return_value=None):
            for _ in range(192):
                args = (rng.choice(pool), rng.choice([None, *pool]),
                        covers.Candidate("dmm", rng.choice(urls), kind=rng.choice(["cover", "product", "preview"])),
                        rng.choice(urls))
                with patch.object(native_stream, "extension", return_value=None):
                    expected = cover_review.preferred(*args)
                self.assertEqual(cover_review.preferred(*args), expected)
        self.assertTrue(self.spy.cover_preferred.called)

    def test_route_pruning_and_stage_order_use_only_sources_selected_for_that_movie(self):
        from peach import metadata_routes as routes
        rng = random.Random(1103455)
        groups = [("PCHX-702", ""), ("MIDE-117", ""), ("SIRO-517", ""),
                  ("FC2-PPV-1516191", ""), ("010123_001", "1pondo"), ("010123_001", ""),
                  ("SYN-103", ""), ("ABW-358", "Prestige"), ("", "")]

        def plan(code, hint, chain):
            planned = routes.route_for_code(code, hint)
            stages = routes.stages_for_chain(chain)
            return planned, stages, [routes.stage_members(k, chain) for k in stages]

        for _ in range(192):
            code, hint = rng.choice(groups)
            chain = list(routes.ROUTES[routes.classify(code, hint)])
            rng.shuffle(chain)
            with patch.object(native_stream, "extension", return_value=None):
                expected = plan(code, hint, chain)
            self.assertEqual(plan(code, hint, chain), expected)
        self.assertTrue(self.spy.source_plan.called)

    def test_scraping_dashboard_matches_public_rows_and_never_calls_a_provider_for_unknown_codes(self):
        from types import SimpleNamespace
        contract = SimpleNamespace(follow_secrets_root=self.root)
        with patch.object(web_scraping.browser_transport, "interactive_browser", return_value=None):
            with patch.object(native_stream, "extension", return_value=None):
                expected = web_scraping.q_scraping(contract, {})
            current = web_scraping.q_scraping(contract, {})
        self.assertEqual(current, expected)
        self.assertTrue(self.spy.source_public.called)
        self.assertFalse(any({"cookie", "secret", "api_key", "cookies_text"} & row.keys()
                             for row in current["sources"]))
        from peach.repository import LedgerDatabase
        contract.database = LedgerDatabase(fresh_ledger(self.root))
        contract.scraping_cover_job = Mock()
        with self.assertRaises(ValueError):
            web_scraping.w_scraping_cover(contract, {"code":"PCHX-702"})
        contract.scraping_cover_job.start_result.assert_not_called()
        self.assertTrue(self.spy.cover_member.called)

    def test_verified_artwork_will_only_be_refreshed_after_the_source_window(self):
        from types import SimpleNamespace
        from peach import cover_review, cover_source_sweep
        target = self.root / "covers" / "PCHX-702.jpg"
        target.parent.mkdir()
        target.write_bytes(jpeg())
        contract = SimpleNamespace(cover_root=target.parent, candidate_root=self.root,
                                   follow_secrets_root=self.root / "secrets", follow_sources_root=self.root)
        for age in (1, 86399, 86400, 120000):
            prior = {"sources":{"dmm":{"checked_at":1000}}, "complete": True}
            provider = Mock()
            provider.transport.inner.requests = 0
            provider.transport.inner.bytes = 0
            with patch.object(web_scraping.time, "time", return_value=1000 + age), \
                    patch.object(cover_source_sweep, "background_provider", return_value=provider), \
                    patch.object(cover_review, "review_status", return_value=prior), \
                    patch.object(cover_source_sweep, "review_file", return_value=(False, prior)) as fetch:
                result = web_scraping._fetch_cover(contract, "PCHX-702")
                self.assertEqual(fetch.call_args.kwargs["refresh"], age >= 86400)
                self.assertEqual("raw_sha256" in result, age < 86400)
                self.assertTrue(result["ok"])
                provider.close.assert_called_once()
        self.assertTrue(self.spy.cover_refresh.called)


class CollectionPage(unittest.TestCase):
    @desktop_playback
    def test_original_scraping_and_detail_pages_reuse_a_verified_cover_and_local_sample_gallery(self):
        from types import SimpleNamespace
        import time
        from peach import cover_source_sweep, link_marks, settings_file
        from support.native_stream import playback_sample
        from tests.test_web_e2e import offline_attempts

        server, movie = playback_sample(self)
        code = "PCHX-702"
        config = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(server.data)})
        self.assertEqual(config.data_root, server.data)
        root = config.directory("generated")
        # 跟原路由冒烟一致。给离线站标缓存填入测试图，不向站点请求 favicon。
        marks = root / "site-marks"
        marks.mkdir(parents=True, exist_ok=True)
        logo = (Path(__file__).resolve().parents[1] / "resources" / "peach-logo.png").read_bytes()
        for spec in access.SOURCES.values():
            if spec["login"]:
                link_marks.cached_path(marks, spec["login"]).write_bytes(logo)
        contract = SimpleNamespace(cover_root=root / "covers", candidate_root=root,
                                   follow_secrets_root=config.directory("secrets"),
                                   follow_sources_root=config.directory("sources"))
        with closing(sqlite3.connect(server.db)) as conn, conn:
            conn.execute("UPDATE asset SET code=?,catalog_title='海岸记录',studio='Peach Demo',"
                         "release_date='2025-01-08' WHERE id=1", (code,))
            other = sample(1).replace('pchx00702', 'syn00702')
            self.assertEqual(samples.land(conn, code, "dmm", [other, sample(1), sample(2)],
                                          source="auto:sample-images@72"), 2)
            self.assertEqual(samples.official_refs(conn, code), [(1, sample(1)), (2, sample(2))])
        cache = samples.SampleCache(root / "sample-cache")
        for n, width in ((1, 880), (2, 1020)):
            self.assertIsNotNone(cache.fetch(code, n, sample(n), lambda _, width=width: jpeg((width, 560)),
                                              thumb=False))

        art = jpeg((1600, 1000))
        def fixture(_provider, requested, *, checkpoint, **_):
            self.assertEqual(requested, code)
            sites = {"dmm": {"checked_at": time.time(), "status":"found"}}
            checkpoint(sites)
            chosen = covers.Candidate("dmm", "https://pics.dmm.co.jp/fixture.jpg")
            return cover_source_sweep.SweepResult((chosen,), sites, True)
        with patch.object(cover_source_sweep, "collect_sources", side_effect=fixture), \
                patch.object(covers, "_fetch", return_value=art) as fetch:
            first = web_scraping._fetch_cover(contract, code)
            self.assertTrue(first["ok"], first)
            self.assertTrue(first["complete"])
            self.assertEqual(fetch.call_count, 1)
        cover = contract.cover_root / (code + ".jpg")
        self.assertEqual(cover.read_bytes(), art)
        for action in ("source-cover", "source-reopen"):
            server.visit(action, released=movie)
            self.assertEqual(cover.read_bytes(), art)
            self.assertEqual(offline_attempts((server.root / "serve.log").read_text(encoding="utf-8"), server.proxy), [])
            with closing(sqlite3.connect(server.db)) as conn:
                self.assertEqual(samples.detail_refs(conn, code), [{"n": 1}, {"n": 2}])
                self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
