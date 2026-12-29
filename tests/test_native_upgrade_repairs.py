"""升级修复的范围、状态回执、失败重试与迟到的人工决定。"""
from contextlib import closing
import json
import tempfile
import sys
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, upgrade_repairs as upgrades
from support.conditions import desktop_playback
from support.native_stream import media_server, playback_module
from tests import test_upgrade_repairs as fixture


class Repairs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.native)

    def replay(self, steps):
        results = []
        for impl in (None, self.spy):
            case = fixture.UpgradeRepairTests()
            try:
                case.setUp()
                with patch.object(native_stream, 'extension', return_value=impl):
                    results.append(steps(case))
                    with case.database.read_connection() as db:
                        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                        self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            finally:
                case.doCleanups()
        self.assertEqual(*results)

    def test_a_number_edited_after_preview_is_not_counted_as_repaired(self):
        def steps(case):
            case.asset(1, code='BAD-001', duration=10)
            with case.database.read_connection() as db:
                plan = upgrades._catalog_plan(db, case.root / 'sources')
            self.assertEqual(plan['codes'], [dict(id=1, current='BAD-001', target='SSIS-123')])
            with case.database.write_transaction() as db:
                db.execute("UPDATE asset SET code='USER-481',field_owners=? WHERE id=1",
                           (json.dumps({'code': 'user:manual'}),))
                changed = upgrades._catalog_apply(db, plan)
                self.assertEqual(changed['codes'], 0)
                self.assertEqual(db.execute("SELECT code FROM asset WHERE id=1").fetchone()[0], 'USER-481')
            return changed['codes']
        self.replay(steps)
        self.assertTrue(self.spy.repair_codes.called)

    def test_repair_never_applies_a_filename_that_changed_after_the_plan(self):
        def steps(case):
            case.asset(1, code='BAD-001', duration=12)
            with case.database.read_connection() as db:
                plan = upgrades._catalog_plan(db, case.root / 'sources')
            self.assertEqual(plan['codes'][0]['target'], 'SSIS-123')
            with case.database.write_transaction() as db:
                db.execute("UPDATE asset SET name='PCHX-701.mp4' WHERE id=1")
                changed = upgrades._catalog_apply(db, plan)
                self.assertEqual(changed['codes'], 0)
                self.assertEqual(db.execute("SELECT code FROM asset WHERE id=1").fetchone()[0], 'BAD-001')
            with case.database.read_connection() as db:
                current = upgrades._catalog_plan(db, case.root / 'sources')
            with case.database.write_transaction() as db:
                self.assertEqual(upgrades._catalog_apply(db, current)['codes'], 1)
                self.assertEqual(db.execute("SELECT code FROM asset WHERE id=1").fetchone()[0], 'PCHX-701')
            return current['codes']
        self.replay(steps)

    def test_a_manual_edit_during_backup_is_not_enqueued_by_the_old_code_plan(self):
        from peach.field_owners import write_owned_fields
        def steps(case):
            case.asset(1, duration=12)
            case.asset(2, code='SSIS-123', duration=0)
            backup = case.service._upgrade_backup
            def edited():
                saved = backup()
                with case.database.write_transaction() as db:
                    write_owned_fields(db, [1], {'code': 'USER-801'}, 'user:manual')
                    db.execute('UPDATE asset SET duration=91 WHERE id=2')
                return saved
            with patch.object(case.service, '_upgrade_backup', side_effect=edited):
                case.service.prepare()
            receipt = upgrades._read(case.service.receipt)
            self.assertEqual(receipt['local']['changed']['codes'], 0)
            self.assertNotIn(1, receipt['media_ids'])
            self.assertNotIn(2, receipt['media_ids'])
            self.assertEqual(receipt['local']['changed']['probe_retry'], 0)
            with case.database.read_connection() as db:
                self.assertEqual(db.execute("SELECT code FROM asset WHERE id=1").fetchone()[0], 'USER-801')
            return receipt['local']['changed']['codes'], receipt['media_ids']
        self.replay(steps)
        self.assertTrue(self.spy.repair_probes.called)

    def test_scope_snapshot_and_manual_retry_never_revive_a_cancelled_or_completed_item(self):
        def steps(case):
            case.asset(1, duration=12)
            service = case.service
            service.prepare()
            with patch.object(service, '_plan', return_value=[]):
                started = service.control('start')
                self.assertTrue(started['enabled'])
                saved = upgrades._read(service.receipt)
                self.assertEqual(saved['scope']['asset_max'], 1)
                service.control('pause')
                with case.database.write_transaction() as db:
                    upgrades.upsert_items(db, [
                        dict(rule='media:fixture-' + state, asset_id=1, attempts=2, state=state)
                        for state in ('cancelled','done','failed','deferred')], mode='seed')
                status = service.snapshot()
                self.assertGreaterEqual(status['items'][1]['failed'], 1)
                self.assertGreaterEqual(status['items'][1]['deferred'], 1)
                service.retry()
                with case.database.read_connection() as db:
                    after = list(map(tuple,db.execute("SELECT rule,state,attempts FROM ledger_upgrade_item "
                        "WHERE rule LIKE 'media:fixture-%' ORDER BY rule")))
                self.assertEqual(after, [('media:fixture-cancelled', 'cancelled', 2),
                                         ('media:fixture-deferred', 'pending', 0),
                                         ('media:fixture-done', 'done', 2),
                                         ('media:fixture-failed', 'pending', 0)])
                self.assertFalse(service.snapshot()['enabled'])
                return after
        self.replay(steps)
        self.assertTrue(self.spy.repair_retry.called)
        self.assertTrue(self.spy.repair_summary.called)

    def test_failed_retry_rolls_back_the_saved_receipt_and_the_item_together(self):
        def steps(case):
            service = case.service
            service.prepare()
            receipt = upgrades._read(service.receipt)
            receipt['dispatch_complete'] = True
            service._save_receipt(receipt)
            with case.database.write_transaction() as db:
                upgrades.upsert_items(db, [dict(rule='media:fixture', asset_id=1, state='failed')], mode='seed')
                db.execute("CREATE TRIGGER deny_retry BEFORE UPDATE ON ledger_upgrade_item "
                           "WHEN new.rule='media:fixture' AND new.state='pending' "
                           "BEGIN SELECT RAISE(ABORT,'retry blocked'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'retry blocked'):
                service.retry()
            self.assertTrue(upgrades._read(service.receipt)['dispatch_complete'])
            with case.database.read_connection() as db:
                receipt = db.execute("SELECT result_json FROM ledger_upgrade_repair WHERE id=?",
                                     (upgrades.REVISION,)).fetchone()[0]
                self.assertTrue(json.loads(receipt)['dispatch_complete'])
                self.assertEqual(db.execute("SELECT state FROM ledger_upgrade_item "
                                            "WHERE rule='media:fixture'").fetchone()[0], 'failed')
        self.replay(steps)

    def test_late_job_settlement_cannot_replace_the_new_run_or_its_cancellation(self):
        def steps(case):
            with case.database.write_transaction() as db:
                row = dict(rule='media:fixture', asset_id=1, generation='new', run_id=22, state='cancelled')
                upgrades.upsert_items(db, [row], mode='seed')
                for mode in ['dispatch', 'settle', 'finish']:
                    late = dict(row, state='done', generation='old', run_id=11, result={'late': 1})
                    upgrades.upsert_items(db, [late], mode=mode)
                    self.assertEqual(db.execute("SELECT state FROM ledger_upgrade_item WHERE rule='media:fixture'").fetchone()[0],
                                     'cancelled', mode)
                result = tuple(db.execute("SELECT state,generation,run_id,result_json FROM ledger_upgrade_item "
                                          "WHERE rule='media:fixture'").fetchone())
            self.assertEqual(result, ('cancelled', 'new', 22, '{}'))
            return result
        self.replay(steps)
        self.assertTrue(self.spy.repair_items.called)

    def test_backoff_is_bounded_for_expired_and_corrupt_receipts(self):
        for impl in (None,self.spy):
            with patch.object(native_stream,'extension',return_value=impl):
                self.assertEqual([upgrades.retry_at(x,10) for x in [-1,0,1,2,3,4,5,6,10**100]],
                                 [610,610,610,1210,2410,4810,9610,None,None])
        self.assertTrue(self.spy.repair_retry_at.called)
    def test_large_review_download_is_local_authenticated_and_byte_exact(self):
        import asyncio
        import httpx
        from peach.api import create_app
        from peach.config import PeachSettings
        from peach import settings_file

        async def request(app, peer, token=None, encoding='identity'):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(peer,1234)),
                                         base_url='http://test') as client:
                return await client.get('/api/configuration/upgrade-repairs/review',
                                        headers={'Accept-Encoding': encoding},
                                        params={'t': token} if token else {})

        def steps(case):
            with patch.object(settings_file, 'active', return_value=case.service.config):
                app = create_app(PeachSettings(db_path=case.db, token='fixture', configured=True,
                    follow_state_root=case.root / 'state', entry_links_root=case.root / 'state',
                    cover_root=case.root / 'covers', candidate_root=case.root / 'generated'))
                app.state.upgrade_repairs = case.service
                with closing(app.state.http_transport):
                    self.assertEqual(asyncio.run(request(app, '127.0.0.1')).status_code, 401)
                    self.assertEqual(asyncio.run(request(app, '198.51.100.8', 'fixture')).status_code, 403)
                    self.assertEqual(asyncio.run(request(app, '127.0.0.1', 'fixture')).status_code, 404)
                    raw = json.dumps({'names': ['本机候选'] * 180000}, ensure_ascii=False).encode('utf-8')
                    case.service.root.mkdir(parents=True, exist_ok=True)
                    path = case.service.root / 'catalog-review.json'
                    path.write_bytes(raw)
                    response = asyncio.run(request(app, '127.0.0.1', 'fixture'))
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.headers['content-type'], 'application/json')
                    self.assertEqual(response.headers['content-disposition'], 'attachment; filename="upgrade-review.json"')
                    self.assertEqual(int(response.headers['content-length']), len(raw))
                    self.assertEqual(response.content, raw)
                    compressed = asyncio.run(request(app, '127.0.0.1', 'fixture', 'gzip'))
                    self.assertEqual(compressed.headers.get('content-encoding'), 'gzip')
                    self.assertLess(int(compressed.headers['content-length']), len(raw))
                    self.assertEqual(compressed.content, raw)
                    path.rename(case.root / 'moved-review.json')
                    self.assertEqual(asyncio.run(request(app, '127.0.0.1', 'fixture')).status_code, 404)
                    return len(response.content)
        self.replay(steps)
        self.assertTrue(self.spy.Reader.called)

    def test_a_settlement_cannot_overwrite_worker_results_and_bad_batches_roll_back(self):
        def steps(case):
            row = dict(rule='media:fixture', asset_id=1, generation='file', run_id=12)
            with self.assertRaises(sqlite3.IntegrityError), case.database.write_transaction() as db:
                upgrades.upsert_items(db, [dict(row, state='done'), dict(row, asset_id=2, state='bad')], mode='finish')
            with case.database.write_transaction() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM ledger_upgrade_item').fetchone()[0], 0)
                upgrades.upsert_items(db, [dict(row, state='done', result={'width': 640})], mode='finish')
                upgrades.upsert_items(db, [row], mode='dispatch')
                upgrades.upsert_items(db, [dict(row, state='failed')], mode='settle')
                current = db.execute('SELECT state,result_json FROM ledger_upgrade_item').fetchone()
                self.assertEqual((current[0],json.loads(current[1])),('done',{'width':640}))
                return tuple(current)
        self.replay(steps)

    def test_file_version_and_retry_time_control_eligibility(self):
        def steps(_case):
            answers = []
            for status in ('pending', 'queued', 'failed', 'deferred', 'done', 'cancelled'):
                for deadline in (None, 99.0, 100.0, 101.0):
                    row = {'state':status, 'retry_at':deadline, 'generation':'current'}
                    self.assertFalse(upgrades.settled(row,'replacement',100.0))
                    expected = status in ('queued','done','cancelled') or (
                        status in ('failed','deferred') and (deadline is None or deadline > 100.0))
                    self.assertEqual(upgrades.settled(row,'current',100.0),expected)
                    answers.append(upgrades.settled(row,None,100.0))
            return answers
        self.replay(steps)
        self.assertTrue(self.spy.repair_settled.called)


