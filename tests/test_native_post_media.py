"""关注附件换位、可见性、尺寸回写与直接播放。只使用合成媒体。"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, routes_media, web_follow
from peach.follow import FollowSourceError
from peach.follow_store import FollowStore
from peach.user_messages import UserValueError
from peach.web_contract import WebContract
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_post
from support.native_stream import media_server, playback_module, playback_sample


def post_register(db, *, video=False):
    from datetime import datetime, timezone
    from peach.follow_store import FollowStore
    from peach.follow_sources import FollowCandidate, SourceFetch

    when = datetime(2026, 8, 2, 0, 0, tzinfo=timezone.utc)
    base = "https://lake.fanbox.cc/posts/9001"
    store = FollowStore(lambda: db)
    source = store.register(provider="fanbox", ref="lake", label="湖边散步", url=base, moment=when)

    def row(identity):
        url = f"https://downloads.fanbox.cc/images/post/9001/{identity}.jpg"
        return dict(
            id=identity,
            name=identity + ".jpg",
            media_kind="image",
            url=url,
            thumb_url=url,
            resource_provider="fanbox",
        )

    images = [row("lake"), row("hill")]
    if video:
        images.insert(
            0,
            dict(
                id="clip",
                name="Lake.mp4",
                media_kind="video",
                url="https://downloads.fanbox.cc/videos/post/9001/clip.mp4",
                resource_provider="fanbox",
            ),
        )
    post = FollowCandidate(
        provider="fanbox",
        external_id="9001",
        title="山间日记",
        url=base,
        thumb_url=row("lake")["url"],
        published_at="2026-08-02T00:00:00Z",
        extra={"media_items": images},
    )
    store.record(
        source,
        SourceFetch(
            provider="fanbox", ref="lake", request_url=base, semantics="work", candidates=(post,), raw_body=b"<html/>"
        ),
        moment=when,
    )
    return store.items()[0].id


def swap_post(db, item):
    media = json.loads(db.execute("SELECT metadata_json FROM follow_item WHERE id=?", (item,)).fetchone()[0])
    media["media_items"].reverse()
    db.execute("UPDATE follow_item SET metadata_json=? WHERE id=?", (json.dumps(media), item))


def measure(app, item, make_stale=False):
    from contextlib import contextmanager

    with app.database.write_transaction() as db:
        data = json.loads(db.execute("SELECT metadata_json FROM follow_item WHERE id=?", (item,)).fetchone()[0])
        original = {k: v for k, v in data["media_items"][0].items() if k not in {"width", "height"}}
        data["media_items"] = [
            dict(original, id=f"photo{x}", url=f"https://downloads.fanbox.cc/images/post/9001/{x}.jpg")
            for x in range(200)
        ]
        db.execute("UPDATE follow_item SET metadata_json=? WHERE id=?", (json.dumps(data), item))
    with app.database.read_connection() as db:
        row = FollowStore(lambda: db).item(item)
        posted = [
            dict(item=item, media=i, width=700 + i, height=320, revision=web_follow.media_revision(row, slot))
            for i, slot in enumerate(data["media_items"])
        ]
    if make_stale:
        posted[59]["revision"] = posted[60]["revision"]
    owner_reads = []
    original_writer = app.database.write_transaction

    @contextmanager
    def count(_instance, *args, **kwargs):
        with original_writer(*args, **kwargs) as db:
            db.set_trace_callback(
                lambda q: (
                    owner_reads.append(1)
                    if q.lstrip().upper().startswith("SELECT") and "FROM follow_item" in q
                    else None
                )
            )
            try:
                yield db
            finally:
                db.set_trace_callback(None)

    with patch.object(type(app.database), "write_transaction", count):
        answer = web_follow.w_follow_image_dims(app, dict(entries=posted))
    with app.database.read_connection() as db:
        updated = json.loads(db.execute("SELECT metadata_json FROM follow_item WHERE id=?", (item,)).fetchone()[0])
        widths = [entry.get("width") for entry in updated["media_items"]]
    return answer["learned"], len(owner_reads), widths


class PostMedia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def replay(self, run):
        outputs = []
        for module in (None, self.spy):
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(native_stream, "extension", return_value=module),
            ):
                base = Path(folder).resolve()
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
                    with app.database.write_transaction() as db:
                        item = post_register(db)
                    outputs.append(run(app, item))
                    with app.database.read_connection() as db:
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*outputs)

    def test_two_hundred_attachments_read_the_parent_once_and_still_check_every_version(self):
        def scenario(app, item):
            counts = []
            for stale in (False, True):
                updated, reads, widths = measure(app, item, stale)
                self.assertEqual(updated, 199 if stale else 200)
                self.assertEqual(widths, [None if stale and n == 59 else 700 + n for n in range(200)])
                self.assertEqual(reads, 1)
                counts.append(updated)
            return counts

        self.replay(scenario)
        self.assertEqual(self.spy.follow_selection.call_count, 2)

    def test_oversized_media_positions_are_ignored_without_touching_the_first_image(self):
        def scenario(app, item):
            entries = [dict(item=item, media=index, width=9, height=6) for index in (-1, 2**63, 2**32, 2**64 + 1)]
            self.assertEqual(web_follow.w_follow_image_dims(app, {"entries": entries})["learned"], 0)
            first = web_follow.q_follow(app, {"item": str(item)})["groups"][0]["primary"]["media_items"][0]
            self.assertIsNone(first["width"])
            return first["name"]

        self.replay(scenario)

    def test_swapping_slots_changes_the_body_key_and_rejects_late_visibility_or_size_updates(self):
        def scenario(app, item_id):
            def view():
                with app.database.read_connection() as db:
                    item = FollowStore(lambda: db).item(item_id)
                    visible, hidden = web_follow._media_projection(item)
                    return visible, hidden, routes_media._follow_cache_key(item, 0, 720)

            first, _, before = view()
            revision = first[0]["revision"]
            with app.database.write_transaction() as db:
                swap_post(db, item_id)
            entries, _, after = view()
            self.assertNotEqual(before, after)
            self.assertEqual(entries[1]["revision"], revision)
            stale = dict(item=item_id, media=0, hidden=True, revision=revision)
            with self.assertRaises(UserValueError) as failed:
                web_follow.w_follow_media_hide(app, stale)
            self.assertEqual(failed.exception.status_code, 409)
            dims = dict(item=item_id, media=0, width=480, height=320, revision=revision)
            result = web_follow.w_follow_image_dims(app, {"entries": [dims]})
            self.assertEqual(result["learned"], 0)
            dims["media"] = 1
            self.assertEqual(web_follow.w_follow_image_dims(app, {"entries": [dims]})["learned"], 1)
            self.assertEqual(web_follow.w_follow_image_dims(app, {"entries": [dict(dims, width=99)]})["learned"], 0)
            visible, _, key = view()
            self.assertEqual(visible[1]["width"], 480)
            self.assertIsNone(visible[0]["width"])
            self.assertEqual(key, after)
            for _ in range(2):
                web_follow.w_follow_media_hide(app, dict(stale, media=1))
                self.assertEqual([row["name"] for row in view()[0]], ["hill.jpg"])
            with app.database.write_transaction() as db:
                swap_post(db, item_id)
            visible, hidden, key = view()
            self.assertEqual([row["name"] for row in hidden], ["lake.jpg"])
            self.assertEqual([row["name"] for row in visible], ["hill.jpg"])
            self.assertEqual(key, before)
            web_follow.w_follow_media_hide(app, dict(stale, hidden=False))
            return view()

        self.replay(scenario)
        for event in ("post_media_key", "post_media_hidden", "post_set_hidden", "post_dimensions"):
            self.assertTrue(getattr(self.spy, event).called, event)

    def test_invalid_hidden_lists_never_unhide_attachments_or_get_overwritten(self):
        def scenario(app, item):
            for raw in ("[", "{}", "null", '"lake"', "[false]", '["lake",4]'):
                with self.subTest(raw=raw):
                    with app.database.write_transaction() as db:
                        db.execute("UPDATE follow_item SET hidden_media_json=? WHERE id=?", (raw, item))
                    with app.database.read_connection() as db:
                        store = FollowStore(lambda: db)
                        self.assertIsNone(store.item(item))
                        self.assertEqual(store.items(), ())
                    with app.database.write_transaction() as db:
                        store = FollowStore(lambda: db)
                        with self.assertRaises(FollowSourceError):
                            store.set_media_hidden(item, "hill", True)
                        self.assertEqual(db.execute("SELECT hidden_media_json FROM follow_item").fetchone()[0], raw)
                    self.assertFalse(web_follow.q_follow(app, {"item": str(item)})["groups"])
            return True

        self.replay(scenario)

    def test_replacing_only_the_thumbnail_never_applies_the_old_size(self):
        def scenario(app, item):
            original = web_follow.q_follow(app, {"item": str(item)})["groups"][0]["primary"]
            previous = original["image_revision"]
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET thumb_url='https://example.invalid/new.jpg' WHERE id=?", (item,))
            entry = {"item": item, "width": 500, "height": 400, "revision": previous}
            self.assertEqual(web_follow.w_follow_image_dims(app, {"entries": [entry]})["learned"], 0)
            current = web_follow.q_follow(app, {"item": str(item)})["groups"][0]["primary"]
            self.assertNotEqual(current["image_revision"], previous)
            self.assertIsNone(current["width"])
            return current["image_revision"]

        self.replay(scenario)

    def test_bad_media_records_leave_the_next_thumbnail_in_its_original_slot(self):
        def scenario(app, item):
            with app.database.write_transaction() as db:
                raw = json.loads(
                    db.execute("SELECT metadata_json FROM follow_item WHERE id=?", (item,)).fetchone()[0]
                )
                raw["media_items"].insert(0, None)
                db.execute("UPDATE follow_item SET metadata_json=? WHERE id=?", (json.dumps(raw), item))
            with app.database.read_connection() as db:
                post = FollowStore(lambda: db).item(item)
                pictures, _ = web_follow._media_projection(post)
                self.assertEqual([p["index"] for p in pictures], [1, 2])
                thumb = web_follow._cached_thumb_url(post, raw["media_items"][1]["thumb_url"])
                self.assertIn("&media=1&", thumb)
            return thumb

        self.replay(scenario)

    def test_late_play_or_size_updates_do_not_target_a_replacement_with_the_same_row_number(self):
        def scenario(app, item):
            post = web_follow.q_follow(app, {"item": str(item)})["groups"][0]["primary"]
            mark = {"item": item, "entry_key": post["entry_key"]}
            dims = {"item": item, "width": 762, "height": 484, "revision": post["image_revision"]}
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET external_id='different-9001' WHERE id=?", (item,))
            for handler in (web_follow.w_follow_play, web_follow.w_follow_activity):
                with self.assertRaises(UserValueError) as error:
                    handler(app, mark)
                self.assertEqual(error.exception.status_code, 409)
                for invalid in (True, False, 2**63, -1, 0, 1.1):
                    with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                        handler(app, {"item": invalid})
            with self.assertRaises(UserValueError):
                web_follow.w_follow_media_hide(app, dict(item=item, media=True, hidden=True))
            with self.assertRaises(UserValueError):
                web_follow.w_follow_activity(app, dict(item=item, ended="false"))
            self.assertEqual(web_follow.w_follow_image_dims(app, {"entries": [dims]}), {"ok": True, "learned": 0})
            current = web_follow.q_follow(app, {"item": str(item)})["groups"][0]["primary"]
            self.assertEqual(current["status"], "new")
            self.assertNotEqual(current["entry_key"], mark["entry_key"])
            dims["revision"] = current["image_revision"]
            self.assertEqual(web_follow.w_follow_image_dims(app, {"entries": [dims]})["learned"], 1)
            with app.database.read_connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM follow_playback").fetchone()[0], 0)
                self.assertIsNone(db.execute("SELECT hidden_media_json FROM follow_item").fetchone()[0])
            return current["entry_key"]

        self.replay(scenario)

    def test_unreadable_visibility_does_not_break_the_recent_playback_list(self):
        from types import SimpleNamespace
        from peach.routes_subtitles import recent_playback

        def scenario(app, item):
            request = SimpleNamespace(
                app=SimpleNamespace(state=SimpleNamespace(database=app.database, web_contract=app))
            )
            with app.database.write_transaction() as db:
                FollowStore(lambda: db).record_playback(item)
            original = json.loads(recent_playback(request).body)["items"]
            self.assertEqual([row["id"] for row in original], [item])
            self.assertEqual(len(original[0]["post"]["entry_key"]), 64)
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET hidden_media_json='[' WHERE id=?", (item,))
            self.assertEqual(json.loads(recent_playback(request).body)["items"], [])
            with app.database.read_connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM follow_playback").fetchone()[0], 1)
            return original[0]["post"]["entry_key"]

        self.replay(scenario)

    def test_progress_never_exceeds_the_movie_or_resets_manual_status(self):
        def scenario(app, item):
            with app.database.write_transaction() as db:
                store = FollowStore(lambda: db)
                self.assertEqual(store.record_playback(item), "seen")
                store.set_status(item, "ignored")
                self.assertEqual(store.record_playback(item), "ignored")
                result = store.record_playback_activity(item, position=9, duration=12, delta=1.2)
                self.assertEqual(result, dict(play_seconds=1.2, max_reached=0.75))
                self.assertEqual(store.record_playback_activity(item, position=3, duration=12, delta=-10), result)
                for bad in [float("inf"), float("nan"), float("-inf")]:
                    with self.subTest(bad=bad), self.assertRaises(ValueError):
                        store.record_playback_activity(item, position=10, duration=12, delta=bad)
                result = store.record_playback_activity(item, position=1, duration=12, ended=True)
                self.assertEqual(result, dict(play_seconds=1.2, max_reached=1.0))
                self.assertEqual(db.execute("SELECT play_count FROM follow_playback").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT status FROM follow_item").fetchone()[0], "ignored")
                self.assertEqual(db.execute("SELECT COUNT(*) FROM asset").fetchone()[0], 0)
            return result

        self.replay(scenario)
        self.assertTrue(self.spy.post_play.called)
        self.assertTrue(self.spy.post_activity.called)


class OriginalPost(unittest.TestCase):
    @desktop_playback
    def test_an_unreadable_link_cannot_publish_the_online_card_art(self):
        from peach.web_catalog import attach_saved_follow_cards

        server, _movie = playback_sample(self, subtitles=False)
        base = server.root
        app = WebContract(
            server.db,
            cover_root=base / "covers",
            candidate_root=base / "generated",
            follow_secrets_root=base / "secrets",
            follow_state_root=base / "state",
            follow_shared_root=base / "shared",
            follow_sources_root=base / "sources",
        )
        self.addCleanup(app.stop_background_jobs)
        app.followups.stop()
        with app.database.write_transaction() as db:
            item = post_register(db)
            asset = db.execute("SELECT id FROM asset").fetchone()[0]
            db.execute("UPDATE follow_item SET asset_id=? WHERE id=?", (asset, item))
        rows = [dict(location="online", id=asset)]
        attach_saved_follow_cards(app, rows)
        self.assertEqual(rows[0]["follow_item_id"], item)
        with app.database.write_transaction() as db:
            db.execute("UPDATE follow_item SET hidden_media_json='{}' WHERE id=?", (item,))
        safe = [dict(location="online", id=asset)]
        attach_saved_follow_cards(app, safe)
        self.assertEqual(safe, [dict(location="online", id=asset)])

    @desktop_playback
    def test_attachment_after_restart_matches_the_new_order_and_hides_only_the_selected_image(self):
        from tests.test_web_e2e import offline_attempts

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            item = post_register(db)
        with catalog_server({}, installer=install_post) as paths:
            server.visit("post-gallery")
            self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf-8"), server.proxy))
            with closing(sqlite3.connect(server.db)) as db, db:
                swap_post(db, item)
            server.visit("post-reorder")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertIsNone(db.execute("SELECT hidden_media_json FROM follow_item").fetchone()[0])
            media = json.loads(db.execute("SELECT metadata_json FROM follow_item").fetchone()[0])["media_items"]
            self.assertEqual(
                [(row["name"], row["width"], row["height"]) for row in media],
                [("hill.jpg", 720, 405), ("lake.jpg", 480, 320)],
            )
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    @desktop_playback
    def test_preview_video_writes_only_online_progress_and_releases_the_reader(self):
        from tests.test_web_e2e import offline_attempts

        server, movie = playback_sample(self, subtitles=False)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            post_register(db, video=True)
            assets = db.execute("SELECT COUNT(*) FROM asset").fetchone()[0]
        with catalog_server({}, installer=install_post) as paths:
            server.visit("post-video", released=movie)
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            times = db.execute("SELECT play_count,play_seconds,max_reached FROM follow_playback").fetchone()
            self.assertEqual(times[0], 1)
            self.assertTrue(0 < times[1] < 12)
            self.assertTrue(0 < times[2] <= 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM asset").fetchone()[0], assets)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
