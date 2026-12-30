"""原想要清单与 Next 的文件名、过期选择、撤销和慢请求回执用例。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, wants, web_wants
from peach.user_messages import UserValueError
from peach.web_contract import WebContract
from peach.web_router import dispatch_api_get, dispatch_api_post
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import media_server, playback_module

NOW = '2026-12-29T08:00:00.000Z'


def change(contract, action, **body):
    return dispatch_api_post(contract, '/api/wants', dict(action=action, **body))


def saved(contract):
    with contract.database.read_connection() as db:
        return wants.list_rows(db)


def shell(db):
    db.execute("INSERT INTO feed_discovery(id,code,title,release_date,discovered_at,scraped_at,ignored_at) "
               "VALUES(17,'PCHX-701','远山记录','2999-01-01','2026-01-01','2999-01-01','x')")


class WantContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.native)

    def replay(self, steps):
        results = []
        for impl in (None, self.spy):
            with tempfile.TemporaryDirectory() as root, patch.object(native_stream, 'extension', return_value=impl), \
                    patch.object(wants, 'stamp', return_value=NOW), patch.object(web_wants, 'start_scrape'):
                contract = WebContract(fresh_ledger(root))
                try:
                    contract.followups.stop()
                    contract.cover_root = Path(root).resolve() / 'covers'
                    contract.follow_secrets_root = Path(root).resolve() / 'secrets'
                    result = steps(contract)
                    with contract.database.read_connection() as db:
                        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                        self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                    results.append((result, saved(contract)))
                finally:
                    contract.stop_background_jobs()
        self.assertEqual(*results)

    def test_filename_feed_and_follow_use_the_same_keys_as_catalog(self):
        def steps(c):
            with c.database.write_transaction() as db:
                shell(db)
                db.execute("INSERT INTO follow_source(id,provider,ref,label,url,semantics,created_at,updated_at)"
                           " VALUES(2,'rule34video','ref','Creator','https://source.test/','work','x','x')")
                db.execute("INSERT INTO follow_item(id,source_id,external_id,title,url,release_key,status,"
                           "published_at,first_seen_at,last_seen_at) VALUES(4,2,'9','标题','https://source.test/9',"
                           "'r','ignored','2026-09-20T10:00:00Z','x','x')")
            added = change(c, 'add', code='PCHX-701-CD1.mp4')
            self.assertTrue(added['created'])
            self.assertEqual(added['want']['title'], '远山记录')
            self.assertFalse(change(c, 'add', feed=17)['created'])
            alias = change(c, 'add', code='865TEST-03201-javgg.net.mp4')
            self.assertEqual(alias['want']['code'], '865TEST-3201')
            self.assertFalse(change(c, 'add', code='865TEST-3201')['created'])
            follow = change(c, 'add', follow=4)
            self.assertFalse(change(c, 'add', follow=4)['created'])
            self.assertEqual(dispatch_api_get(c, '/api/wants', {'follow': '4'})['want'], follow['want'])
            with c.database.read_connection() as db:
                self.assertEqual(db.execute("SELECT status FROM follow_item").fetchone()[0], 'seen')
                self.assertIsNone(db.execute("SELECT ignored_at FROM feed_discovery").fetchone()[0])
            with patch('peach.wants_magnets.search_for') as search:
                for want in [added, follow]:
                    got = dispatch_api_get(c, '/api/wants/magnets', {'id': str(want['want']['id'])})
                    self.assertEqual(got['state'], 'unavailable')
                search.assert_not_called()
            return dispatch_api_get(c, '/api/wants', {})
        self.replay(steps)
        for name in ('want_register', 'want_follow', 'want_list', 'want_status', 'want_input'):
            self.assertTrue(getattr(self.spy, name).called, name)

    def test_ambiguous_or_unsafe_inputs_are_not_reduced_to_the_first_code(self):
        def steps(c):
            for raw in ('BAD-001 ABC-004.mp4', 'C:\\PCHX-701.mp4', 'https://source.test/PCHX-701',
                        'PCHX-701\n', ' ' * 512 + 'PCHX-701', 'PCHX-701\x00', [], True):
                with self.subTest(raw=raw), self.assertRaises(ValueError):
                    change(c, 'add', code=raw)
            with self.assertRaisesRegex(UserValueError, '512') as failure:
                change(c, 'add', code='/private/example/PCHX-701.mp4')
            self.assertNotIn('private', str(failure.exception))
            self.assertEqual(saved(c), [])
        self.replay(steps)

    def test_selection_is_bounded_deduplicated_and_atomic(self):
        def steps(c):
            change(c, 'add', code='PCHX-701')
            for ids in ([1, True], [1, 0], [1, 1 << 63], [1, 2], [1] * 1001):
                with self.subTest(ids=ids[:2]), self.assertRaises(ValueError):
                    change(c, 'remove', ids=ids)
                self.assertEqual(len(saved(c)), 1)
            receipt = change(c, 'remove', ids=[1, 1])
            self.assertEqual(receipt['affected'], 1)
            return receipt
        self.replay(steps)
        self.assertTrue(self.spy.want_change.called)

    def test_undo_cannot_overwrite_a_reused_id_or_restore_part_of_a_batch(self):
        def steps(c):
            for code in ('PCHX-701', 'PCHX-702', 'PCHX-703'):
                change(c, 'add', code=code)
            old = change(c, 'remove', ids=[1, 3])['previous']
            new = change(c, 'add', code='PCHX-704')['want']
            self.assertEqual(new['id'], 3)
            with self.assertRaises(UserValueError):
                change(c, 'restore', rows=old)
            self.assertEqual([item['code'] for item in saved(c)], ['PCHX-704', 'PCHX-702'])
            with self.assertRaises(ValueError), c.database.write_transaction() as db:
                wants.restore_rows(db, old)
            self.assertEqual([item['code'] for item in saved(c)], ['PCHX-704', 'PCHX-702'])
        self.replay(steps)

    def test_undo_is_single_use_and_only_accepts_the_returned_values(self):
        def steps(c):
            change(c, 'add', code='PCHX-701')
            old = change(c, 'remove', ids=[1])['previous']
            with self.assertRaises(UserValueError):
                change(c, 'restore', rows=[dict(old[0], title='wrong')])
            self.assertFalse(saved(c))
            # 回执允许 JSON 键顺序变化。两次并发撤销只有一次能成功。
            def undo():
                try:
                    return change(c, 'restore', rows=json.loads(json.dumps(old, sort_keys=True)))['affected']
                except UserValueError:
                    return 0
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(lambda _: undo(), range(2))), [0, 1])
            self.assertIsNone(saved(c)[0]['title'])
        self.replay(steps)
        self.assertTrue(self.spy.want_restore.called)

    def test_undo_expires_after_ten_changes_or_another_server(self):
        def steps(c):
            for n in range(11):
                change(c, 'add', code=f'PCHX-{700+n}')
            receipts = [change(c, 'remove', ids=[n])['previous'] for n in range(1, 12)]
            with self.assertRaises(UserValueError):
                change(c, 'restore', rows=receipts[0])
            other = WebContract(c.database.db_path)
            try:
                with self.assertRaises(UserValueError):
                    change(other, 'restore', rows=receipts[-1])
            finally:
                other.stop_background_jobs()
            for previous in reversed(receipts[1:]):
                self.assertEqual(change(c, 'restore', rows=previous)['affected'], 1)
            with self.assertRaises(UserValueError):
                change(c, 'restore', rows=receipts[0])
        self.replay(steps)

    def test_reset_does_not_revert_an_acquisition_or_a_new_search(self):
        def steps(c):
            for number in (701, 702, 703):
                change(c, 'add', code=f'PCHX-{number}')
            with c.database.write_transaction() as db:
                db.execute("UPDATE want_item SET state='given_up',search_count=3,given_up_at='x'")
                db.execute("UPDATE want_item SET state='acquired' WHERE id=3")
            receipt = change(c, 'reset', ids=[1, 2, 3])
            self.assertEqual(receipt['affected'], 2)
            self.assertEqual(len(receipt['previous']), 2)
            with c.database.write_transaction() as db:
                wants.record_search(db, 2, 'none', now='later')
            with self.assertRaises(UserValueError):
                change(c, 'restore', rows=receipt['previous'])
            self.assertEqual([(r['state'], r['search_count']) for r in saved(c)],
                             [('acquired', 3), ('wanted', 1), ('wanted', 0)])
        self.replay(steps)
        self.assertTrue(self.spy.want_search.called)

    def test_late_metadata_and_resources_do_not_land_on_a_new_registration(self):
        def steps(c):
            change(c, 'add', code='PCHX-701')
            def replace(code):
                change(c, 'remove', ids=[1])
                change(c, 'add', code=code)
            def fetch(*args, **kwargs):
                replace('PCHX-702')
                return {'title': 'old title'}, None
            def failed(*args, **kwargs):
                replace('PCHX-703')
                raise ValueError('old error')
            def search(*args, **kwargs):
                replace('PCHX-704')
                return 'none', '', None
            with patch.object(web_wants.feed_followup, 'ensure_cover') as cover:
                for callback in (fetch, failed):
                    with patch.object(web_wants.feed_followup, 'collect', side_effect=callback):
                        self.assertEqual(web_wants._scrape_one(c, lambda: None, 1), (False, False))
                cover.assert_not_called()
            with patch.object(web_wants, '_search_one', side_effect=search):
                self.assertEqual(web_wants.search(c)['none'], 0)
            row, = saved(c)
            self.assertEqual(row['code'], 'PCHX-704')
            for key in ['scraped_at', 'scrape_error', 'title', 'last_search_at', 'last_search_outcome']:
                self.assertIsNone(row[key])
        self.replay(steps)

    def test_stale_selection_does_not_remove_the_new_occupant_or_another_chosen_row(self):
        def steps(c):
            original = [change(c, 'add', code=code)['want'] for code in ('PCHX-701', 'PCHX-702')]
            expected = [{key: row[key] for key in ('id', 'code', 'follow_item_id', 'created_at')} for row in original]
            change(c, 'remove', ids=[2])
            change(c, 'add', code='PCHX-703')
            for action in ('reset', 'remove'):
                with self.assertRaises(UserValueError):
                    change(c, action, ids=[1, 2], expected=expected)
            self.assertEqual([row['code'] for row in saved(c)], ['PCHX-703', 'PCHX-701'])
            removed = change(c, 'remove', ids=[1], expected=expected[:1])
            self.assertEqual(removed['affected'], 1)
            c.database.record_restored()
            with self.assertRaises(UserValueError):
                change(c, 'restore', rows=removed['previous'])
        self.replay(steps)

    def test_rollback_keeps_the_receipt_until_every_row_can_be_restored(self):
        def steps(c):
            for code in ('PCHX-701', 'PCHX-702'):
                change(c, 'add', code=code)
            previous = change(c, 'remove', ids=[1, 2])['previous']
            with c.database.write_transaction() as db:
                db.execute("CREATE TRIGGER stop_second BEFORE INSERT ON want_item WHEN new.id=2"
                           " BEGIN SELECT RAISE(ABORT, 'fixture'); END")
            with self.assertRaises(UserValueError):
                change(c, 'restore', rows=previous)
            self.assertFalse(saved(c))
            with c.database.write_transaction() as db:
                db.execute("DROP TRIGGER stop_second")
            self.assertEqual(change(c, 'restore', rows=previous)['affected'], 2)
        self.replay(steps)

    def test_video_presence_is_checked_once_for_all_pending_titles(self):
        def steps(c):
            with c.database.write_transaction() as db:
                # 临时只读投影没有媒体路径，不修改馆藏表。
                db.execute('CREATE TEMP TABLE asset(code TEXT,medium TEXT,disposal TEXT,name TEXT)')
                for n in range(51):
                    wants.add_code(db, f'PCHX-{700+n}')
                db.executemany("INSERT INTO temp.asset(code,medium,disposal) VALUES(?,?,?)", [
                    ('PCHX-700', 'image', None), ('PCHX-701', 'video', 'vanished'),
                    ('PCHX-702', 'video', None), ('PCHX-703', 'video', 'trash'),
                    *((f'ABCD-{n}', 'video', None) for n in range(300, 380))])
                with patch.object(wants, 'normalise_code_key', wraps=wants.normalise_code_key) as normalise:
                    rows = [r.code for r in wants.pending_targets(db)]
                self.assertEqual(rows, ['PCHX-700', 'PCHX-701', *(f'PCHX-{n}' for n in range(704, 751))])
                self.assertLessEqual(normalise.call_count, 82)
                db.executemany("INSERT INTO temp.asset(code,medium,disposal,name) VALUES(?,?,?,?)", [
                    (None, "video", None, "PCHX-704.mp4"),
                    ("", "video", "trash", "PCHX-705.mp4"),
                    ("ABCD-381", "video", None, "PCHX-706.mp4"),
                    (None, "image", None, "PCHX-707.jpg"),
                    (None, "video", "vanished", "PCHX-708.mp4")])
                self.assertEqual([row.code for row in wants.pending_targets(db)],
                                 [code for code in rows if code not in {"PCHX-704", "PCHX-705"}])
            return rows
        self.replay(steps)
        self.assertTrue(self.spy.want_pending.called)

    def test_matching_legacy_examples_and_eighty_ordered_writes(self):
        def steps(c):
            codes = ('FC2-PPV-3701252', 'abp00999', 'MCDV-09', 'n1234', 'ABW-359',
                     '259LUXU-1475', '[site.cc]abw358-C.mp4', 'HEYZO-1234')
            for code in codes:
                self.assertTrue(change(c, 'add', code=code)['created'])
            with c.database.write_transaction() as db:
                db.execute("UPDATE want_item SET state='given_up',search_count=3,given_up_at='then'")
                db.execute("UPDATE want_item SET state='acquired' WHERE id=1")
            def snapshot():
                return [(row['id'], row['state'], row['search_count']) for row in saved(c)]
            seed = 0x300129
            def pick(size):
                nonlocal seed
                seed = (seed * 1664525 + 1013904223) & 0xffffffff
                return (seed >> 10) % size
            rows, history = snapshot(), []
            for i in range(80):
                if i > 12 and history and (not rows or pick(3) == 0):
                    receipt, rows = history.pop()
                    change(c, 'restore', rows=receipt)
                    with self.assertRaises(UserValueError):
                        change(c, 'restore', rows=receipt)
                else:
                    action = 'reset' if i < 12 or pick(2) == 0 else 'remove'
                    ids = [2] if i < 12 else [rows[pick(len(rows))][0] for _ in range(1 + pick(4))]
                    selected = {key for key, state, _ in rows if key in ids and
                                (action == 'remove' or state != 'acquired')}
                    receipt = change(c, action, ids=ids)
                    self.assertEqual(receipt['affected'], len(selected))
                    if selected:
                        history.append((receipt['previous'], rows))
                        if len(history) > 10:
                            with self.assertRaises(UserValueError):
                                change(c, 'restore', rows=history.pop(0)[0])
                        rows = [(row[0], 'wanted', 0) if row[0] in selected else row for row in rows
                                if action == 'reset' or row[0] not in selected]
                self.assertEqual(snapshot(), rows, f'step {i+1}')
                if not rows and not history:
                    break
        self.replay(steps)

    def test_age_boundaries_and_no_release_metadata(self):
        today = date(2026, 12, 29)
        for state in ('wanted', 'given_up', 'acquired'):
            for raw in ['bad', None, *((today + timedelta(days=i)).isoformat() for i in [-91, -90, -89, 0, 1])]:
                row = {'state': state, 'release_date': raw}
                with patch.object(native_stream, 'extension', return_value=None):
                    expected = wants.phase(row, today), wants.is_fresh(raw, today)
                with patch.object(native_stream, 'extension', return_value=self.spy):
                    self.assertEqual((wants.phase(row, today), wants.is_fresh(raw, today)), expected)
        self.assertTrue(self.spy.want_status.called)


class WantPage(unittest.TestCase):
    @desktop_playback
    def test_resource_retry_filter_and_layout_in_authenticated_contexts(self):
        from tests.test_web_e2e import offline_attempts
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        server.visit('want-resources.test.ts')
        self.assertEqual(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy), [])

    @desktop_playback
    def test_register_remove_undo_and_reopen(self):
        from peach.wants_magnets import MagnetSearch
        from tests.test_web_e2e import offline_attempts
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        with closing(sqlite3.connect(server.db)) as db, db:
            shell(db)
            db.execute("INSERT INTO feed_discovery(id,code,title,release_date,discovered_at,scraped_at) "
                       "VALUES(18,'PCHX-703','海边记录','2020-01-01','2026-01-01','2999-01-01')")
        cached = MagnetSearch(server.data / 'secrets', fetcher=lambda *_: {'complete': True})
        self.assertTrue(cached.query('PCHX-703')['complete'])
        before = cached.path.read_bytes()
        server.visit('want-list')
        self.assertEqual(cached.path.read_bytes(), before)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute('SELECT id,code,origin,state,title FROM want_item ORDER BY id').fetchall(),
                             [(1, 'PCHX-701', 'code', 'wanted', '远山记录'),
                              (2, 'PCHX-703', 'code', 'wanted', '海边记录')])
            self.assertIsNone(db.execute('SELECT last_search_at FROM want_item WHERE id=2').fetchone()[0])
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
        self.assertEqual(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy), [])