class RepairControls(unittest.TestCase):
    @desktop_playback
    def test_empty_library_start_pause_resume_and_review_do_not_install_anything(self):
        from peach import media_identity, media_imports, settings_file
        from tests.test_web_e2e import offline_attempts
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        folder = root / 'Fourth'
        folder.mkdir()
        config = settings_file.PeachConfig(server.data, server.data / settings_file.SETTINGS_FILENAME,
            present=True, data_root_found=True, server=settings_file.ServerSettings(port=server.port))
        if sys.platform == 'darwin':
            config = media_identity.configure_sources(config, [
                dict(location='local', root=r'B:\Movies', path=str(folder), library_policy='local', cost='free'),
            ], windows=False)
        else:
            config, _ = media_imports.prepare(config, str(folder))
        settings_file.write(config)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.execute("INSERT INTO ledger_upgrade_item(rule,asset_id,state,attempts,updated_at) "
                       "VALUES('media:fixture',73,'failed',1,'1')")
        server.visit('upgrade-controls')
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM asset').fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT state,attempts FROM ledger_upgrade_item "
                                        "WHERE rule='media:fixture'").fetchone(), ('pending', 0))
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
        state = json.loads((server.data / 'state/upgrade-repairs/receipt.json').read_text('utf-8'))
        self.assertFalse(state['enabled'])
        self.assertEqual(state['scope']['asset_max'], 0)
        self.assertEqual(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy), [])
