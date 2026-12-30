"""按手动别名找回作者，按输入宽度查标签，来源记录保持原样。"""

from contextlib import closing
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from peach import follow_assets, native_stream, web_follow
from peach.web_contract import WebContract
from peach.user_messages import UserValueError
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_authors
from support.native_stream import media_server, playback_module


def seed_aliases(connection, *, total=8):
    from datetime import datetime, timezone
    from peach.follow_sources import FollowCandidate, SourceFetch
    from peach.follow_store import FollowStore
    from hashlib import sha256

    moment = datetime(2026, 8, 25, 9, 0, tzinfo=timezone.utc)
    store = FollowStore(lambda: connection)
    for offset in range(2):
        provider, ref = "iwara", f"creator{offset}"
        base = f"https://updates.example.invalid/{ref}"
        source = store.register(
            provider=provider, ref=ref, label=("Lunar Studio", "BlueLake")[offset], url=base, moment=moment
        )
        posts = []
        for index in range(offset, total, 2):
            name = sha256(str(index).encode()).hexdigest()[:12]
            posts.append(
                FollowCandidate(
                    provider=provider,
                    external_id=str(8100 + index),
                    title=f"{name} {index + 1} 号",
                    url=f"{base}/posts/{index}",
                    duration=35 + index % 10,
                    extra={
                        "score": (index * 59) % 11,
                        "media_kind": "video",
                        "tags": ["Forest", "scenery" if index % 2 else "clouds"],
                        "tag_types": {"Forest": "general", "scenery": "general", "clouds": "general"},
                    },
                    published_at="2026-08-18T00:00:00Z",
                )
            )
        store.record(
            source,
            SourceFetch(
                provider=provider,
                ref=ref,
                request_url=base,
                semantics="work",
                candidates=tuple(posts),
                raw_body=b"<html/>",
            ),
            moment=moment,
        )
    import json

    links = [dict(service="fanbox", handle="creator0", url="https://creator0.fanbox.cc/")]
    connection.execute(
        "UPDATE follow_source SET metadata_json=json_set(metadata_json, '$.official_links', json(?))"
        " WHERE ref='creator0'",
        (json.dumps(links),),
    )
    store.upsert_author_alias("Lunar Studio", "BlueLake", source="manual", moment=moment)


def author_avatar(data):
    from PIL import Image
    from peach import follow_assets

    target = follow_assets.cache_path(
        data / "generated" / follow_assets.ROOT_NAME,
        "avatars",
        follow_assets.avatar_cache_key(service="fanbox", id="creator0"),
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (144, 144), (75, 115, 164)).save(target, format="PNG")


