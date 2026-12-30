"""从站点商品栏到尚未入库的新作。每次只使用当前临时账本和回放页面。"""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import feeds, native_stream, resource_search, wants, web_feeds as view
from peach.http import HttpResponse
from peach.repository import LedgerDatabase
from peach.user_messages import UserInterruptedError
from peach.web_contract import WebContract
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_module, playback_sample
from support.native_release import catalog_server, install_news
from tests.test_feeds import dmm_works

URL = "https://javdb.com/actors/Lake1"
NUMBERS = [
    ("SSIS-950C", "SSIS-950C"),
    ("ABP-123A", "ABP-123A"),
    ("TEST-0085B", "TEST-085B"),
    ("IBW-483Z", "IBW-483Z"),
    ("MCDV-024", "MCDV-024"),
    ("MCDV-24", "MCDV-24"),
    ("092415_001", "092415_001"),
    ("092415-001", "092415-001"),
    ("FC2-PPV-1812235", "FC2-PPV-1812235"),
    ("FC2-123456", "FC2-PPV-123456"),
    ("865TEST03201", "865TEST-3201"),
    ("MXDLP-0343", "MXDLP-343"),
    ("PXNH-22", "PXNH-022"),
    ("T28-612", "T28-612"),
    ("HEYZO-0420", "HEYZO-0420"),
    ("N0762", "n0762"),
    ("TEST-030-CD1", None),
    ("MCSR-640-02", None),
    ("PCHX-702.mp4", None),
    ("BAD-001 ABC-004", None),
    ("230321-012-X", None),
    ("FC2-PPV-123456-CD1", None),
    ("", None),
]


def card(key, product):
    return (
        f'<a href="/v/{key}" class="box" title="x">'
        f'<div class="video-title"><strong>{product}</strong> TEST-999 edition</div>'
        '<div class="meta">2026-11-03</div></a>'
    )


def news_sources(db):
    from peach import feeds

    for who, title in [("Lake1", "Lake Editions"), ("Hill2", "Hill Editions")]:
        feeds.add_source(db, url="https://javdb.com/actors/" + who, name=title)


class ProductPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def compare(self, scenario):
        outcomes = []
        self.spy = Mock(wraps=self.module)
        for engine in (None, self.spy):
            with (
                tempfile.TemporaryDirectory() as directory,
                patch.object(native_stream, "extension", return_value=engine),
            ):
                connection = LedgerDatabase(fresh_ledger(Path(directory)))
                with connection.write_transaction() as db:
                    news_sources(db)
                    outcomes.append(scenario(db))
                    self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(*outcomes)

    def test_official_numbers_keep_product_letters_edition_and_date_separator_through_the_want_list(self):
        def scenario(db):
            page = "".join(card(i, p) for i, (p, _) in enumerate(NUMBERS))
            actor = feeds.parse_javdb_actor(page, URL)
            works = dmm_works(
                *[(f"content{i}", raw, "2026-07-01", False, ["Example"]) for i, (raw, _) in enumerate(NUMBERS)]
            )
            dmm = feeds.parse_dmm_actress(
                replace(works, works=tuple(replace(w, title="TEST-999 edition") for w in works.works))
            )
            self.assertEqual([e.code for e in actor.entries], [expected for _, expected in NUMBERS])
            self.assertEqual([e.code for e in dmm.entries], [expected for _, expected in NUMBERS])
            result = []
            for raw, expected in NUMBERS:
                if not raw:
                    continue
                source = db.execute(
                    "INSERT INTO feed_discovery(code,discovered_at) VALUES(?,'2026-11-01')", (raw,)
                ).lastrowid
                with self.subTest(raw=raw):
                    if expected:
                        self.assertEqual(resource_search.query_code(raw), expected)
                        item = wants.add_feed(db, source)
                        self.assertEqual(item["code"], expected)
                        result.append((item["code"], item["code_key"]))
                    else:
                        with self.assertRaises(ValueError):
                            resource_search.query_code(raw)
                        with self.assertRaises(ValueError):
                            wants.add_feed(db, source)
            return result

        self.compare(scenario)
        self.assertTrue(self.spy.feed_cards.called)

    def test_bad_cards_cannot_use_the_next_card_even_when_there_are_other_numbers_in_the_title(self):
        def scenario(db):
            normal = card("Alpha", "ABP-123A")
            partial = normal.split('<div class="meta">')[0]
            date_only = normal.replace("<strong>ABP-123A</strong>", "")
            mixed = normal.replace(
                '<a href="/v/Alpha" class="box"', "<a class='highlight box' href='/v/Beta'"
            ).replace("TEST-999", "Lake &amp; Hill")
            parsed = feeds.parse_javdb_actor(
                partial + f"<!--{normal}--><script>{normal}</script>" + date_only + mixed, URL
            )
            self.assertEqual(
                [(e.item_key, e.code, e.title) for e in parsed.entries],
                [("/v/Beta", "ABP-123A", "ABP-123A Lake & Hill edition")],
            )
            for broken in (
                partial,
                date_only,
                normal.replace("Alpha", "A/B"),
                normal.replace("</strong>", "</strong><strong>X</strong>"),
            ):
                self.assertIsNone(feeds.parse_javdb_actor(broken, URL))
            header = "<span class='actor-section-name'>Lake</span><span class='section-meta'>0 部影片</span>"
            self.assertEqual(feeds.parse_javdb_actor(header, URL), feeds.ParsedFeed("Lake", ()))
            self.assertIsNone(feeds.parse_javdb_actor(header.replace("0 部影片", "101 部影片"), URL))
            self.assertIsNone(feeds.parse_javdb_actor("<div></div>" * 51000 + normal, URL))
            self.assertEqual(len(feeds.parse_javdb_actor(normal * 201, URL).entries), 200)
            return parsed

        self.compare(scenario)

    def test_page_conflicts_do_not_consume_the_source_key_and_can_be_corrected_after_a_retry(self):
        def scenario(db):
            source = db.execute("SELECT * FROM feed_source WHERE id=1").fetchone()
            data = [
                ("A", "SSIS-950C"),
                ("A", "SSIS-950"),
                ("B", ""),
                ("B", "TEST-100"),
                ("B", "TEST-0100"),
                ("C", "MCSR-640-02"),
                ("D", "ABP-123A"),
            ]
            page = feeds.parse_javdb_actor("".join(card(*row) for row in data), URL)
            with patch.object(feeds, "seen_keys", side_effect=AssertionError("unbounded item scan")):
                outcome = feeds.poll(db, source, page)
            self.assertEqual([code for _, code in outcome["created"]], ["TEST-100", "ABP-123A"])
            self.assertEqual((outcome["fresh"], outcome["without_code"], outcome["conflicts"]), (3, 1, 1))
            self.assertEqual(feeds.poll(db, source, page)["fresh"], 0)
            resolved = feeds.parse_javdb_actor(card("A", "SSIS-950C"), URL)
            self.assertEqual([code for _, code in feeds.poll(db, source, resolved)["created"]], ["SSIS-950C"])
            self.assertEqual(
                [r[0] for r in db.execute("SELECT item_key FROM feed_item ORDER BY id")],
                ["/v/D", "/v/C", "/v/B", "/v/A"],
            )
            other = db.execute("SELECT * FROM feed_source WHERE id=2").fetchone()
            different = feeds.parse_javdb_actor(card("A", "SSIS-950") + card("B", "ABP-123A"), URL)
            self.assertEqual([code for _, code in feeds.poll(db, other, different)["created"]], ["SSIS-950"])
            return [tuple(r) for r in db.execute("SELECT source_id,item_key,code FROM feed_item ORDER BY id")]

        self.compare(scenario)
        self.assertTrue(self.spy.feed_fresh.called)
        self.assertTrue(self.spy.feed_existing.called)

    def test_a_page_has_a_bounded_followup_batch_and_keeps_the_remaining_shells(self):
        def scenario(db):
            source = db.execute("SELECT * FROM feed_source WHERE id=1").fetchone()
            page = feeds.parse_javdb_actor("".join(card(i, "PCHX-" + str(100 + i)) for i in range(300)), URL)
            outcome = feeds.poll(db, source, page)
            self.assertEqual(outcome["seen"], 200)
            self.assertEqual(outcome["fresh"], 200)
            self.assertEqual([code for _, code in outcome["created"]], ["PCHX-" + str(i) for i in range(100, 120)])
            self.assertEqual(db.execute("SELECT count(*) FROM feed_discovery").fetchone()[0], 200)
            self.assertEqual(feeds.poll(db, source, page)["created"], [])
            return outcome

        self.compare(scenario)


