"""标签预览与确认来自同一份快照，用户改名不改变旧来源的拼写。"""
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import custom_metadata, native_stream, tag_management, web_tags
from peach.user_messages import UserValueError
from support.native_stream import playback_module
import test_custom_metadata as sources
import test_tag_management as original


class TagEdits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)
        native = patch.object(native_stream, "extension", return_value=self.spy)
        native.start()
        self.addCleanup(native.stop)

    def fixture(self, kind=original.TagManagementTests):
        case = kind()
        self.addCleanup(case.doCleanups)
        case.setUp()
        return case

    def test_rename_requires_text_and_never_turns_an_object_into_a_label(self):
        case = self.fixture()
        tag = case.tag("旅行")
        for name in (None, ["标签"], {"name": "标签"}, 12):
            with self.subTest(name=name), self.assertRaises(UserValueError):
                tag_management.preview(case.c, {"operation": "rename", "ids": [tag], "name": name})

    def test_reading_the_inventory_and_the_affected_works_shares_one_snapshot(self):
        case = self.fixture()
        self.assertEqual(case.c.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        tag = case.tag("旅行")
        case.c.commit()
        contract = case.management_contract()
        read = tag_management.tag_rows

        def append_after_count(connection):
            current = read(connection)
            with case.database.write_transaction() as writer:
                writer.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source) VALUES(2,?,'tag','test')", (tag,))
            return current

        request = {"operation": "hide", "ids": [tag]}
        with patch.object(tag_management, "tag_rows", side_effect=append_after_count):
            result = web_tags.w_tag_preview(contract, request)
        self.assertEqual((result["assets"], result["overlap"]), (1, 0))
        with self.assertRaises(UserValueError):
            web_tags.w_tag_management(contract, {**request, "token": result["token"]})
        self.assertFalse(list(case.db.parent.glob("ledger.pre-tag-management-*")))
        self.assertEqual(web_tags.w_tag_preview(contract, request)["assets"], 2)

    def test_repair_can_be_replayed_and_online_merges_keep_all_scopes_and_aliases(self):
        case = self.fixture()
        target = case.tag("眼镜")
        source = case.c.execute("INSERT INTO entity(kind,canonical_name,normalized_name,created_at,updated_at) "
                                "VALUES('tag','眼镜娘','眼镜娘','now','now') RETURNING id").fetchone()[0]
        case.c.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source) VALUES(2,?,'tag','test')", (source,))
        case.execute("repair", [])
        self.assertEqual(case.execute("repair", [])["tags"], 0)
        self.assertEqual([r["entity_id"] for r in tag_management.tag_rows(case.c)], [target])
        self.assertTrue(self.spy.edit_tag_merges.called)

        online = self.fixture(original.OnlineTagManagementTests)
        online.seed()
        def rows():
            return {r["k"]: r for r in web_tags.q_tag_management(online.contract, {"scope": "online"})["items"]}
        tags = rows()
        a, b = tags["landscape"]["id"], tags["outdoors"]["id"]
        online.execute("block", [a], block_scopes=["follow"])
        online.execute("block", [b], block_scopes=["jav_releases"])
        online.execute("merge", [a, b], target_id=b)
        merged = rows()["outdoors"]
        self.assertIn("landscape", merged["aliases"])
        self.assertEqual(merged["block_scopes"], ["follow", "jav_releases"])
        self.assertTrue(self.spy.edit_online_tags.called)

    def test_normalization_filter_and_stable_ties_before_paging(self):
        rng = random.Random(6011)
        data = {"duplicate_groups": [[1, 3]], "items": [
            {"entity_id": i, "k": rng.choice(["冬", "Ａ A", "Ω", "A a", "夏"]) + str(i % 7),
             "n": rng.randrange(5), "cat": rng.choice(["season", "other"]), "aliases": ["暑假"] if i%5 else [],
             "hidden": i%4 == 0, "blocked": i%3 == 0} for i in range(92)]}
        for _ in range(176):
            args = {"view": rng.choice(["cloud", "alphabet"]), "category": rng.choice(["all", "season"]),
                    "sort": rng.choice(["count-asc", "count-desc", "name-desc", "name-asc", ""]),
                    "state": rng.choice(["active", "hidden", "blocked"]), "q": rng.choice(["A", "冬", "暑", ""]),
                    "offset": rng.randrange(20), "limit": rng.randrange(1, 25)}
            with patch.object(native_stream, "extension", return_value=None):
                expected = web_tags._tag_page(data, args)
            self.assertEqual(web_tags._tag_page(data, args), expected)
        self.assertEqual(self.spy.edit_tag_page.call_count, 176)

    def test_duplicate_custom_source_ids_are_rejected_before_replacing_either_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            row, = custom_metadata.save(root, sources.definition())
            path = root / "custom-metadata.json"
            path.write_text(json.dumps([row, {**row, "name": "第二来源"}]), encoding="utf-8")
            before = path.read_bytes()
            with self.assertRaises(UserValueError):
                custom_metadata.save(root, {"id": row["id"], "action": "delete"})
            self.assertEqual(path.read_bytes(), before)
            path.write_text(json.dumps([row]), encoding="utf-8")
            updated, = custom_metadata.save(root, {**row, "name": "更新"})
            self.assertEqual(updated["name"], "更新")
            self.assertEqual(custom_metadata.save(root, {"id": row["id"], "action": "delete"}), [])
            self.assertTrue(self.spy.edit_sources.called)