class AuthorIndex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def compare(self, scenario):
        results = []
        for module in (None, self.spy):
            with (
                tempfile.TemporaryDirectory() as folder,
                patch.object(native_stream, "extension", return_value=module),
            ):
                root = Path(folder).resolve()
                app = WebContract(
                    fresh_ledger(root),
                    candidate_root=root / "generated",
                    cover_root=root / "covers",
                    follow_state_root=root / "state",
                    follow_sources_root=root / "sources",
                    follow_secrets_root=root / "secrets",
                    follow_shared_root=root / "shared",
                )
                app.followups.stop()
                try:
                    with app.database.write_transaction() as connection:
                        seed_aliases(connection)
                        source = list(
                            map(tuple, connection.execute("SELECT id,metadata_json FROM follow_item ORDER BY id"))
                        )
                    with patch.object(web_follow, "tag_suggestions", return_value=[]):
                        results.append(scenario(app))
                    with app.database.read_connection() as db:
                        self.assertEqual(
                            source,
                            list(map(tuple, db.execute("SELECT id,metadata_json FROM follow_item ORDER BY id"))),
                        )
                        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*results)

    def test_searching_a_confirmed_alias_matches_old_and_new_spelling_without_exporting_search_terms(self):
        def scenario(app):
            for text in ["LUNAR  Studio", "BlueLake", "ｂｌｕｅｌａｋｅ", "Blue"]:
                result = web_follow.q_follow_authors(app, {"q": text})
                self.assertEqual(result["total"], 1, text)
                row = result["items"][0]
                self.assertEqual((row["key"], row["k"], row["n"]), ("name:lunarstudio", "Lunar Studio", 8))
                self.assertNotIn("_names", row)
            hint = web_follow.q_follow_suggest(app, "Ｂｌｕｅ")
            self.assertEqual(hint["groups"][0]["items"][0]["value"], "BlueLake")
            web_follow.w_follow_author_alias(
                app, {"action": "rename", "canonical_key": "lunarstudio", "canonical": "远山画室"}
            )
            for text in ["Lunar Studio", "BlueLake", "远山画室"]:
                row = web_follow.q_follow_authors(app, {"q": text})["items"]
                self.assertEqual([(r["k"], r["n"]) for r in row], [("远山画室", 8)])
            return hint, row

        self.compare(scenario)
        self.assertTrue(self.spy.edit_tag_page.called)
        self.assertTrue(self.spy.follow_suggestions.called)

    def test_two_confirmed_entities_cannot_inherit_one_anothers_ambiguous_aliases(self):
        def scenario(app):
            web_follow.w_follow_author_alias(
                app, {"action": "add", "canonical": "Lunar Studio", "alias": "shared-handle"}
            )
            with app.database.write_transaction() as conn:
                for num, name in enumerate(("North Artist", "South Artist"), 1):
                    owner = conn.execute(
                        "INSERT INTO entity(kind,canonical_name,normalized_name,created_at,updated_at)"
                        " VALUES('creator',?,?,'2026-01-01','2026-01-01')",
                        (name, name.casefold()),
                    ).lastrowid
                    conn.execute("UPDATE follow_source SET entity_id=? WHERE id=?", (owner, num))
            all_rows = web_follow.q_follow_authors(app, {})
            self.assertEqual(all_rows["total"], 2)
            self.assertEqual(web_follow.q_follow_authors(app, {"q": "shared-handle"})["items"], [])
            self.assertEqual(
                [r["k"] for r in web_follow.q_follow_authors(app, {"q": "BlueLake"})["items"]], ["South Artist"]
            )
            with app.database.write_transaction() as conn:
                conn.execute("UPDATE follow_source SET enabled=0 WHERE id=2")
            self.assertEqual(web_follow.q_follow_authors(app, {"q": "shared-handle"})["items"], [])
            self.assertEqual(web_follow.q_follow_authors(app, {"q": "BlueLake"})["items"], [])
            self.assertEqual(
                [r["k"] for r in web_follow.q_follow_authors(app, {"q": "Lunar Studio"})["items"]], ["North Artist"]
            )
            return [row["key"] for row in all_rows["items"]]

        self.compare(scenario)

    def test_roster_is_compiled_once_across_search_pages_then_replaced_after_rename(self):
        def scenario(app):
            for _ in range(2):
                for query in ("BlueLake", "lunar", "LUNAR　STUDIO"):
                    self.assertEqual(web_follow.q_follow_authors(app, {"q": query})["total"], 1)
                for step in range(3):
                    page = web_follow.q_follow_tags(app, {"types": "all", "offset": str(step), "limit": "1"})
                    self.assertEqual(page["total"], 3)
            web_follow.w_follow_author_alias(
                app, {"action": "rename", "canonical_key": "lunarstudio", "canonical": "湖畔画室"}
            )
            row = web_follow.q_follow_authors(app, {"q": "BlueLake"})["items"][0]
            self.assertEqual(row["k"], "湖畔画室")
            self.assertNotIn("_names", row)
            return row

        self.compare(scenario)
        self.assertEqual(self.spy.follow_roster.call_count, 3)

    def test_an_old_editor_cannot_label_an_unrelated_post(self):
        def scenario(app):
            original = web_follow.q_follow(app, {"item": "1"})["groups"][0]["primary"]
            body = dict(id=1, operation="add", tag="晨光", entry_key=original["entry_key"])
            with app.database.write_transaction() as db:
                db.execute("UPDATE follow_item SET external_id='replacement' WHERE id=1")
            with self.assertRaises(UserValueError) as old:
                web_follow.w_follow_tag(app, body)
            self.assertEqual(old.exception.status_code, 409)
            with self.assertRaises(ValueError):
                web_follow.w_follow_tag(app, dict(id=True, operation="add", tag="晨光"))
            current = web_follow.q_follow(app, {"item": "1"})["groups"][0]["primary"]
            self.assertNotIn("晨光", current["custom_tags"])
            result = web_follow.w_follow_tag(app, {**body, "entry_key": current["entry_key"]})
            self.assertEqual(result["item"]["custom_tags"], ["晨光"])
            return current["entry_key"]

        self.compare(scenario)

    def test_search_paging_and_manual_labels_preserve_raw_provider_metadata(self):
        def scenario(app):
            original = web_follow.q_follow_tags(app, {"types": "all"})
            scoped = web_follow.q_follow_tags(app, {"types": "all", "q": "Ｆｏｒｅｓｔ"})
            self.assertEqual([(r["k"], r["n"]) for r in scoped["items"]], [("Forest", 8)])
            self.assertEqual(scoped["categories"], original["categories"])
            for op in ("add", "add", "remove", "restore"):
                result = web_follow.w_follow_tag(app, dict(id=1, operation=op, tag="晨光"))
                self.assertEqual(result["item"]["custom_tags"], ["晨光"] if op == "add" else [])
            for order in ("count-asc", "count-desc", "name-asc", "name-desc", ""):
                expected = web_follow.q_follow_tags(app, dict(types="all", sort=order))
                entries = []
                for index in range(expected["total"]):
                    page = web_follow.q_follow_tags(app, dict(types="all", offset=index, limit=1, sort=order))
                    self.assertEqual(page["has_more"], index + 1 < expected["total"])
                    entries.extend(page["items"])
                self.assertEqual(entries, expected["items"])
            return scoped, original

        self.compare(scenario)
        self.assertTrue(self.spy.follow_item_labels.called)

    def test_a_failed_large_avatar_keeps_lower_tiers_and_duplicate_addresses_are_read_once(self):
        def picture(side):
            image = io.BytesIO()
            Image.new("RGB", (side, side), (35, 113, 98)).save(image, "PNG")
            return image.getvalue()

        images = {"bad": b"\x89PNG\r\n\x1a\nno-data", "one": picture(144), "two": picture(256), "three": picture(480)}

        def scenario(_app):
            with patch.object(follow_assets, "fetch_image", side_effect=lambda _client, name: images[name]) as get:
                selected = follow_assets.largest_image(None, [["bad", "two"], ["bad", "three"], ["three", "one"]])
                self.assertEqual(selected, images["three"])
                self.assertEqual([call.args[1] for call in get.call_args_list], ["bad", "two", "three"])
            return selected

        self.compare(scenario)

    def test_only_unambiguous_local_avatar_urls_can_claim_a_hit(self):
        def scenario(app):
            root = app.candidate_root / follow_assets.ROOT_NAME
            author_avatar(root.parent.parent)
            address = "/follow-avatar?service=fanbox&id=creator0"
            expected = follow_assets.cached_avatar_urls(
                root,
                [
                    address,
                    address + "&id=creator1",
                    address + "&extra=1",
                    address + "&service=fanbox",
                    address + "&id=creator0",
                    "https://[" + address,
                    "/" + address + "#unrelated",
                    address.replace("/follow-avatar", "/other"),
                    address,
                ],
            )
            self.assertEqual(expected, [address])
            return expected

        self.compare(scenario)
        self.assertTrue(self.spy.follow_avatar_key.called)


class OriginalAuthor(unittest.TestCase):
    @desktop_playback
    def test_online_roster_opens_an_alias_and_keeps_a_custom_label_after_reload(self):
        from tests.test_web_e2e import offline_attempts

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.row_factory = sqlite3.Row
            seed_aliases(db)
        author_avatar(server.data)
        with catalog_server({}, installer=install_authors) as paths:
            server.visit("follow-author")
        self.assertFalse(paths)
        self.assertFalse(offline_attempts((server.root / "serve.log").read_text("utf-8"), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM follow_item WHERE instr(metadata_json,'晨光')>0").fetchone()[0], 0
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM follow_item").fetchone()[0], 8)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
