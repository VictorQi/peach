"""清理仅作用于复核过的行和受管目录。仅使用合成数据与固定的检查结果。"""
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import data_storage, native_stream, retention_settings, storage_budget, web_links
from peach import web_resource_sync as sync
from peach.user_messages import UserValueError
from support.ledger import fresh_ledger
from support.native_stream import playback_module, link_directory
import test_data_storage as storage
import test_web_links as links
import test_web_resource_sync as resources


class Maintenance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)
        self.enterContext(patch.object(native_stream, "extension", return_value=self.spy))

    def test_reconciliation_skips_a_file_relocated_after_the_storage_check(self):
        fixture = resources.PurgeMissingTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        real = sync._confirm_vanished

        def relocated(rows):
            confirmed = real(rows)
            with fixture.contract.write_transaction() as db:
                db.execute("UPDATE asset SET path=?,name='new.jpg' WHERE id=2", (fixture.OTHER_DIR + r"\new.jpg",))
            return confirmed

        with patch.object(sync, "_confirm_vanished", side_effect=relocated):
            receipt = fixture._run()
        self.assertEqual(fixture.disposals(), {1: None, 2: None, 3: "trash", 4: None})
        self.assertEqual([(r["id"], r["disposal"]) for r in receipt["items"]], [(3, "trash")])
        self.assertEqual((receipt["removed"], receipt["trashed"], receipt["vanished"]), (1, 1, 0))
        self.assertTrue(self.spy.cleanup_missing.called)

    def test_changed_links_survive_the_old_check_and_a_resumed_result_cannot_add_an_unselected_id(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        contract = links.FakeContract(fresh_ledger(root))
        def item(i):
            return {"id": i, "entity": "Mira Example", "link_kind": "official", "label": "page",
                    "url": f"https://example.invalid/{i}", "note": "HTTP 404"}
        with contract.write_transaction() as db:
            db.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                       "VALUES(1,'performer','Mira Example','miraexample','t','t')")
            db.executemany("INSERT INTO entity_link(id,entity_id,link_kind,label,url,hostname,created_at,updated_at) "
                           "VALUES(?,1,'official','page',?,'example.invalid','t','t')", [(i, item(i)["url"]) for i in [1, 2]])
        contract.link_check.state = {"check_id": "local", "status": "complete", "gone": [item(1), item(2)]}
        changed = "https://example.invalid/new"
        def fix_link(_):
            with contract.write_transaction() as db:
                db.execute("UPDATE entity_link SET url=? WHERE id=1", (changed,))
            return 404, ""
        request = {"confirm": True, "ids": [1], "check_id": "local"}
        resume = {"prune_checks": {"confirmed": [item(2)], "completed": [2]}}
        with patch.object(web_links, "_probe", side_effect=fix_link):
            receipt = web_links.w_links_prune(contract, request, resume_state=resume)
        self.assertEqual((receipt["removed"], receipt["marked"]), (0, 0))
        with contract.read_connection() as db:
            self.assertEqual(dict(db.execute("SELECT id,url FROM entity_link")), {1: changed, 2: item(2)["url"]})
        self.assertEqual([row["id"] for row in contract.link_check.snapshot()["gone"]], [2])

    def test_cleanup_never_follows_a_replaced_top_level_segment_directory(self):
        fixture = storage.DataStorageTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        config = fixture.config()
        outside = fixture.base / "shared"
        outside.mkdir()
        keep = outside / "still-in-use.ts"
        keep.write_bytes(b"not a cache")
        segments = config.directory("generated") / "stream-segments"
        segments.parent.mkdir(parents=True, exist_ok=True)
        link_directory(segments, outside)
        result = data_storage.clean(config, "playback")
        self.assertEqual(result["files"], 0)
        self.assertEqual(keep.read_bytes(), b"not a cache")

    def test_reserve_and_retention_remain_exact_across_partial_edits_and_invalid_input(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        rng = random.Random(8764)
        for _ in range(240):
            size = rng.randrange(2**52)
            policy = storage_budget.StoragePolicy(enabled=rng.choice([True, False]),
                                                   minimum_free_gib=rng.choice([0, 2, 17, 1_048_576]))
            with patch.object(native_stream, "extension", return_value=None):
                expected = storage_budget.reserve_bytes(policy, size)
            self.assertEqual(storage_budget.reserve_bytes(policy, size), expected)
        for changes in ({"log_days": 30}, {"backup_keep": 20}, {"log_days": 365, "backup_keep": 2}):
            before = retention_settings.read(root)
            self.assertEqual(retention_settings.save(root, changes), {**before, **changes})
            self.assertEqual(retention_settings.read(root), {**before, **changes})
        old = retention_settings.read(root)
        for value in (True, [], 1, 30.0, 2**70, "90", None):
            with self.subTest(value=value), self.assertRaises(UserValueError):
                retention_settings.save(root, {"backup_keep": 5, "log_days": value})
            self.assertEqual(retention_settings.read(root), old)
        self.assertTrue(self.spy.cleanup_retention.called)
        self.assertTrue(self.spy.cleanup_reserve.called)
