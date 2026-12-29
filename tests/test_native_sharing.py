"""本机候选和分享许可的双账本回放，外发始终关闭。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from peach import community_sharing as community, library_sharing as library, native_stream
from peach import posthog_reporting, seed_name_proposals as proposals, seed_sharing as seed, settings_file
from peach.repository import LedgerDatabase
from peach.seed_contributions import Snapshot
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_module, playback_sample

STAMP = '2026-01-01T00:00:00Z'


def link_performer(db):
    from peach.performer_profiles import write_profile
    db.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
               "VALUES(73,'performer','Sample Performer','sample performer',?,?)", (STAMP, STAMP))
    db.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(1,73,'performer','fixture',1)")
    db.executemany("INSERT INTO entity_external_ref(entity_id,provider,external_kind,external_id) VALUES(73,?,?,?)",
                   [('example', 'actress', 'sample73'), ('stash', 'actress', 'local73')])
    write_profile(db, 73, {'raw': {'名前': 'テスト'}}, source='auto:fixture',
                  source_url='https://example.com/profile/sample73', fetched_at=STAMP)


def draft(library_service, metadata_service):
    return {'enabled': True, 'consent': True, 'library': library_service.preview(), 'metadata': metadata_service.preview()}


class Sharing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spy = Mock(wraps=self.native)
        self.enterContext(patch.object(library, 'target', return_value='http://127.0.0.1'))
        self.enterContext(patch.object(posthog_reporting, 'target', return_value=('test', 'http://127.0.0.1')))
        self.enterContext(patch.object(seed.remote_reporting, '_new_client', side_effect=AssertionError('offline')))

    def replay(self, steps):
        results = []
        for name, impl in (('reference', None), ('native', self.spy)):
            root = self.root / name
            root.mkdir()
            config = settings_file.PeachConfig(root, root / 'config.toml')
            with patch.object(native_stream, 'extension', return_value=impl):
                results.append(steps(config))
        self.assertEqual(*results)

    def test_disabling_an_already_inactive_scope_invalidates_both_outstanding_previews(self):
        def steps(config):
            lib, meta = library.Service(config, None), seed.Service(config, None)
            with (patch.object(library, 'collect', return_value=({}, b'{}')),
                  patch.object(seed, 'collect', return_value=Snapshot(period='2026-W46', claims=[]))):
                old = draft(lib, meta)
            community.save(lib, meta, {'enabled': False})
            with self.assertRaises(ValueError):
                community.save(lib, meta, old)
            for scope, service in (('library', lib), ('metadata', meta)):
                with self.assertRaises(ValueError):
                    service.validate_choice(dict(enabled=True, consent=True, schema=old[scope]['schema'],
                                                 preview_token=old[scope]['token']))
            self.assertFalse(meta.choice_path.exists())
        self.replay(steps)

    def test_both_previews_require_the_exact_consent_scope_and_schema_type(self):
        def steps(config):
            lib, meta = library.Service(config, None), seed.Service(config, None)
            with (patch.object(library, 'collect', return_value=({}, b'{}')),
                  patch.object(seed, 'collect', return_value=Snapshot(period='2026-W46', claims=[]))):
                earlier = draft(lib, meta)
                new = draft(lib, meta)
                for invalid in [earlier, dict(new, enabled=1), dict(new, consent=1),
                                dict(new, metadata=dict(new['metadata'], schema=True)),
                                dict(new, library=dict(new['library'], schema=float(library.SCHEMA))),
                                dict(new, metadata=dict(new['metadata'], token='expired'))]:
                    with self.assertRaises(ValueError):
                        community.save(lib, meta, invalid)
                    self.assertFalse(any(section['enabled'] for section in community.snapshot(lib, meta).values()))
                fresh = draft(lib, meta)
                meta._preview = meta._preview[0], time.monotonic() - 1
                with self.assertRaises(ValueError):
                    community.save(lib, meta, fresh)
                with patch.object(posthog_reporting, 'target', return_value=None):
                    unavailable = community.save(lib, meta, draft(lib, meta))
                    self.assertEqual(unavailable['failed'], ['product_usage'])
                self.assertFalse(meta.choice())
                self.assertFalse(library.consent(config))
                self.assertFalse(meta.choice_path.exists())
                return meta.snapshot()
        self.replay(steps)
        self.assertTrue(self.spy.sharing_validate.called)
        self.assertTrue(self.spy.sharing_changes.called)

    def test_invalid_persisted_schema_and_oversized_previews_cannot_start_work(self):
        def steps(config):
            meta = seed.Service(config, None)
            meta.root.mkdir(parents=True, exist_ok=True)
            meta.choice_path.write_text(json.dumps(dict(enabled=True, consent_schema=True, revision='a' * 32,
                                                         instance='b' * 32)), encoding='utf-8')
            self.assertFalse(meta.choice())
            with (patch.object(seed, 'collect', return_value=Snapshot(period='2026-W46', claims=[])),
                  patch.object(seed, 'MAX_RAW_BYTES', 1), patch.object(seed.gzip, 'compress') as compress):
                with self.assertRaises(ValueError):
                    meta.preview()
                compress.assert_not_called()
            self.assertIsNone(meta._preview)
        self.replay(steps)

    def test_two_simultaneous_saves_consume_one_confirmation_and_revocation_invalidates_queued_work(self):
        def steps(config):
            lib, meta = library.Service(config, None), seed.Service(config, None)
            with (patch.object(library, 'collect', return_value=({}, b'{}')),
                  patch.object(seed, 'collect', return_value=Snapshot(period='2026-W46', claims=[]))):
                request = draft(lib, meta)

            def save(_):
                try:
                    return community.save(lib, meta, request)['metadata']['enabled']
                except ValueError:
                    return False

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(pool.map(save, range(2)), [False, True])
            choice = meta.choice()
            old = {'revision': choice['revision'], 'snapshot_id': 'a' * 32}
            meta.receipt_path.write_text(json.dumps({**old, 'status': 'queued', 'attempted': False,
                                                    'local_only': 'private'}), encoding='utf-8')
            self.assertNotIn('local_only', meta.snapshot()['last_attempt'])
            disabled = community.save(lib, meta, {'enabled': False})
            self.assertEqual(disabled['failed'], [])
            meta._delivery(old, {'status': 'accepted'})
            restored = seed.Service(config, None)
            self.assertEqual(restored.snapshot()['last_attempt']['status'], 'blocked')
            self.assertFalse(restored.choice())
            return restored.snapshot()
        self.replay(steps)
        self.assertTrue(self.spy.sharing_delivery.called)

    def test_stopped_collection_and_a_replaced_receipt_cannot_be_reserved_or_completed(self):
        def steps(config):
            meta = seed.Service(config, None)
            with patch.object(seed, 'collect', return_value=Snapshot(period='2026-W46', claims=[])):
                preview = meta.preview()
                meta.save(dict(enabled=True, consent=True, schema=preview['schema'], preview_token=preview['token']))
            current = meta.choice()
            identity = dict(revision=current['revision'], snapshot_id='c' * 32)
            old = {**identity, 'period': '2026-W46', 'status': 'queued', 'attempted': False, 'revision': 'd' * 32}
            meta.receipt_path.write_text(json.dumps(old), encoding='utf-8')
            state = seed._attempt_state(old, '2026-W46')
            self.assertFalse(seed._can_send(seed._same_attempt(current, old, identity), False, state))
            active = {**old, **identity}
            self.assertTrue(seed._can_send(seed._same_attempt(current, active, identity), False, state))
            self.assertFalse(seed._can_send(seed._same_attempt(current, active, identity), True, state))
            meta._delivery(identity, dict(status='accepted'))
            self.assertEqual(json.loads(meta.receipt_path.read_text('utf-8')), old)
            with meta.lock():
                self.assertFalse(meta._can_reserve(current, '2026-W46'))
                self.assertTrue(meta._can_reserve(current, '2026-W47'))
                meta._stop.set()
                self.assertFalse(meta._can_reserve(current, '2026-W47'))
            return meta.snapshot()
        self.replay(steps)
        self.assertTrue(self.spy.sharing_reserve.called)
        self.assertTrue(self.spy.sharing_send.called)

    def test_preview_omits_cast_when_a_performer_has_a_private_display_name(self):
        from peach import seed_contributions
        def steps(config):
            db = LedgerDatabase(fresh_ledger(config.data_root))
            with db.write_transaction() as conn:
                fixture = Path(__file__).resolve().parent / 'fixtures/native-playback.sql'
                conn.execute(fixture.read_text('utf-8'), dict(name='fourthmovie.mp4', size=1024))
                link_performer(conn)
                conn.execute("UPDATE asset SET code='TEST-073' WHERE id=1")
                conn.execute("UPDATE entity SET metadata_json=? WHERE id=73",
                             (json.dumps({'name_preference': {'source': 'user:preferred-name'}}),))
            from types import SimpleNamespace
            contract = SimpleNamespace(read_connection=db.read_connection, cover_root=config.data_root)
            result = seed_contributions.collect(contract, config)
            self.assertNotIn('Sample Performer', result.model_dump_json())
            self.assertEqual(result.omitted, 1)
            return result.model_dump()
        self.replay(steps)
        self.assertTrue(self.spy.sharing_cast.called)

    def test_routes_keep_previews_local_and_require_auth_and_same_origin(self):
        import httpx
        from peach.api import create_app
        from peach.config import PeachSettings

        async def query(app, peer):
            transport = httpx.ASGITransport(app=app, client=(peer, 3999))
            async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
                prefix = '/api/configuration/'
                results = []
                for endpoint in ('community-sharing', 'seed-sharing', 'seed-sharing/preview',
                                 'seed-sharing/name?entity_id=73'):
                    denied = await client.get(prefix + endpoint)
                    self.assertEqual(denied.status_code, 401)
                    resp = await client.get(prefix + endpoint, params={**({'entity_id': 73} if 'name?' in endpoint else {}),
                                                                       't': 'fixture'}, headers={'Origin': 'http://test'})
                    self.assertEqual(resp.status_code, 200 if peer == '127.0.0.1' else 403, resp.text)
                    if resp.status_code == 200:
                        if endpoint != 'seed-sharing':
                            self.assertEqual(resp.headers['cache-control'], 'no-store')
                        payload = resp.json()
                        if endpoint.endswith('/preview'):
                            self.assertTrue(payload.pop('token'))
                        results.append(payload)
                for endpoint in ('community-sharing', 'seed-sharing', 'seed-sharing/name'):
                    url = prefix + endpoint
                    self.assertEqual((await client.post(url, json={})).status_code, 401)
                    foreign = await client.post(url, params={'t': 'fixture'}, headers={'Origin': 'https://example.invalid'},
                                                json={'enabled': False})
                    self.assertEqual(foreign.status_code, 403)
                    if peer == '127.0.0.1':
                        body = (dict(entity_id=73, original='テスト', name='测试译名', language='zh-CN')
                                if endpoint.endswith('name') else {'enabled': False})
                        result = await client.post(url, params={'t': 'fixture'}, headers={'Origin': 'http://test'}, json=body)
                        self.assertEqual(result.status_code, 200, result.text)
                        results.append(result.json())
                return results

        def steps(config):
            root = config.data_root
            path = fresh_ledger(root)
            with closing(sqlite3.connect(path)) as db, db:
                fixture = Path(__file__).resolve().parent / 'fixtures/native-playback.sql'
                db.execute(fixture.read_text('utf-8'), dict(name='fourthmovie.mp4', size=1024))
                link_performer(db)
            with patch.object(settings_file, 'active', return_value=config):
                app = create_app(PeachSettings(db_path=path, token='fixture', configured=True,
                    cover_root=root / 'covers', follow_state_root=root / 'state', entry_links_root=root / 'state'))
                with closing(app.state.http_transport):
                    self.assertEqual(asyncio.run(query(app, '198.51.100.7')), [])
                    return asyncio.run(query(app, '127.0.0.1'))
        self.replay(steps)
        self.assertTrue(self.spy.sharing_snapshot.called)
        self.assertTrue(self.spy.sharing_budget.called)

    def test_name_proposals_are_local_idempotent_and_recheck_the_public_identity(self):
        def steps(config):
            contract = LedgerDatabase(fresh_ledger(config.data_root))
            with contract.write_transaction() as db:
                fixture = Path(__file__).resolve().parent / 'fixtures/native-playback.sql'
                db.execute(fixture.read_text('utf-8'), dict(name='fourthmovie.mp4', size=1024))
                link_performer(db)
            plan = proposals.plan(contract, 73)
            self.assertEqual(plan['original_names'], ['テスト'])
            self.assertEqual(plan['refs'], [{'provider': 'example', 'kind': 'actress', 'id': 'sample73'}])
            name = dict(entity_id=73, original='テスト', name='测试译名', language='zh-CN')
            for invalid in [dict(name, original='Sample Performer'), dict(name, entity_id=True),
                            dict(name, evidence_url='https://localhost/id'), dict(name, name='text only')]:
                with self.assertRaises(ValueError):
                    proposals.save(contract, config, invalid)
            receipt = proposals.save(contract, config, name)
            self.assertEqual(receipt['status'], 'candidate')
            self.assertEqual(receipt, proposals.save(contract, config, name))
            files = list((config.directory('state') / 'seed-name-proposals').glob('*.json'))
            self.assertEqual(len(files), 1)
            saved = files[0].read_text('utf-8')
            self.assertNotIn('local73', saved)
            with contract.write_transaction() as db:
                db.execute("DELETE FROM entity_external_ref WHERE provider='example'")
            with self.assertRaises(ValueError):
                proposals.save(contract, config, name)
            with contract.read_connection() as db:
                self.assertEqual(db.execute('SELECT canonical_name FROM entity WHERE id=73').fetchone()[0],
                                 'Sample Performer')
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            return receipt, saved, proposals.plan(contract, 73)
        self.replay(steps)
        self.assertTrue(self.spy.sharing_identity.called)


class OriginalSharing(unittest.TestCase):
    @desktop_playback
    def test_preview_a_public_name_then_cancel_without_granting_consent(self):
        server, movie = playback_sample(self)
        with closing(sqlite3.connect(server.db)) as db, db:
            link_performer(db)
        server.visit('share-preview', released=movie)
        state = server.data / 'state'
        self.assertEqual(len(list((state / 'seed-name-proposals').glob('*.json'))), 1)
        for name in ('seed-sharing.json', 'library-sharing.json', 'product-usage.json', 'seed-sharing-attempt.json'):
            self.assertFalse((state / name).exists(), name)
