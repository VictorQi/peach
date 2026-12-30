"""从识别到登记，只有用户选中的来源才进入临时账本。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, wants, web_follow as view
from peach.follow_discovery import Discovery
from peach.follow_store import FollowStore
from peach.user_messages import UserInterruptedError, UserValueError
from peach.web_contract import WebContract, dispatch_api_get, dispatch_api_post
from support.ledger import fresh_ledger
from support.native_stream import media_server, playback_module
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_authors


def source(app, **body):
    return dispatch_api_post(app, "/api/follow/source", body)


STAMP = datetime(2026, 8, 8, tzinfo=timezone.utc)
ADDRESS = "https://simpcity.cr/threads/moonlight-art.4242/"


class RegistrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def compare(self, scenario):
        results = []
        for engine in (None, self.spy):
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(native_stream, "extension", return_value=engine),
            ):
                base = Path(folder)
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
                try:
                    with patch.object(view, "build_connector", side_effect=AssertionError("unexpected network")):
                        results.append(scenario(app))
                    with app.database.read_connection() as db:
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*results)

    def test_resolve_once_per_identity_while_direct_links_stay_separate_from_search_names(self):
        def scenario(app):
            with app.database.write_transaction() as db:
                store = FollowStore(lambda: db)
                for i in range(128):
                    store.register(
                        provider="iwara",
                        ref=f"creator{i}",
                        label=f"Name {i}",
                        url="https://site.example/",
                        moment=STAMP,
                    )
            lines = [
                "Sky Lake",
                "  Sky Lake  ",
                ADDRESS,
                "https://simpcity.cr/threads/different-title.4242/",
                "https://river.fanbox.cc/",
                "https://kemono.cr/fanbox/user/4242",
                "https://rule34.xxx/index.php?page=post&s=list&tags=NightStudio",
                "https://rule34.xxx/index.php?page=post&s=list&tags=nightstudio",
            ]
            ticks = []
            with (
                patch.object(view, "discover", return_value=Discovery("Sky Lake", external_searches=())) as search,
                patch.object(
                    view, "_source_payload", side_effect=AssertionError("full profile during identification")
                ),
            ):
                results = view.w_follow_resolve(
                    app, {"lines": lines}, progress=lambda **update: ticks.append(update)
                )["results"]
                search.assert_called_once()
                self.assertEqual(search.call_args.args[0], "Sky Lake")
            self.assertEqual([row["line"] for row in results], [lines[i] for i in (0, 2, 4, 5, 6)])
            self.assertEqual(
                [row["candidates"][0]["ref"] for row in results[1:]], ["4242", "river", "fanbox/4242", "nightstudio"]
            )
            self.assertEqual(ticks[-1]["checked"], ticks[-1]["total"])
            with app.database.read_connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM follow_source").fetchone()[0], 128)
            return results

        self.compare(scenario)
        self.assertTrue(self.spy.follow_candidates.called)
        self.assertTrue(self.spy.follow_source_keys.called)

    def test_cancel_between_providers_stops_before_the_next_request(self):
        def scenario(app):
            calls = []

            def discover(line, **kwargs):
                for position, provider in enumerate(("iwara", "fanbox")):
                    kwargs["on_progress"](provider, position, 2)
                    calls.append(provider)
                return Discovery(line, external_searches=())

            with patch.object(view, "discover", side_effect=discover), self.assertRaises(UserInterruptedError):
                view.w_follow_resolve(app, {"lines": ["Sky Lake"]}, progress=lambda **fields: fields["checked"] == 0)
            self.assertEqual(calls, ["iwara"])
            return calls

        self.compare(scenario)

    def test_resolution_checkpoints_skip_completed_searches_and_keep_the_current_order(self):
        def scenario(app):
            calls = []
            checkpoints = []

            def discover(line, **_kwargs):
                calls.append(line)
                return Discovery(line, external_searches=())

            def stop(**row):
                checkpoints.append(row)
                return False

            lines = ["riverlight", "moonlight", ADDRESS]
            with patch.object(view, "discover", side_effect=discover):
                with self.assertRaises(UserInterruptedError):
                    view.w_follow_resolve(app, {"lines": lines}, checkpoint=stop)
                self.assertEqual(calls, ["riverlight"])
                previous = checkpoints[0]
                previous["results"].append({"kind": "term", "line": "other-job", "candidates": []})
                previous["results"].append({"kind": "term", "line": "moonlight", "failures": {"offline": "retry"}})
                result = view.w_follow_resolve(app, {"lines": lines}, resume_state=previous)
            self.assertEqual(calls, ["riverlight", "moonlight"])
            self.assertEqual([row["line"] for row in result["results"]], lines)
            with patch.object(view, "discover", side_effect=AssertionError("over limit")):
                for invalid in ([None], [ADDRESS] * 41, "", ["   "], [True], {}):
                    with self.subTest(lines=type(invalid)), self.assertRaises(ValueError):
                        view.w_follow_resolve(app, {"lines": invalid})
            return result

        self.compare(scenario)

    def test_delayed_registration_preserves_disabled_state_profile_and_existing_author_links(self):
        def scenario(app):
            with app.database.write_transaction() as db:
                store = FollowStore(lambda: db)
                fields = dict(provider="iwara", url="https://example.invalid/lake", moment=STAMP)
                identity = store.register(
                    **fields,
                    ref="LAKE",
                    label="Lake",
                    metadata={"origin": "manual", "official_links": [{"handle": "moon"}]},
                )
                store.set_enabled(identity, False, moment=STAMP)
                result = store.register(
                    **fields, ref="lake", label="Lake studio", metadata={"author_key": "name:lake"}
                )
                self.assertEqual(identity, result)
                row = db.execute("SELECT ref,label,enabled,metadata_json FROM follow_source").fetchone()
                self.assertEqual(row[:3], ("lake", "Lake studio", 0))
                self.assertEqual(
                    json.loads(row[3]),
                    dict(origin="manual", official_links=[{"handle": "moon"}], author_key="name:lake"),
                )
                return row[:3]

        self.compare(scenario)
        self.assertTrue(self.spy.follow_register.called)

    def test_resolved_candidate_reflects_registration_without_a_second_discovery(self):
        def scenario(app):
            response = dispatch_api_post(app, "/api/follow/resolve", dict(background=True, lines=[ADDRESS]))
            app.follow_resolve_job.thread.join(5)

            def is_known():
                state = dispatch_api_get(app, "/api/follow/resolve", {})
                self.assertEqual(state["job_id"], response["job_id"])
                self.assertEqual(state["status"], "complete")
                return state["results"][0]["candidates"][0]["known"]

            self.assertFalse(is_known())
            added = source(app, url=ADDRESS, defer_check=True)
            self.assertTrue(added["checked"]["deferred"])
            self.assertTrue(is_known())
            source(app, action="remove", id=added["source"])
            self.assertFalse(is_known())
            return added["provider"], added["ref"]

        self.compare(scenario)

    def test_only_one_conflicting_click_commits_and_a_reused_row_rejects_the_old_page(self):
        def scenario(app):
            ref = source(app, url=ADDRESS, defer_check=True)["source"]
            key = view.q_follow(app, {"summary": "1"})["sources"][0]["source_key"]
            for invalid in (True, False, 0, -1, 2**63, 1.0, "1"):
                for action in ("remove", "enabled"):
                    with self.assertRaises(ValueError):
                        source(app, action=action, id=invalid, enabled=False)
            barrier = Barrier(2)

            def toggle(_index):
                barrier.wait(timeout=5)
                try:
                    source(app, action="enabled", id=ref, enabled=False, source_key=key, expected=True)
                    return "ok"
                except UserValueError as error:
                    self.assertEqual(error.status_code, 409)
                    return "conflict"

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(toggle, [0, 1])), ["conflict", "ok"])
            source(app, action="remove", id=ref, source_key=key, expected=False)
            new = source(app, url="https://simpcity.cr/threads/sunrise.4243/", defer_check=True)["source"]
            self.assertEqual(ref, new)
            with self.assertRaises(UserValueError) as stale:
                source(app, action="remove", id=ref, source_key=key, expected=True)
            self.assertEqual(stale.exception.status_code, 409)
            rows = view.q_follow(app, {"summary": "1"})["sources"]
            self.assertEqual([(s["ref"], s["enabled"]) for s in rows], [("4243", True)])
            return new

        self.compare(scenario)
        self.assertTrue(self.spy.follow_change_source.called)

    def test_removal_keeps_want_snapshots_under_both_foreign_key_settings_even_on_rowid_reuse(self):
        for engine in (None, self.spy):
            for enabled in (0, 1):
                with (
                    self.subTest(foreign_keys=enabled, native=engine is not None),
                    tempfile.TemporaryDirectory() as tmp,
                    patch.object(native_stream, "extension", return_value=engine),
                    closing(sqlite3.connect(fresh_ledger(Path(tmp)))) as db,
                    db,
                ):
                    db.row_factory = sqlite3.Row
                    db.execute("PRAGMA foreign_keys=" + str(enabled))
                    store = FollowStore(lambda: db)

                    def seed(ref, store=store):
                        owner = store.register(
                            provider="iwara", ref=ref, url="https://example.invalid/" + ref, label=ref
                        )
                        item = db.execute(
                            "INSERT INTO follow_item(source_id,external_id,title,release_key,first_seen_at,last_seen_at)"
                            " VALUES(?,?,?,?,?,?)",
                            (owner, ref, ref, ref, "2026-01-01", "2026-01-01"),
                        ).lastrowid
                        return owner, item

                    owner, item = seed("First")
                    wants.add_follow(db, item)
                    store.record_playback(item)
                    db.execute("SAVEPOINT removal")
                    store.remove_source(owner)
                    db.execute("ROLLBACK TO removal")
                    db.execute("RELEASE removal")
                    self.assertEqual(db.execute("SELECT follow_item_id FROM want_item").fetchone()[0], item)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM follow_playback").fetchone()[0], 1)
                    store.remove_source(owner)
                    self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                    _second, reused = seed("Second")
                    self.assertEqual(reused, item)
                    snapshot = db.execute(
                        "SELECT w.title,w.follow_item_id,i.title FROM want_item w LEFT JOIN follow_item i ON w.follow_item_id=i.id"
                    ).fetchone()
                    self.assertEqual(tuple(snapshot), ("First", None, None))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM follow_playback").fetchone()[0], 0)


def local_source_icon(data):
    from PIL import Image
    from peach import follow_assets

    path = follow_assets.cache_path(data / "generated" / follow_assets.ROOT_NAME, "icons", "simpcity")
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (48, 48), (31, 117, 64)).save(path, format="PNG")


class OriginalSource(unittest.TestCase):
    @desktop_playback
    def test_legacy_page_discovers_adds_and_disables_a_source_without_fetching_the_content(self):
        from tests.test_web_e2e import offline_attempts

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        local_source_icon(server.data)
        with catalog_server({}, installer=install_authors) as paths:
            server.visit("follow-register")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(
                db.execute("SELECT provider,ref,enabled,last_checked_at FROM follow_source").fetchall(),
                [("simpcity", "4242", 0, None)],
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
