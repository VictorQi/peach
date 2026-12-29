"""在同一套资源同步 API 上对照两份隔离的挂载和账本。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, web_batch as batch, web_resource_sync as sync
from peach.web_router import GET_HANDLERS
from support.conditions import desktop_playback
from support.native_stream import playback_module, playback_sample
from tests import test_web_resource_sync as fixture


class ResourceScan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.native)

    def replay(self, steps):
        results = []
        for impl in (None, self.spy):
            case = fixture.PurgeMissingTests()
            try:
                case.setUp()
                with closing(sqlite3.connect(case.db_path)) as db, db:
                    db.executemany("INSERT OR IGNORE INTO profile(id,user_id,name,created_at,updated_at) "
                                   "VALUES(?,'local',?,'2026-01-01','2026-01-01')",
                                   [('default', 'Fixture'), ('another', 'Second')])
                with patch.object(native_stream, 'extension', return_value=impl), case._synced():
                    results.append(steps(case))
                    with case.contract.read_connection() as db:
                        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                        self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
                    self.assertEqual((case.mount / 'creator/P/001.jpg').read_bytes(), b'x')
            finally:
                case.tearDown()
                case.doCleanups()
        self.assertEqual(*results)

    def test_holder_lookup_uses_all_profiles_and_one_statement_per_batch(self):
        from peach import personal_records
        def steps(case):
            statements = []
            with case.contract.read_connection() as db:
                db.set_trace_callback(statements.append)
                observed = personal_records.record_holders(db, [1, 2, 2, *range(3, 805)])
                db.set_trace_callback(None)
            self.assertEqual(observed, {2, 4})
            if native_stream.extension() is not None:
                self.assertLessEqual(len(statements), 3)
            return observed
        self.replay(steps)
        self.assertTrue(self.spy.resource_holders.called)

    def test_a_cancelled_read_does_not_enqueue_the_entire_library(self):
        submitted = []
        ready, release = threading.Event(), threading.Event()
        class CountingPool(ThreadPoolExecutor):
            def submit(self, *args, **kwargs):
                future = super().submit(*args, **kwargs)
                submitted.append(future)
                if len(submitted) == sync.RESOURCE_SCAN_WORKERS:
                    ready.set()
                return future

        def interrupted(paths):
            self.assertTrue(release.wait(8))
            raise InterruptedError('stop')

        rows = [dict(path='clip.mp4') for _ in range(160)]
        with (patch.object(sync, 'ThreadPoolExecutor', CountingPool), patch.object(sync, 'CONFIRM_BATCH', 1),
              patch.object(sync.media_io, 'paths_present', side_effect=interrupted), ThreadPoolExecutor(1) as pool):
            runner = pool.submit(sync._confirm_vanished, rows)
            try:
                self.assertTrue(ready.wait(5))
            finally:
                release.set()
            with self.assertRaises(InterruptedError):
                runner.result(timeout=10)
        self.assertLessEqual(len(submitted), sync.RESOURCE_SCAN_WORKERS + 1)

    def test_listing_errors_never_count_as_deletion_and_windows_names_keep_unicode_folding(self):
        expected = {'strasse.mp4': [4, 1], '目录': [3], 'gone': [7, 8]}
        entries = [SimpleNamespace(name='Straße.MP4', directory=False, error=None),
                   SimpleNamespace(name='目录', directory=True, error='denied'),
                   SimpleNamespace(name='gone', directory=True, error=None)]
        for listing, result in [(entries, ([7, 8], 1)), (PermissionError(), ([], 5)),
                                (FileNotFoundError(), ([4, 1, 3, 7, 8], 0)), (TimeoutError(), ([], 5))]:
            for impl in (None, self.spy):
                with patch.object(native_stream, 'extension', return_value=impl):
                    self.assertEqual(sync._compare_listing(expected, listing), result)
        self.assertTrue(self.spy.resource_listing.called)

    def test_late_watch_queue_item_survives_the_last_storage_check(self):
        def steps(case):
            scan = fixture.finish_scan(case.contract)
            self.assertEqual(scan['purge'], 1)
            stage = batch.stage_purge

            def queued(*args, **kwargs):
                result = stage(*args, **kwargs)
                with closing(sqlite3.connect(case.db_path)) as db, db:
                    db.execute("INSERT INTO watch_queue(profile_id,asset_id,added_at) VALUES('another',3,'2026-12-29')")
                return result

            with patch.object(batch, 'stage_purge', side_effect=queued):
                result = sync.w_resource_sync_apply(case.contract, dict(
                    confirm=True, scan_id=scan['scan_id'], clean_cache=False))
            self.assertEqual(result['purged'], 0)
            self.assertEqual(result['blocked_count'], 1)
            self.assertEqual(result['blocked'][0]['id'], 3)
            self.assertEqual(case.ids(), [1, 2, 3, 4])
            with case.contract.read_connection() as db:
                self.assertEqual(db.execute("SELECT asset_id FROM watch_queue WHERE profile_id='another'").fetchone()[0], 3)
                self.assertIsNone(db.execute('SELECT disposal FROM asset WHERE id=3').fetchone()[0])
            return result
        self.replay(steps)
        self.assertTrue(self.spy.resource_holders.called)

    def test_a_late_restore_or_reclassification_cannot_be_purged_from_the_old_observation(self):
        def steps(case):
            scan = fixture.finish_scan(case.contract)
            stage = batch.stage_purge
            def changed(*args, **kwargs):
                result = stage(*args, **kwargs)
                with closing(sqlite3.connect(case.db_path)) as db, db:
                    db.execute("UPDATE asset SET disposal='trash',disposal_reason='manual' WHERE id=3")
                return result
            with patch.object(batch, 'stage_purge', side_effect=changed):
                result = sync.w_resource_sync_apply(case.contract, dict(
                    confirm=True, scan_id=scan['scan_id'], clean_cache=False))
            self.assertEqual(result['purged'], 0)
            self.assertEqual(result['blocked_count'], 1)
            self.assertEqual(case.ids(), [1, 2, 3, 4])
            return result
        self.replay(steps)

    def test_replacing_a_local_root_at_the_same_path_expires_a_pending_cleanup(self):
        def steps(case):
            mount = case.root / 'mapped-local'
            (mount / 'empty').mkdir(parents=True)
            with patch.object(sync, 'LOCATION_ROOT_DECLARATIONS', {'local': (str(mount),)}), \
                    patch.object(sync, 'source_is_online', return_value=True):
                scan = fixture.finish_scan(case.contract)
                self.assertEqual(scan['empty'], 1)
                self.assertNotIn(str(mount), json.dumps(scan))
                mount.rename(case.root / 'old-root')
                (mount / 'empty').mkdir(parents=True)
                with self.assertRaises(ValueError):
                    sync.w_resource_sync_apply(case.contract, dict(confirm=True, scan_id=scan['scan_id'], clean_cache=False))
                self.assertTrue((mount / 'empty').is_dir())
                self.assertTrue((case.root / 'old-root' / 'empty').is_dir())
            return case.ids()
        self.replay(steps)

    def test_a_checkpoint_from_an_earlier_scan_cannot_skip_current_checks(self):
        def steps(case):
            scan = fixture.finish_scan(case.contract)
            with self.assertRaises(ValueError):
                sync.w_resource_sync_apply(case.contract, dict(confirm=True, scan_id=scan['scan_id'], clean_cache=False),
                    resume_state={'apply_scan_id': 'previous', 'apply_receipt': {'ok': True}})
            with self.assertRaises(ValueError):
                sync.w_resource_sync_apply(case.contract, dict(confirm=True, scan_id=scan['scan_id'], clean_cache=False),
                    resume_state={'apply_receipt': {'ok': True}})
            self.assertEqual(case.ids(), [1, 2, 3, 4])
            return scan['missing']
        self.replay(steps)

    def test_the_three_routes_share_auth_idle_status_and_confirmation_checks(self):
        from peach.api import create_app
        from peach.config import PeachSettings
        from support.web import route_client
        def steps(case):
            app = create_app(PeachSettings(configured=True, db_path=case.contract.db_path, token='fixture',
                follow_state_root=case.root/'state', entry_links_root=case.root/'state',
                candidate_root=case.root/'generated', cover_root=case.root/'covers'))
            requests = [('GET', 'apply', None), ('POST', 'scan', {'background': True, 'status_only': True}),
                        ('POST', 'apply', {'confirm': False}), ('POST', 'apply', {'confirm': True, 'scan_id': 'expired'})]
            replies = []
            with closing(app.state.http_transport), route_client(app) as client:
                for method, name, body in requests:
                    path = '/api/resource-sync/' + name
                    self.assertEqual(client.request(method, path, json=body).status_code, 401)
                    result = client.request(method, path, params={'t': 'fixture'}, json=body)
                    self.assertEqual(result.status_code, 400 if method == 'POST' and name == 'apply' else 200)
                    replies.append(result.json())
            self.assertEqual(replies[0], {'status': 'idle'})
            self.assertEqual(replies[1]['status'], 'idle')
            self.assertEqual(case.ids(), [1, 2, 3, 4])
            return replies
        self.replay(steps)

    def test_new_root_is_left_untouched_when_swapped_during_the_record_recheck(self):
        def steps(case):
            mount = case.root / 'local'
            (mount / 'empty').mkdir(parents=True)
            with patch.object(sync, 'LOCATION_ROOT_DECLARATIONS', {'local': (str(mount),)}), \
                    patch.object(sync, 'source_is_online', return_value=True):
                scan = fixture.finish_scan(case.contract)
                def swap(*_args):
                    mount.rename(case.root / 'old-root')
                    (mount / 'empty').mkdir(parents=True)
                    return [], [], dict(purged=0, blocked=[], empty_dirs_removed=0)
                with patch.object(sync, '_apply_missing_records', side_effect=swap), self.assertRaises(ValueError):
                    sync.w_resource_sync_apply(case.contract, dict(confirm=True, scan_id=scan['scan_id'], clean_cache=False))
                self.assertTrue((mount / 'empty').is_dir())
                self.assertTrue((case.root / 'old-root' / 'empty').is_dir())
            return case.ids()
        self.replay(steps)

    def test_two_apply_requests_share_neither_confirmation_nor_cleanup(self):
        def steps(case):
            scan = fixture.finish_scan(case.contract)
            request = dict(confirm=True, scan_id=scan['scan_id'], clean_cache=False)
            for invalid in [dict(request, confirm=1), dict(request, scan_id='old')]:
                with self.assertRaises(ValueError):
                    sync.w_resource_sync_apply(case.contract, invalid)
            started, resume = threading.Event(), threading.Event()
            original = sync._apply_missing_records
            def pause(*args):
                if not started.is_set():
                    started.set()
                    self.assertTrue(resume.wait(8))
                return original(*args)
            with patch.object(sync, '_apply_missing_records', side_effect=pause) as process, ThreadPoolExecutor(1) as pool:
                first = pool.submit(sync.w_resource_sync_apply, case.contract, request)
                try:
                    self.assertTrue(started.wait(5))
                    with self.assertRaises(ValueError):
                        sync.w_resource_sync_apply(case.contract, request)
                finally:
                    resume.set()
                result = first.result(timeout=10)
                self.assertEqual(process.call_count, 1)
            with self.assertRaises(ValueError):
                sync.w_resource_sync_apply(case.contract, request)
            self.assertEqual((result['purged'], result['vanished']), (1, 1))
            return result, case.ids()
        self.replay(steps)
        self.assertTrue(self.spy.resource_scan_valid.called)

    def test_cancellation_then_resume_consumes_each_row_once_and_status_omits_private_checkpoints(self):
        def steps(case):
            scan = fixture.finish_scan(case.contract)
            self.assertEqual((scan['purge'], scan['vanish']), (1, 1))
            self.assertNotIn('empty_dirs', scan)
            self.assertNotIn('vanished_ids', scan)
            body = dict(confirm=True, scan_id=scan['scan_id'], clean_cache=False)
            saved = {}
            def checkpoint(**data):
                saved.update(data)
                return 'apply_checkpoint' not in data
            with self.assertRaises(InterruptedError):
                sync.w_resource_sync_apply(case.contract, body, checkpoint=checkpoint)
            with patch.object(sync, '_recheck_vanished', side_effect=AssertionError('repeated batch')):
                result = sync.w_resource_sync_apply(case.contract, body, resume_state=saved)
            self.assertEqual((result['purged'], result['vanished']), (1, 1))
            internal = dict(result, status='complete', job_id='run', apply_checkpoint={'processed': [3]},
                            cache_checkpoint={'file': str(case.mount)}, apply_receipt=result)
            with patch.object(case.contract.resource_apply_job, 'snapshot', return_value=internal):
                visible = GET_HANDLERS['/api/resource-sync/apply'](case.contract, {})
            self.assertNotIn('checkpoint', json.dumps(visible))
            self.assertNotIn('apply_receipt', visible)
            self.assertNotIn(str(case.mount), json.dumps(visible))
            self.assertIn('cache_checkpoint', internal)
            self.assertEqual(visible, dict(result, status='complete', job_id='run'))
            return visible
        self.replay(steps)
        self.assertTrue(self.spy.resource_pending.called)
        self.assertTrue(self.spy.resource_summary.called)


class ResourcePage(unittest.TestCase):
    @desktop_playback
    def test_cancel_then_confirm_only_the_new_empty_directory_in_the_original_page(self):
        server, movie = playback_sample(self)
        empty = movie.parent / 'empty-resource-fixture'
        empty.mkdir()
        digest = hashlib.sha256(movie.read_bytes()).digest()
        server.visit('resource-clean', released=movie)
        self.assertFalse(empty.exists())
        self.assertEqual(hashlib.sha256(movie.read_bytes()).digest(), digest)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute('SELECT id,disposal FROM asset').fetchall(), [(1, None)])
            self.assertEqual(db.execute("SELECT status FROM task_run WHERE task_key='resource-apply'").fetchall(),
                             [('succeeded',)])
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
