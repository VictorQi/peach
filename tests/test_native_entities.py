"""资料、同名别名、已合并旧链接和分类名册在两本隔离账本上逐字段对照。"""
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, settings_file, web_entity as page
from peach.entities import USER_ALIAS_SOURCE, normalize_entity_name
from support.native_stream import playback_module
from tests.test_native_versions import ledger


def profiles(root):
    session = ledger(root)
    with session.write_transaction() as db:
        names = [(3, "performer", "Rin"), (4, "agency", "Arc"), (5, "studio", "Label"),
                 (6, "studio", "Demo"), (7, "series", "Days"), (8, "creator", "Account"),
                 (9, "studio", "Parent"), (10, "performer", "Old")]
        db.executemany("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at)"
                       " VALUES(?,?,?,?,'t','t')", [(i, k, n, normalize_entity_name(n)) for i, k, n in names])
        db.executemany("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(?,?,?,'test',1)",
                       [(1, 3, "performer"), (4, 3, "performer"), (3, 5, "studio"), (5, 6, "studio"),
                        (4, 7, "series"), (3, 8, "creator"), (8, 10, "performer")])
        db.executemany("INSERT INTO entity_alias(entity_id,alias,normalized_alias,source,confidence)"
                       " VALUES(?,?,?,?,?)", [(1, "小米", "小米", USER_ALIAS_SOURCE, 1),
                       (1, "小米", "小米", "test", 0.3), (1, "同名", "同名", "test", 1),
                       (3, "同名", "同名", "test", 1), (3, "Mira", "mira", "test", 1),
                       (1, "Former", "former", "user:identity-merge:creator", 1)])
        db.execute("INSERT INTO entity_redirect(old_id,target_id,source,merged_at) VALUES"
                   "(99,1,'merge','t'),(98,1,'user:identity-merge:creator','t'),(10,3,'merge','t')")
        db.execute("INSERT INTO entity_membership(member_id,agency_id,source,checked_at)"
                   " VALUES(1,4,'test','t'),(3,4,'test','t')")
        db.execute("INSERT INTO label_maker(label_id,maker_id,source,confidence,checked_at)"
                   " VALUES(5,6,'test',1,'t'),(6,9,'test',1,'t')")
        db.execute("UPDATE asset SET release_date='2025-01-01' WHERE id IN (1,4)")
        db.execute("UPDATE asset SET release_date='2026-01-01' WHERE id IN (6,7)")
    return session


