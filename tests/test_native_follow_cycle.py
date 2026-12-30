"""检查指定范围、按来源定时检查与暂停后恢复。所有来源均为本机替身。"""

from datetime import datetime, timedelta, timezone
from contextlib import closing
from pathlib import Path
import random
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from peach import native_stream, web_follow as view
from peach.follow_check import plan_check
from peach.follow_scheduler import FollowUpdateScheduler, FollowScheduleConfig, FollowScheduleStore
from peach.follow_sources import SourceFetch
from peach.follow_store import FollowStore
from peach.user_messages import UserInterruptedError
from peach.web_contract import WebContract
from support.ledger import fresh_ledger
from support.native_stream import playback_sample, playback_module
from support.conditions import desktop_playback
from support.native_release import catalog_server, install_cycle


def cycle_sources(db):
    from peach.follow_store import FollowStore

    store = FollowStore(lambda: db)
    for i, name in enumerate(["Lake Studio", "Hill Studio"]):
        ref = f"cycle{i}"
        store.register(provider="iwara", ref=ref, label=name, url=f"https://example.invalid/{ref}")


def local_source_images(data):
    from PIL import Image
    from peach import follow_assets

    for provider in follow_assets.SOURCE_ICON_URLS:
        path = follow_assets.cache_path(data / "generated" / follow_assets.ROOT_NAME, "icons", provider)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (48, 48), (92, 142, 121)).save(path, format="PNG")
    from peach import link_marks

    for origin in ("https://missav.com/", "https://missav.ws/"):
        icon = link_marks.cached_path(data / "generated" / "site-marks", origin)
        icon.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (48, 48), (115, 129, 180)).save(icon, format="PNG")


class SourceChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def replay(self, run):
        results = []
        for engine in (None, self.spy):
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(native_stream, "extension", return_value=engine),
            ):
                root = Path(folder)
                app = WebContract(
                    fresh_ledger(root),
                    cover_root=root / "covers",
                    candidate_root=root / "generated",
                    follow_secrets_root=root / "secrets",
                    follow_state_root=root / "state",
                    follow_shared_root=root / "shared",
                    follow_sources_root=root / "sources",
                )
                app.followups.stop()
                try:
                    with app.database.write_transaction() as db:
                        cycle_sources(db)
                    results.append(run(app, root))
                    with app.database.read_connection() as db:
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*results)

    def test_malformed_restrictions_never_expand_or_create_a_task(self):
        def scenario(app, root):
            with (
                patch.object(view, "build_connector", side_effect=AssertionError("no fetch")),
                patch.object(app.follow_job, "start", side_effect=AssertionError("unexpected task")),
            ):
                for body in (
                    dict(source="1"),
                    dict(source=True),
                    dict(source=0),
                    dict(source=None),
                    dict(sources=[]),
                    dict(source=1, sources=[2]),
                    dict(sources=[1, False]),
                    dict(sources=[2**63]),
                    dict(automatic="false"),
                    dict(older="0"),
                    dict(source_keys={}),
                    dict(sources=[2], source_keys={"1": "a" * 64}),
                ):
                    with self.subTest(body=body), self.assertRaises(ValueError):
                        view.w_follow_check(app, body)
            return True

        self.replay(scenario)

    def test_scope_is_checked_before_credential_loading_and_no_new_source_inherits_a_pending_request(self):
        def scenario(app, root):
            with app.database.write_transaction() as db:
                store = FollowStore(lambda: db)
                for i in range(100):
                    store.register(
                        provider="fanbox", ref=f"temp{i}", label="Canvas", url="https://example.invalid/feed"
                    )
            reads = []
            creds = SimpleNamespace(load=lambda provider: reads.append(provider))
            with app.database.read_connection() as db:
                original = db.row_factory
                loaded = []

                def observe(cursor, values):
                    row = original(cursor, values)
                    if "entity_name" in row.keys():
                        loaded.append(row["id"])
                    return row

                db.row_factory = observe
                try:
                    rows = plan_check(FollowStore(lambda: db), creds, source_ids={1})
                finally:
                    db.row_factory = original
            self.assertEqual(loaded, [1])
            self.assertEqual([r["id"] for r in rows], [1])
            self.assertEqual(reads, ["iwara"])
            view_data = view.q_follow(app, {"summary": "1"})
            first = next(row for row in view_data["sources"] if row["id"] == 1)
            captured = {
                "source_ids": [1],
                "source_versions": {"1": first["source_key"]},
                "results": [{"source": 1, "ok": True, "added": 2}],
                "backfill_pages": {"1": 7},
            }
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_source SET ref='replaced' WHERE id=1")
            job = SimpleNamespace(
                snapshot=lambda: captured, checkpoint=lambda *_a, **_k: True, update=lambda *_a, **_k: True
            )
            with (
                patch.object(view, "build_connector", side_effect=AssertionError("wrong source")),
                patch.object(app, "follow_job", job),
            ):
                state = view._run_follow_check(app, {}, "recovered")
                self.assertEqual((state["checked"], state["results"]), (0, []))
                manual = view._run_follow_check(app, {"sources": [1], "source_keys": {"1": first["source_key"]}})
                self.assertEqual(manual["checked"], 0)
            return reads

        self.replay(scenario)
        self.assertTrue(self.spy.scheduled_sources.called)

    def test_a_plan_reads_each_selected_provider_once_and_the_next_plan_reads_it_again(self):
        def scenario(app, root):
            reads = []
            creds = SimpleNamespace(load=lambda provider: reads.append(provider))
            with app.database.read_connection() as db:
                for _ in range(2):
                    rows = plan_check(FollowStore(lambda: db), creds, source_ids={1, 2})
                    self.assertEqual({r["id"] for r in rows}, {1, 2})
            self.assertEqual(reads, ["iwara", "iwara"])
            return reads

        self.replay(scenario)

    def test_losing_task_ownership_stops_before_network_and_before_committing_a_response(self):
        def scenario(app, root):
            calls = []
            state = {}
            for when in ("before", "during"):
                calls.clear()
                state["permitted"] = when == "during"

                class Local:
                    def fetch(self, ref, **kwargs):
                        state["permitted"] = False
                        calls.append(ref)
                        return SourceFetch(
                            provider="iwara",
                            ref=ref,
                            request_url="https://example.invalid/",
                            semantics="work",
                            not_modified=True,
                        )

                job = SimpleNamespace(
                    snapshot=lambda: {},
                    checkpoint=lambda *_a, **_k: True,
                    update=lambda *_a, **_k: state["permitted"],
                )
                with (
                    patch.object(app, "follow_job", job),
                    patch.object(view, "build_connector", return_value=Local()),
                ):
                    with self.assertRaises(UserInterruptedError):
                        view._run_follow_check(app, {"sources": [1, 2]}, "replaced")
                self.assertEqual(calls, ["cycle0"] if when == "during" else [])
                with app.database.read_connection() as db:
                    self.assertEqual(
                        db.execute("SELECT count(*) FROM follow_source WHERE last_checked_at IS NOT NULL").fetchone()[
                            0
                        ],
                        0,
                    )
            return True

        self.replay(scenario)

    def test_disabling_a_source_during_fetch_discards_its_reply_but_the_next_source_commits(self):
        def scenario(app, root):
            calls = []

            class Local:
                def fetch(self, ref, **kwargs):
                    calls.append(ref)
                    if ref == "cycle0":
                        with app.database.write_transaction() as db:
                            FollowStore(lambda: db).set_enabled(1, False)
                    return SourceFetch(
                        provider="iwara",
                        ref=ref,
                        request_url="https://example.invalid/",
                        semantics="work",
                        not_modified=True,
                    )

            with patch.object(view, "build_connector", return_value=Local()):
                result = view.w_follow_check(app, {"sources": [1, 2, 2]})
            self.assertEqual(calls, ["cycle0", "cycle1"])
            self.assertEqual((result["checked"], result["deferred"]), (1, 1))
            self.assertEqual([row["source"] for row in result["results"]], [2])
            with app.database.read_connection() as db:
                states = [
                    tuple(row)
                    for row in db.execute(
                        "SELECT id,enabled,last_checked_at IS NOT NULL FROM follow_source ORDER BY id"
                    )
                ]
            self.assertEqual(states, [(1, 0, 0), (2, 1, 1)])
            return states

        self.replay(scenario)

    def test_cooldown_applies_before_profile_requests_and_cancellation_stops_before_next_fetch(self):
        def scenario(app, root):
            with app.database.write_transaction() as db:
                source = FollowStore(lambda: db).register(
                    provider="f95zone", ref="42", label="Gallery", url="https://site.example.invalid/42"
                )
            app.follow_media_resolver = SimpleNamespace(cooling=lambda _provider: 60)
            with patch.object(view, "build_connector", side_effect=AssertionError("cooldown")):
                result = view._run_follow_check(app, {"source": source, "automatic": True})
                self.assertTrue(result["idle"])
                self.assertEqual(result["deferred"], 1)
            app.follow_media_resolver = None
            job = SimpleNamespace(snapshot=lambda: {}, checkpoint=lambda *_a, **_k: False)
            with (
                patch.object(app, "follow_job", job),
                patch.object(view, "run_check", side_effect=AssertionError("cancelled")),
            ):
                with self.assertRaises(UserInterruptedError):
                    view._run_follow_check(app, {}, "stop")
            return result["checked"]

        self.replay(scenario)

    def test_generated_source_ages_and_selections_obey_the_exact_activity_windows(self):
        moment = datetime(2026, 3, 14, 12, 0, tzinfo=timezone.utc)
        rng = random.Random(93283)
        for _ in range(256):
            base = timedelta(minutes=rng.choice([15, 31, 60, 180, 720, 1440, 10080]))
            latest, rows, selected, answer = {}, [], set(), []
            for i in range(1, 50):
                age = rng.choice([0, 6, 7, 29, 30, 89, 90, None])
                factor = 1 if age is not None and age < 7 else (3 if age is not None and age < 30 else 12)
                delay = timedelta(days=1) if age is None or age >= 90 else min(timedelta(days=1), base * factor)
                threshold = max(base, delay) - base / 2
                checked = rng.choice([threshold, threshold - timedelta(microseconds=1), None])
                if age is not None:
                    latest[i] = (moment - timedelta(days=age)).isoformat()
                rows.append(
                    dict(
                        id=i,
                        provider="iwara",
                        last_checked_at=None if checked is None else (moment - checked).isoformat(),
                    )
                )
                if rng.getrandbits(1):
                    selected.add(i)
                    if checked is None or checked >= threshold:
                        answer.append(i)
            store = SimpleNamespace(
                sources=lambda rows=rows, **_kw: rows,
                latest_item_stamps=latest.items,
                enriched_external_ids=lambda *_a: frozenset(),
            )
            for engine in (None, self.spy):
                with patch.object(native_stream, "extension", return_value=engine):
                    got = plan_check(
                        store,
                        SimpleNamespace(load=lambda _: None),
                        source_ids=selected,
                        scheduled=base,
                        moment=moment,
                    )
                    self.assertEqual([row["id"] for row in got], answer)
        self.assertTrue(self.spy.scheduled_sources.called)

    def test_partial_settings_do_not_enable_background_work_and_failed_saves_preserve_the_previous_state(self):
        def scenario(app, root):
            timer = FollowUpdateScheduler(root / "timer", lambda: None, available=True)
            app.follow_scheduler = timer
            view.w_follow_schedule(app, dict(enabled=False, interval_minutes=90))
            self.assertFalse(view.w_follow_schedule(app, {})["enabled"])
            next_state = view.w_follow_schedule(app, dict(interval_minutes=80))
            self.assertEqual((next_state["enabled"], next_state["interval_minutes"]), (False, 80))
            for value in (True, 15.5, 14, 10081, 2**90):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    timer.update(enabled=True, interval_minutes=value)
            with patch.object(timer.store, "save", side_effect=OSError("mock disk unavailable")):
                with self.assertRaises(OSError):
                    timer.update(enabled=True, interval_minutes=30)
            self.assertEqual(timer.config, FollowScheduleConfig(False, 80))
            self.assertEqual(timer.store.load(), timer.config)
            self.assertEqual(timer.backoff_minutes(4096), 640)
            stored = FollowScheduleStore(root / "timer")
            stored.path.write_text("[]", encoding="utf8")
            self.assertFalse(stored.load().enabled)
            self.assertEqual(stored.path.read_text("utf8"), "[]")
            return next_state

        self.replay(scenario)
        self.assertTrue(self.spy.schedule_interval.called)
        self.assertTrue(self.spy.schedule_delay.called)

    def test_disabling_then_reenabling_invalidates_queued_checks_and_clears_the_busy_state(self):
        def scenario(app, root):
            callback = Mock(return_value={"ok": True, "checked": 1, "results": [{"ok": True, "added": 1}]})
            timer = FollowUpdateScheduler(root / "clock", callback, available=True)
            fake = timer.scheduler = Mock()
            pending = []

            def add(fn, *args, **options):
                pending.append((fn, options.get("args", ()), options.get("kwargs", {})))
                fake.get_job.return_value = SimpleNamespace(next_run_time=options["next_run_time"])

            def remove(*args):
                fake.get_job.return_value = None

            fake.get_job.return_value = None
            fake.add_job.side_effect = add
            fake.remove_job.side_effect = remove
            timer.start()
            try:
                self.assertTrue(timer.run_now()["running"])
                self.assertTrue(timer.run_now()["running"])
                fake.modify_job.assert_called_once()
                off = timer.update(enabled=False, interval_minutes=60)
                self.assertEqual((off["enabled"], off["running"], off["next_run_at"]), (False, False, None))
                active = timer.update(enabled=True, interval_minutes=60)
                self.assertFalse(active["running"])
                first, args, options = pending[0]
                first(*args, **options)
                callback.assert_not_called()
                fn, args, options = pending[1]
                fn(*args, **options)
                callback.assert_called_once()
                self.assertEqual(timer.status()["last_added"], 1)
                fake.modify_job.side_effect = OSError("temporary dispatch failure")
                with self.assertRaises(OSError):
                    timer.run_now()
                self.assertFalse(timer.status()["running"])
            finally:
                timer.stop()
            fn(*args, **options)
            callback.assert_called_once()
            return True

        self.replay(scenario)

    def test_busy_and_idle_firings_preserve_failures_and_backoff_across_restart(self):
        def scenario(app, root):
            values = [dict(results=[dict(ok=False, added=3)], checked=1), dict(busy=True), dict(idle=True)]
            timer = FollowUpdateScheduler(root / "timer", lambda: values.pop(0), available=True)
            timer._run()
            initial = timer.status()
            for _ in range(2):
                timer._run()
                status = timer.status()
                for key in (
                    "last_error",
                    "last_finished_at",
                    "last_started_at",
                    "consecutive_failures",
                    "last_checked",
                    "last_added",
                ):
                    self.assertEqual(status[key], initial[key])
            reopened = FollowUpdateScheduler(
                root / "timer", lambda: dict(results=[dict(ok=True, added=0)], checked=1), available=True
            )
            self.assertEqual(reopened.status()["last_error"], initial["last_error"])
            reopened._run()
            self.assertEqual(reopened.status()["consecutive_failures"], 0)
            self.assertIsNone(reopened.status()["last_error"])
            return initial["last_error"]

        self.replay(scenario)
        self.assertTrue(self.spy.schedule_result.called)


class OriginalSchedule(unittest.TestCase):
    @desktop_playback
    def test_the_original_list_checks_one_source_then_the_schedule_checks_only_the_other(self):
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        root = server.root
        local_source_images(server.data)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            cycle_sources(db)
        with catalog_server({}, installer=install_cycle) as paths:
            server.visit("follow-cycle")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM follow_source WHERE last_checked_at IS NOT NULL").fetchone()[0], 2
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
