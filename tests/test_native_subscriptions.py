"""只订阅明确选中的人物页面。站点结果由隔离样本提供。"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import feeds, native_stream, web_feeds as view
from peach.http import HttpResponse
from peach.user_messages import UserValueError
from peach.web_contract import WebContract
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_sample, playback_module
from support.native_release import catalog_server, install_subscription_search


def application(base):
    app = WebContract(
        fresh_ledger(base),
        cover_root=base / "covers",
        candidate_root=base / "generated",
        follow_secrets_root=base / "secrets",
        follow_state_root=base / "state",
        follow_shared_root=base / "shared",
        follow_sources_root=base / "sources",
    )
    app.followups.stop()
    return app


def profile(db, name):
    return view.create_followed_performer(db, name)


def stub(db, who, number, kind="javdb"):
    db.execute(
        "INSERT INTO entity_external_ref(entity_id,provider,external_kind,external_id,metadata_json) VALUES(?,?,'performer',?,?)",
        (
            who,
            kind,
            number,
            json.dumps(dict(source="manual", record="original", uncensored=True, raw_snapshot="example.json")),
        ),
    )


def example(number, name="Lake Studio", record=""):
    tag = f'<span class="info">{record}</span>' if record else ""
    return f'<div class="box actor-box"><a href="/actors/{number}" title="{name}"><figure class="image">{tag}</figure><strong>{name}</strong></a></div>'


def choice(name, actors, **extra):
    return dict(action="follow-pages", name=name, ids=actors, **extra)


class Subscriptions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def replay(self, scenario):
        outcomes = []
        self.spy = Mock(wraps=self.module)
        for engine in (None, self.spy):
            with tempfile.TemporaryDirectory() as temp, patch.object(native_stream, "extension", return_value=engine):
                app = application(Path(temp))
                try:
                    with app.database.write_transaction() as db:
                        left = profile(db, "Lake Studio")
                        right = profile(db, "River Works")
                        stub(db, left, "A1")
                        stub(db, right, "B2")
                    with (
                        patch.object(view, "_transport", side_effect=AssertionError("unexpected transport")),
                        patch.object(view, "fetch_new_sources") as start,
                    ):
                        outcomes.append(scenario(app, start))
                    with app.database.read_connection() as db:
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*outcomes)

    def test_distinct_sites_are_independent_and_only_an_unambiguous_person_is_preselected(self):
        def scenario(app, start):
            with (
                patch.object(view, "_search_javdb") as cards,
                patch.object(view, "_search_dmm_actresses", return_value={"70001": "Lake Studio"}),
            ):
                cards.return_value = example("A1") * 2 + example("C3", record="Alt") + example("X1", "Other")
                first = view.q_feed_lookup(app, {"q": "Lake Studio"})
                self.assertEqual([row["id"] for row in first["candidates"]], ["A1", "C3", "X1"])
                self.assertEqual(first["suggested"], ["A1", "C3"])
                self.assertEqual(first["candidates"][0]["held_by"]["name"], "Lake Studio")
                self.assertEqual(first["candidates"][0]["matched"], [{"id": 1, "name": "Lake Studio"}])
                self.assertEqual(len(view.q_feed_suggest(app, {"q": "Lake Studio"})["items"]), 1)
                for page in (
                    example("A1") + example("B2", record="Alt"),
                    example("A1") + example("C3"),
                    example("A1") + example("A1", "River Works"),
                ):
                    cards.return_value = page
                    self.assertEqual(view.q_feed_lookup(app, {"q": "Lake Studio"})["suggested"], [])
                keys = ("javdb:A1", "dmm:70001")
                selected = {key: first["page_versions"][key] for key in keys}
                registration = view.w_feed_source(
                    app,
                    choice(
                        "Lake Studio",
                        ["A1"],
                        dmm_ids=["70001", "70001"],
                        dmm_selection=first["dmm_selection"],
                        page_versions=selected,
                    ),
                )
                self.assertEqual(len(registration["sources"]), 2)
                start.assert_called_once_with(app, registration["sources"])
                return (registration, first["suggested"])

        self.replay(scenario)
        self.assertTrue(self.spy.feed_distinct.called)
        self.assertTrue(self.spy.feed_recommend.called)
        self.assertTrue(self.spy.feed_directory.called)
        self.assertTrue(self.spy.feed_link_source.called)

    def test_new_ownership_after_lookup_is_not_confirmed_by_an_old_selection(self):
        def scenario(app, start):
            with (
                patch.object(view, "_search_javdb", return_value=example("X1")),
                patch.object(view, "_search_dmm_actresses", return_value={}),
            ):
                response = view.q_feed_lookup(app, dict(q="Lake Studio"))
            version = response["page_versions"]["javdb:X1"]
            with app.database.write_transaction() as db:
                stub(db, 2, "X1")
            with self.assertRaises(UserValueError) as expired:
                view.w_feed_source(app, choice("Lake Studio", ["X1"], page_versions={"javdb:X1": version}))
            self.assertEqual(expired.exception.status_code, 409)
            with self.assertRaises(ValueError):
                view.w_feed_source(app, choice("Lake Studio", ["A1", "B2"]))
            self.assertEqual(view.q_feeds(app, {})["sources"], [])
            start.assert_not_called()
            return True

        self.replay(scenario)

    def test_enabling_a_saved_profile_preserves_its_original_metadata_and_conflicting_links_roll_back(self):
        def scenario(app, start):
            with app.database.read_connection() as db:
                original = db.execute(
                    "SELECT metadata_json,last_synced_at FROM entity_external_ref WHERE external_id='A1'"
                ).fetchone()
            first = view.w_feed_source(app, choice("Lake Studio", ["A1", "A1"]))
            self.assertEqual(first["sources"], [1])
            start.assert_called_once()
            with app.database.read_connection() as db:
                current = db.execute(
                    "SELECT metadata_json,last_synced_at FROM entity_external_ref WHERE external_id='A1'"
                ).fetchone()
                self.assertEqual(tuple(current), tuple(original))
            with self.assertRaises(ValueError), app.database.write_transaction() as db:
                feeds.follow_entity(db, 2, [view._actor_page("Fresh"), view._actor_page("A1")])
            with app.database.read_connection() as db:
                self.assertEqual([r[0] for r in db.execute("SELECT url FROM feed_source")], [view._actor_page("A1")])
            return first

        self.replay(scenario)

    def test_a_stale_confirmation_or_boolean_id_cannot_erase_a_replacement(self):
        def scenario(app, start):
            view.w_feed_source(app, choice("Lake Studio", ["A1"]))
            item = view.q_feeds(app, {})["sources"][0]
            for body in (
                dict(action="enabled", id=True, enabled=False),
                dict(action="remove", id=True),
                dict(action="follow", entity_id=True, enabled=False),
                dict(action="enabled", id=999, enabled=False),
            ):
                with self.subTest(body=body), self.assertRaises(ValueError):
                    view.w_feed_source(app, body)
            first = dict(id=item["id"], source_key=item["source_key"], expected=True)
            view.w_feed_source(app, {**first, "action": "enabled", "enabled": False})
            with self.assertRaises(UserValueError):
                view.w_feed_source(app, {**first, "action": "remove"})
            with app.database.write_transaction() as db:
                db.execute(
                    "INSERT INTO feed_discovery(code,discovered_at,source_id) VALUES('TEST-111','2026-11-01',?)",
                    (item["id"],),
                )
            view.w_feed_source(app, {**first, "expected": False, "action": "remove"})
            second = view.w_feed_source(app, choice("River Works", ["B2"]))
            self.assertEqual(second["sources"], [item["id"]])
            with self.assertRaises(UserValueError) as late:
                view.w_feed_source(app, {**first, "action": "remove"})
            self.assertEqual(late.exception.status_code, 409)
            self.assertEqual(
                view._check_sources(app, {"sources": [item["id"]], "source_keys": {"1": item["source_key"]}}, {}), []
            )
            with app.database.read_connection() as db:
                self.assertIsNone(db.execute("SELECT source_id FROM feed_discovery").fetchone()[0])
            return [row["name"] for row in view.q_feeds(app, {})["sources"]]

        self.replay(scenario)
        self.assertTrue(self.spy.feed_change_source.called)
        self.assertTrue(self.spy.feed_sources.called)

    def test_shared_names_do_not_lend_a_javdb_portrait_to_another_person_on_dmm(self):
        def scenario(app, start):
            with app.database.write_transaction() as db:
                stub(db, 2, "71001", kind="dmm")
            avatar = "https://c0.jdbstatic.com/avatars/a/A1.jpg"
            cards = [{"id": "A1", "record": "", "names": ["Lake Studio"], "avatar_url": avatar}]
            with (
                patch.object(view, "_search_javdb", return_value="sample"),
                patch.object(view.javdb, "search_cards", return_value=cards),
                patch.object(view, "_search_dmm_actresses", return_value={"71001": "Lake Studio"}),
            ):
                result = view.q_feed_lookup(app, dict(q="Lake Studio"))
            self.assertEqual(result["candidates"][0]["avatar_url"], avatar)
            candidate = result["dmm_candidates"][0]
            self.assertEqual(candidate["held_by"]["name"], "River Works")
            self.assertIsNone(candidate["avatar_url"])
            start.assert_not_called()
            return result["suggested"]

        self.replay(scenario)

    def test_same_digits_on_two_sites_keep_their_owners_and_only_verified_photos_are_reused(self):
        def scenario(app, start):
            with app.database.write_transaction() as db:
                stub(db, 1, "71001")
                stub(db, 2, "71001", kind="dmm")
                stub(db, 1, "71002", kind="r18dev")
            avatar = "https://c0.jdbstatic.com/avatars/a/A1.jpg"
            card = {"id": "71001", "record": "", "names": ["Lake Studio"], "avatar_url": avatar}
            numbers = dict.fromkeys(("71001", "71002", "71003"), "Lake Studio")
            with (
                patch.object(view, "_search_javdb", return_value="sample"),
                patch.object(view.javdb, "search_cards", return_value=[card]),
                patch.object(view, "_search_dmm_actresses", return_value=numbers),
            ):
                result = view.q_feed_lookup(app, dict(q="Lake Studio"))
            one, two, three = result["dmm_candidates"]
            self.assertEqual(result["candidates"][0]["held_by"]["id"], 1)
            self.assertEqual(one["held_by"]["id"], 2)
            self.assertIsNone(one["avatar_url"])
            self.assertEqual(two["held_by"]["id"], 1)
            self.assertEqual(two["avatar_url"], avatar)
            self.assertIsNone(three["avatar_url"])
            versions = result["page_versions"]
            self.assertNotEqual(versions["javdb:71001"], versions["dmm:71001"])
            with self.assertRaises(UserValueError):
                view.w_feed_source(
                    app,
                    choice(
                        "Lake Studio",
                        ["71001"],
                        dmm_ids=["71001"],
                        dmm_selection=result["dmm_selection"],
                        page_versions={k: versions[k] for k in ("javdb:71001", "dmm:71001")},
                    ),
                )
            start.assert_not_called()
            return view.q_feeds(app, {})["sources"]

        self.replay(scenario)

    def test_every_search_closes_its_transport_once_even_after_an_error(self):
        from peach.sources.javdb import SEARCH_LIMITER

        def scenario(app, start):
            for success in (True, False):

                def request(req, *args, success=success, **kwargs):
                    if not success:
                        raise OSError("local test error")
                    if "javdb.com" in req.url:
                        return HttpResponse(200, {}, example("Lake").encode(), req.url)
                    entries = {k: {"result": {"contents": []}} for k in json.loads(req.body)["variables"]}
                    return HttpResponse(200, {}, json.dumps({"data": entries}).encode(), req.url)

                jobs = []

                def make(*args, jobs=jobs, request=request):
                    transport = Mock(side_effect=request)
                    transport.inner = None
                    jobs.append(transport)
                    return transport

                with (
                    patch.object(SEARCH_LIMITER, "wait", return_value=None),
                    patch.object(view, "_transport", side_effect=make),
                ):
                    if success:
                        response = view.q_feed_lookup(app, dict(q="Lake Studio"))
                        self.assertNotIn("dmm_unavailable", response)
                        self.assertNotIn("unavailable", response)
                    else:
                        response = view.q_feed_lookup(app, dict(q="Lake Studio"))
                        self.assertIn("unavailable", response)
                        self.assertIn("dmm_unavailable", response)
                self.assertEqual(len(jobs), 2)
                for transport in jobs:
                    transport.close.assert_called_once_with()
            return True

        self.replay(scenario)


class OriginalSubscriptions(unittest.TestCase):
    @desktop_playback
    def test_suggest_add_two_sites_disable_one_and_remove_only_after_holding(self):
        from tests.test_web_e2e import offline_attempts
        from tests.test_native_follow_cycle import local_source_images

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        with catalog_server({}, installer=install_subscription_search) as paths:
            server.visit("feed-subscribe")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT kind,enabled FROM feed_source").fetchall(), [("dmm-actress", 1)])
            self.assertEqual(
                db.execute(
                    "SELECT provider,external_id FROM entity_external_ref WHERE external_kind='performer' ORDER BY provider"
                ).fetchall(),
                [("dmm", "71001"), ("javdb", "Lake1")],
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