class EntityReads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        cfg = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(root / "config")})
        self.enterContext(patch.object(settings_file, "active", return_value=cfg))
        self.before = profiles(root / "before")
        self.after = profiles(root / "after")

    def compare(self, read):
        with patch.object(native_stream, "extension", return_value=None):
            expected = read(self.before)
        module = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=module):
            self.assertEqual(read(self.after), expected)
        return expected, module

    def test_aliases_conflicts_tombstones_and_roster_match_original_profiles(self):
        queries = [dict(kind="performer", name=n) for n in ("小米", "同名", "Mira", "missing")]
        queries += [dict(kind="performer", id=i) for i in (99, 10, 100, "1.1", "０９", "0", "-1", str(2**63))]
        queries += [dict(kind="creator", id=98), dict(kind="creator", name="Former")]
        queries += [dict(kind=k, id=i) for i, k in enumerate(
            ["performer", "tag", "performer", "agency", "studio", "studio", "series", "creator", "studio"], 1)]
        result, module = self.compare(lambda c: [page.q_entity(c, q) for q in queries])
        self.assertEqual(result[0]["id"], 1)
        self.assertEqual(result[0]["user_aliases"], ["小米"])
        self.assertEqual(result[0]["aliases"].count("小米"), 1)
        self.assertEqual(result[1], {"error": "not found"})
        self.assertEqual([result[i]["id"] for i in (2, 4, 5)], [1, 1, 10])
        self.assertEqual(result[12], result[13])
        self.assertEqual(result[12]["redirect"]["kind"], "performer")
        self.assertEqual(result[17]["member_count"], 2)
        self.assertEqual(result[18]["maker"]["id"], 6)
        self.assertEqual(result[-1]["labels"][0]["n"], result[-1]["asset_count"])
        module.entity_profile.assert_called()
        module.entity_relations.assert_called()

    def test_index_sorts_categories_and_unknown_values_are_bound_before_paging(self):
        rng = random.Random(8173)
        cases = [(k, "", 2, 0, "", "") for k in page.INDEX_ENTITY_KINDS] + [("tags", "", 2, 0, "", "")]
        for _ in range(128):
            cases.append((rng.choice([*page.INDEX_ENTITY_KINDS, "tags"]),
                          rng.choice(["", "a", "M", "名", "%", "' OR 1=1 --"]), rng.randrange(1, 5), rng.randrange(3),
                          rng.choice(["", "all", "hidden", "seller", "invalid", "animation"]),
                          rng.choice(["name-asc", "name-desc", "count-asc", "count-desc", "", "1;DELETE"])))
        result, module = self.compare(lambda c: [page.q_index(c, *case) for case in cases])
        self.assertEqual(result[3]["items"][0]["members"], 2)
        self.assertEqual(result[2]["items"][0]["entity_id"], 9)
        self.assertTrue(result[0]["has_more"])
        module.entity_index.assert_called()

    def test_profile_and_works_share_exact_alias_resolution_and_recursive_scope(self):
        from peach.web_catalog import q_items

        def read(c):
            return [q_items(c, {kind: name, "sort": "new", "dir": "asc"})
                    for kind, name in [("performer", "小米"), ("performer", "同名"),
                                       ("agency", "Arc"), ("studio", "Parent"), ("series", "Days")]]
        results, module = self.compare(read)
        self.assertGreater(results[0]["total"], 0)
        self.assertEqual(results[1]["total"], 0)
        self.assertEqual(results[0]["total"], results[2]["total"])
        self.assertEqual([row["id"] for row in results[3]["items"]], [3, 5])
        self.assertEqual([row["id"] for row in results[4]["items"]], [4])
        module.entity_profile.assert_called()

    def test_shapes_agree_with_deep_links_and_latest_visible_release(self):
        def read(c):
            with c.read_connection() as db:
                person = page._query_entity(db, "performer", "小米", None)
                shape = page.entity_page_shape(c, db, person)
            return shape, page.q_entity_shapes(c, {}), page.q_entity_latest(c, {"ids": "1,3,8,1,x,0"})
        result, module = self.compare(read)
        self.assertIn("costars", result[0]["parts"])
        self.assertEqual(result[2]["items"]["1"]["id"], 4)
        module.entity_shape.assert_called()
        module.entity_latest.assert_called()

    def test_agency_galleries_deduplicate_people_and_keep_one_seed_across_pages(self):
        for contract in (self.before, self.after):
            with contract.write_transaction() as db:
                for i in range(10, 22):
                    name = f"{i:03}.jpg"
                    db.execute("INSERT INTO asset(id,location,path,name,medium,size) VALUES(?,'local',?,?,'image',123)",
                               (i, f"D:/A/{i % 2}/{name}", name))
                    db.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence)"
                               " VALUES(?,1,'performer','test',1),(?,3,'performer','test',1)", (i, i))
                db.execute("UPDATE asset SET disposal='vanished' WHERE id=20")

        def read(c):
            agency = {"kind": "agency", "name": "Arc", "limit": "5", "seed": "-13784"}
            return (page.q_entity_photos(c, agency), page.q_entity_photos(c, dict(agency, offset="5")),
                    page.q_entity_photos(c, dict(agency, limit=600)), page.q_photo_set(c, {"id": "10"}),
                    page.q_photo_set(c, {"id": "1"}), page.q_photo_set(c, {"id": "10", "seed": "90001", "limit": 2}))

        data, module = self.compare(read)
        self.assertEqual(data[2]["total"], 11)
        self.assertEqual(sum(row["bytes"] for row in data[2]["sets"]), 11 * 123)
        self.assertEqual(data[0]["items"] + data[1]["items"], data[2]["items"][:10])
        self.assertEqual([row["id"] for row in data[3]["items"]], [10, 12, 14, 16, 18])
        self.assertEqual(data[4], {"error": "not found"})
        self.assertTrue(data[5]["has_more"])
        module.entity_photos.assert_called()
        module.photo_set.assert_called()

    def test_bad_suggestion_ids_cannot_break_valid_results(self):
        good = page.q_entity_latest(self.before, {"ids": "1,3"})
        bad = "²,1," + "9" * 5000 + ",3,9223372036854775808"
        for module in (None, self.module):
            with self.subTest(native=bool(module)), patch.object(native_stream, "extension", return_value=module):
                self.assertEqual(page.q_entity_latest(self.after, {"ids": bad}), good)