class FeedRound(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = WebContract(
            fresh_ledger(self.root),
            cover_root=self.root / "covers",
            candidate_root=self.root / "generated",
            follow_secrets_root=self.root / "secrets",
            follow_state_root=self.root / "state",
            follow_shared_root=self.root / "shared",
            follow_sources_root=self.root / "sources",
        )
        self.addCleanup(self.app.stop_background_jobs)
        self.app.followups.stop()
        with self.app.database.write_transaction() as db:
            news_sources(db)
        self.transport = Mock()
        self.started = self.enterContext(patch.object(view, "_transport", return_value=self.transport))
        self.request = self.enterContext(patch.object(view, "fetch", return_value=HttpResponse(304, {}, b"", URL)))
        self.original_plan = view._plan_followups
        self.plan = self.enterContext(patch.object(view, "_plan_followups", return_value=([], False)))
        self.enterContext(patch.object(view, "_cooling_until", return_value=None))
        self.search = self.enterContext(patch.object(view.web_wants, "start_search"))

    def test_bad_selection_must_not_fetch_every_source_or_start_background_work(self):
        for sources in (True, 1, "1", None, {}, [], [True], [0], [-3], [1.0], [1, 2**63], [1, "2"]):
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                view.w_feed_check(self.app, dict(automatic=True, sources=sources))
        for key in ("automatic", "background", "all", "source"):
            with self.assertRaises(ValueError):
                view.w_feed_check(self.app, {key: "1"})
        self.started.assert_not_called()
        self.request.assert_not_called()
        self.search.assert_not_called()
        self.plan.assert_not_called()
        with self.app.database.write_transaction() as db:
            feeds.set_enabled(db, 1, False)
        report = view.w_feed_check(self.app, {"sources": [1, 1]})
        self.assertEqual([row["source"] for row in report["results"]], [1])
        self.assertTrue(report["results"][0]["not_modified"])
        self.request.assert_called_once()
        self.transport.close.assert_called_once()

    def test_one_source_never_starts_other_sources_or_searches_even_after_removal(self):
        self.plan.side_effect = self.original_plan
        scrape = self.enterContext(patch.object(view.web_wants, "start_scrape"))
        with self.app.database.write_transaction() as db:
            feeds.create_shell(db, "TEST-491", source_id=2)
        for selection in (dict(sources=[1]), dict(sources=[3], automatic=True)):
            report = view.w_feed_check(self.app, selection)
            self.app.feed_job.thread.join(5)
            self.assertFalse(report["stock"])
            self.assertEqual(report["followups"], [])
        scrape.assert_not_called()
        self.search.assert_not_called()
        self.request.assert_called_once()
        self.request.return_value = HttpResponse(200, {}, card("A", "SSIS-950C").encode(), URL)
        result = view.w_feed_check(self.app, dict(sources=[1]))
        self.assertEqual([row["key"] for row in result["followups"]], ["feed-scrape:SSIS-950C"])
        self.assertFalse(result["stock"])

    def test_a_recovered_request_keeps_only_the_same_source_identity_and_its_previous_results(self):
        old = view._check_sources(self.app, {}, dict(source_ids=[1, 2]))
        self.assertEqual(
            [r["id"] for r in view._check_sources(self.app, {"sources": [1]}, dict(source_ids=[1, 2]))], [1]
        )
        previous = dict(
            source_ids=[1, 2],
            source_versions={str(r["id"]): view._feed_version(r) for r in old},
            results=[dict(source=1, ok=True, codes=["TEST-901"]), dict(source=2, ok=True, codes=["TEST-902"])],
        )
        with self.app.database.write_transaction() as db:
            feeds.remove_source(db, 2)
            replacement = feeds.add_source(db, url="https://javdb.com/actors/New3")
            self.assertEqual(replacement, 2)
        job = Mock()
        job.snapshot.return_value = previous
        with patch.object(self.app, "feed_job", job):
            result = view._execute_check(self.app, {}, "original")
        self.assertEqual([row["source"] for row in result["results"]], [1])
        self.assertEqual((result["checked"], result["added"]), (1, 1))
        self.assertEqual(self.plan.call_args.args[1], ["TEST-901"])
        self.request.assert_not_called()

    def test_cancel_before_first_checkpoint_or_between_pages_never_keeps_a_transport(self):
        job = Mock()
        job.snapshot.return_value = {}
        job.checkpoint.return_value = False
        with patch.object(self.app, "feed_job", job), self.assertRaises(UserInterruptedError):
            view._execute_check(self.app, dict(all=True), "stop-now")
        self.started.assert_not_called()
        job.checkpoint.side_effect = [True, False]
        with patch.object(self.app, "feed_job", job), self.assertRaises(UserInterruptedError):
            view._execute_check(self.app, dict(all=True), "stop-later")
        self.request.assert_called_once()
        self.transport.close.assert_called_once()
        self.plan.assert_not_called()

    def test_delayed_response_cannot_reactivate_a_disabled_source_or_create_a_discovery(self):
        def stop(transport, url, **kwargs):
            with self.app.database.write_transaction() as db:
                feeds.set_enabled(db, 1, False)
            return HttpResponse(200, {}, card("Stopped", "TEST-007").encode(), url)

        self.request.side_effect = stop
        result = view.w_feed_check(self.app, dict(sources=[1]))
        self.assertTrue(result["results"][0]["changed"])
        self.assertEqual(result["added"], 0)
        with self.app.database.read_connection() as db:
            self.assertEqual(
                tuple(db.execute("SELECT enabled,last_fetched_at FROM feed_source WHERE id=1").fetchone()), (0, None)
            )
            self.assertEqual(db.execute("SELECT count(*) FROM feed_item").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM feed_discovery").fetchone()[0], 0)
        self.transport.close.assert_called_once()

    def test_only_this_dmm_page_is_compared_before_asking_for_unseen_product_numbers(self):
        from tests.test_metadata_dmm import catalogue, listed

        with self.app.database.write_transaction() as db:
            source = feeds.add_source(db, url=feeds.dmm_actress_url("1061586"))
            for code in ["mide00001", *(f"prior{n}" for n in range(500))]:
                feeds.record_entry(db, source, feeds.FeedEntry(code, code), code=None)
        page = [listed("ssis00950c"), listed("mide00001"), listed("ssis00950c")]
        provider = catalogue({0: (page, True, 550)}, {"ssis00950c": "SSIS-950C"})
        self.started.return_value = provider
        with patch.object(feeds, "seen_keys", wraps=feeds.seen_keys) as seen:
            report = view.w_feed_check(self.app, dict(sources=[source]))
        self.assertEqual([call[:2] for call in provider.calls], [("list", 0), ("codes", ["ssis00950c"])])
        self.assertEqual(report["results"][0]["codes"], ["SSIS-950C"])
        self.assertEqual(seen.call_args.args[1:], (source, ["ssis00950c", "mide00001"]))

    def test_a_source_paused_between_a_dmm_page_and_its_product_query_stays_paused(self):
        from tests.test_metadata_dmm import catalogue, listed

        with self.app.database.write_transaction() as db:
            source = feeds.add_source(db, url=feeds.dmm_actress_url("1061586"))
        provider = catalogue({0: ([listed("ssis00950c")], False, 1)}, {"ssis00950c": "SSIS-950C"})

        def pause(*args, **kwargs):
            with self.app.database.write_transaction() as db:
                feeds.set_enabled(db, source, False)
            return provider(*args, **kwargs)

        self.started.return_value = pause
        report = view.w_feed_check(self.app, dict(sources=[source]))
        self.assertTrue(report["results"][0]["changed"])
        self.assertEqual([call[0] for call in provider.calls], ["list"])
        with self.app.database.read_connection() as db:
            self.assertFalse(db.execute("SELECT id FROM feed_item WHERE source_id=?", (source,)).fetchall())

    def test_changing_only_the_interval_preserves_a_disabled_schedule(self):
        from peach.follow_scheduler import FEED_JOB_ID, FollowScheduleConfig, FollowUpdateScheduler

        self.app.feed_scheduler = FollowUpdateScheduler(
            self.root / "schedule",
            lambda: {"ok": True},
            available=True,
            job_id=FEED_JOB_ID,
            filename="feed-schedule.json",
            default=FollowScheduleConfig(True, 360),
        )
        view.w_feed_schedule(self.app, dict(enabled=False, interval_minutes=480))
        changed = view.w_feed_schedule(self.app, dict(interval_minutes=720))
        self.assertFalse(changed["enabled"])
        empty = view.w_feed_schedule(self.app, {})
        self.assertEqual((empty["enabled"], empty["interval_minutes"]), (False, 720))
        self.assertEqual(view.w_feed_schedule(self.app, dict(enabled=True))["interval_minutes"], 720)


class OriginalFeed(unittest.TestCase):
    @desktop_playback
    def test_uncoded_videos_use_the_filename_without_changing_the_prebuilt_asset(self):
        server, _ = playback_sample(self, filename="865TEST-03201-javgg.net.mp4", subtitles=False)
        with LedgerDatabase(server.db).write_transaction() as db:
            original = [tuple(r) for r in db.execute("SELECT * FROM asset")]
            self.assertEqual(len(original), 1)
            self.assertIsNone(db.execute("SELECT code FROM asset").fetchone()[0])
            for operation in ("INSERT", "UPDATE", "DELETE"):
                db.execute(
                    f"CREATE TEMP TRIGGER block_{operation} BEFORE {operation} ON asset BEGIN SELECT RAISE(ABORT,'read only'); END"
                )
            news_sources(db)
            source = db.execute("SELECT * FROM feed_source WHERE id=1").fetchone()
            self.assertTrue(feeds.in_library(db, "865TEST-3201"))
            self.assertTrue(wants.in_library(db, "865TEST-3201"))
            self.assertFalse(feeds.in_library(db, "865TEST-3201C"))
            self.assertFalse(feeds.in_library(db, "TEST-3201"))
            report = feeds.poll(
                db,
                source,
                feeds.ParsedFeed(
                    None,
                    tuple(
                        feeds.FeedEntry(str(i), code, product_code=code)
                        for i, code in enumerate(["865TEST-03201", "865TEST-03201C", "TEST-03201"])
                    ),
                ),
            )
            self.assertEqual([code for _, code in report["created"]], ["865TEST-3201C", "TEST-3201"])
            self.assertEqual([tuple(r) for r in db.execute("SELECT * FROM asset")], original)

    @desktop_playback
    def test_original_subscriptions_check_one_actor_then_the_scheduler_checks_javdb_and_dmm(self):
        from tests.test_web_e2e import offline_attempts
        from tests.test_native_follow_fields import local_source_images
        from peach import link_marks
        from PIL import Image

        server, _ = playback_sample(self, subtitles=False)
        root = server.root
        local_source_images(server.data)
        for origin in ("https://missav.com/", "https://missav.ws/"):
            icon = link_marks.cached_path(server.data / "generated" / "site-marks", origin)
            icon.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (48, 48), (115, 129, 180)).save(icon, format="PNG")
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            news_sources(db)
            feeds.add_source(db, url=feeds.dmm_actress_url("1061586"), name="Creek Editions")
        with catalog_server({}, installer=install_news) as paths:
            server.visit("feed-check")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(
                db.execute("SELECT last_new_count FROM feed_source ORDER BY id").fetchall(), [(3,), (2,), (2,)]
            )
            self.assertEqual(
                dict(db.execute("SELECT item_key,code FROM feed_item WHERE source_id=3")),
                {"h_068mxdlp00343": "MXDLP-343", "mide00001": None, "ssis00950": "SSIS-950", "ssis00950c": "SSIS-950C"},
            )
            self.assertFalse(
                db.execute("SELECT * FROM feed_item WHERE item_key IN ('/v/Mixed','/v/incomplete')").fetchall()
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
