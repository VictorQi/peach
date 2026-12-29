"""新作页与共享的资料读取任务。来源仅用回环服务和内存替身。"""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from peach import feeds, jav_discovery_metadata as metadata, native_stream
from peach import web_jav_discovery as releases
from peach.javdb_identity import RULE
from peach.javdb_public import PublicAPI, PublicSourceUnavailable, PublicRequestBudget
from peach.web_contract import WebContract
from peach.web_router import dispatch_api_get, dispatch_api_post
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_discovery
from support.native_stream import media_server, playback_module


RELEASES = (
    ('PCHX-701', 'PCHX-701', 'PCHX-701', '远山纪行', '晨光', '2026-01-03'),
    ('259LUXU-891', 'LUXU-891', 'LUXU-891', '湖畔纪行', '午后', '2026-01-02'),
    ('FC2-PPV-3701252', '3701252', '3701252', '星空纪行', '晚风', '2026-01-01'),
)


def release_pages():
    data = {}
    for i, (_code, query, number, title, studio, day) in enumerate(RELEASES):
        item = dict(id=f'Sample{i}', number=number, title=title, maker_name=studio,
                    release_date=day, actors=[], score=3 + i, duration=98 + i, tags=[])
        search = '/v2/search?q=' + query + '&type=movie&page=1'
        data[search] = json.dumps({'movies': [dict(id='Other', number='PCHX-999'), item]}).encode()
        data['/v4/movies/' + item['id']] = json.dumps({'movie': item}).encode()
    return data


def seed_releases(db):
    db.executemany("INSERT INTO feed_discovery(code,title,studio,release_date,discovered_at,scraped_at,scrape_error)"
                   " VALUES(?,?,?,?,'2026-01-03','2026-01-03','fixture')",
                   [(code, title, studio, day) for code, _, _, title, studio, day in RELEASES])


class NativeReleases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def replay(self, scenario):
        outcomes = []
        for impl in (None, self.spy):
            with tempfile.TemporaryDirectory() as folder, patch.object(native_stream, "extension", return_value=impl):
                root = Path(folder).resolve()
                app = WebContract(fresh_ledger(root), cover_root=root / 'generated/covers',
                                  follow_secrets_root=root / 'secrets')
                try:
                    app.followups.stop()
                    app.jav_discovery_metadata = metadata.DiscoveryMetadata(
                        root / 'generated/releases.json', api=PublicAPI(sleeper=lambda _: None), clock=lambda: 1000)
                    outcomes.append(scenario(app, app.jav_discovery_metadata))
                    with app.database.read_connection() as db:
                        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                        self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*outcomes)

    def test_compilation_policy_matches_2048_duration_and_cast_boundaries(self):
        def scenario(_app, _meta):
            seed = 0x593bb713
            results = []
            for _ in range(2048):
                seed = (1664525 * seed + 1013904223) & 0xffffffff
                count, minutes = seed % 12, (seed >> 8) % 500
                cast = '、'.join(['演员'] * count)
                marked = minutes >= 240
                expected = 'solo' if count == 1 and marked else 'group' if count >= 8 or marked else None
                kind = feeds.compilation_kind(f'BESTIE {minutes} 分', cast)
                self.assertEqual(kind, expected)
                self.assertEqual(feeds.compilation_kind(f'作品 {minutes}時間', ''), 'group' if minutes >= 4 else None)
                self.assertEqual(feeds.compilation_kind(f'作品 {minutes} 連発', ''), 'group')
                results.append(kind)
            for title in ('２４０分', 'ＢＥＳＴ', 'ﾍﾞｽﾄ', '9' * 5000 + '分'):
                self.assertEqual(feeds.compilation_kind(title, '甲'), 'solo')
            for title in ('BESTIE', '３時間 / 239分', '0' * 5000 + '1時間'):
                self.assertIsNone(feeds.compilation_kind(title, '甲'))
            self.assertEqual(feeds.compilation_kind('BEST', '甲', ' ハイライト '), 'excerpt')
            return results
        self.replay(scenario)
        self.assertTrue(self.spy.release_compilation.called)

    def test_official_fallback_checks_the_actual_product_and_publisher(self):
        def scenario(_app, _meta):
            converted = []
            for source in ('dmm', 'r18dev'):
                for fields, match in [
                    ({'id': 'PCHX-701', 'content_id': 'h_118pchx00701'}, True),
                    ({'id': 'PCHX-702', 'content_id': 'pchx00701'}, False),
                    ({'id': 'PCHX-701', 'content_id': 'pchx00702'}, False),
                    ({'id': 'PCHX-701', 'content_id': 'pchx00701a'}, False),
                    ({'content_id': 'pchx00701', 'raw': {'dvd_id': 'PCHX-700'}}, False),
                    ({'content_id': 'pchx00701', 'raw': {'makerContentId': 'PCHX-702'}}, False),
                    ({'content_id': 'pchx00701', 'raw': {'content_id': 'pchx00702'}}, False),
                    ({'content_id': 'pchx00701', 'raw': {'makerContentId': 'PCHX-701'}}, True),
                    ({'content_id': []}, False),
                ]:
                    movie = metadata.movie_from_payload('PCHX-701', dict(title='样本', **fields), source)
                    self.assertEqual(bool(movie), match, fields)
                    converted.append(movie)
            return converted
        self.replay(scenario)
        self.assertTrue(self.spy.release_content.called)

    def test_invalid_or_conflicting_remote_identity_cannot_replace_cache_on_restart(self):
        def scenario(_app, meta):
            valid = dict(number='LUXU-891', title='matched', score=3, tags=[], duration=98)
            meta.remember('259LUXU-891', valid)
            saved = meta.path.read_bytes()
            with self.assertRaises(PublicSourceUnavailable):
                meta.remember('259LUXU-891', dict(number='LUXU-898', title='wrong'))
            self.assertEqual(meta.path.read_bytes(), saved)
            doc = json.loads(saved)
            doc['records']['PCHX-704'] = dict(movie={'number': 'PCHX-999', 'title': 'wrong'})
            meta.path.write_text(json.dumps(doc), 'utf8')
            check = metadata.DiscoveryMetadata(meta.path.parent / 'releases.json', api=meta.api, clock=lambda: 1000)
            try:
                self.assertEqual(check.peek('PCHX-704')[0], {})
                self.assertEqual(check.peek('259LUXU-891')[0], valid)
                return check.peek('259LUXU-891')
            finally:
                check.stop()
        self.replay(scenario)

    def test_conflicting_cached_number_is_ignored_and_invalid_retry_records_are_skipped(self):
        def scenario(app, meta):
            with patch('peach.javdb_public.PUBLIC_API.peek_movie', return_value={'number': 'PCHX-999', 'title': 'bad'}):
                self.assertEqual(releases._cached_movie('PCHX-701', app), {})
            self.assertFalse(meta.path.exists())
            meta.path.parent.mkdir(parents=True, exist_ok=True)
            meta.path.write_text(json.dumps({'version': RULE, 'records': {
                'PCHX-701': {'movie': {}, 'retry_after': 'yesterday'},
                'PCHX-702': {'movie': {'number': 'PCHX-702', 'title': 'saved'}, 'checked_at': 900},
            }}), 'utf8')
            meta.job_path.write_text('[]', 'utf8')
            restored = metadata.DiscoveryMetadata(meta.path.parent / 'releases.json', api=meta.api, clock=lambda: 1000)
            try:
                self.assertIsNone(restored.current())
                self.assertEqual(restored._pending_codes(['PCHX-701', 'PCHX-702'], set(), False), ['PCHX-701'])
                return restored.peek('PCHX-702')
            finally:
                restored.stop()
        self.replay(scenario)

    def test_newer_title_wins_and_a_late_stop_cannot_change_a_finished_job(self):
        def scenario(_app, meta):
            started, resume = threading.Event(), threading.Event()
            def fetch(code, **_):
                started.set()
                if not resume.wait(5):
                    raise TimeoutError
                return dict(number=code, title='late', score=4, duration=100, tags=[])
            with patch.object(meta.api, 'movie', side_effect=fetch) as source:
                job = meta.ensure(['PCHX-701'], refresh=True)
                try:
                    self.assertTrue(started.wait(5))
                    self.assertEqual(meta.ensure(['PCHX-702'], refresh=True)['job_id'], job['job_id'])
                    meta.remember('PCHX-701', dict(number='PCHX-701', title='new'), checked_at=900)
                finally:
                    resume.set()
                    meta.job.thread.join(6)
                self.assertFalse(meta.job.thread.is_alive())
                self.assertEqual(source.call_count, 1)
                self.assertEqual(meta.peek('PCHX-701')[0]['title'], 'new')
                self.assertEqual(meta.current()['status'], 'complete')
                saved = meta.job_path.read_bytes()
                self.assertEqual(meta.cancel(job['job_id'])['status'], 'complete')
                meta.ensure(['PCHX-702'], refresh=True, job_id='outdated')
                self.assertEqual(meta.job_path.read_bytes(), saved)
                self.assertEqual(source.call_count, 1)
                return meta.peek('PCHX-701')
        self.replay(scenario)

    def test_failed_refresh_keeps_verified_title_and_respects_cooldown(self):
        def scenario(app, meta):
            meta.remember('PCHX-701', dict(number='PCHX-701', title='ok'), checked_at=800)
            with patch.object(meta.api, 'movie', side_effect=PublicSourceUnavailable('errors.javdbPublic.unavailable')) as source:
                meta.ensure(['PCHX-701', 'pchx701'], refresh=True)
                meta.job.thread.join(5)
                status = dispatch_api_get(app, '/api/jav/discoveries/metadata', {})
                self.assertEqual(status['metadata_job']['failed'], 1)
                self.assertEqual(status['metadata_job']['total'], 1)
                self.assertNotIn('codes', status['metadata_job'])
                meta.ensure(['PCHX-701'], refresh=True)
                self.assertEqual(source.call_count, 1)
            movie, fields = meta.peek('PCHX-701')
            self.assertEqual((movie['title'], fields['metadata_checked_at'], fields['metadata_state']), ('ok', 800, 'stale'))
            return movie, fields
        self.replay(scenario)
        self.assertTrue(self.spy.discovery_pending.called)
        self.assertTrue(self.spy.discovery_state.called)

    def test_fallback_uses_only_the_batch_remainder_and_accounts_for_attempts_even_on_failure(self):
        from peach.library_processing import LibraryMetadataProvider
        def scenario(app, _meta):
            asked = []
            def query(provider, code, source, **_kwargs):
                meter = provider.transport.inner
                asked.append((code, source, meter.max_requests, meter.max_bytes))
                meter.requests += 1
                meter.bytes += 20
                raise ValueError("fixture")
            budget = PublicRequestBudget(max_requests=8, requests=7, max_bytes=120, bytes=70)
            with metadata.PUBLIC_API.request_budget(budget), \
                    patch.object(LibraryMetadataProvider, 'query', autospec=True, side_effect=query):
                self.assertIsNone(metadata.official_movie(app.follow_secrets_root, 'SSIS-001'))
                self.assertEqual(asked, [('SSIS-001', 'dmm', 1, 50)])
                self.assertEqual((budget.requests, budget.bytes), (8, 90))
            return asked
        self.replay(scenario)

    def test_fallback_does_not_start_when_the_first_source_exhausts_the_batch(self):
        def scenario(_app, meta):
            def unavailable(*_args, **_kwargs):
                meta.api.request_context.get().requests += 1
                raise PublicSourceUnavailable('errors.javdbPublic.unavailable')
            meta.fallback = Mock(return_value={'number': 'PCHX-701', 'title': 'unrequested'})
            with patch.object(metadata, 'PublicRequestBudget', return_value=PublicRequestBudget(max_requests=1)), \
                    patch.object(meta.api, 'movie', side_effect=unavailable):
                meta.ensure(['PCHX-701'], refresh=True)
                meta.job.thread.join(6)
            meta.fallback.assert_not_called()
            job = meta.current()
            self.assertEqual((job['completed'], job['status'], job['stop_reason']), (0, 'stopped', 'request_budget'))
            self.assertFalse(meta.path.exists())
            return job['requests']
        self.replay(scenario)

    def test_cache_size_and_failed_publication_preserve_the_previous_snapshot(self):
        def scenario(_app, meta):
            with patch.object(metadata, 'MAX_FILE_BYTES', 470):
                meta.remember('PCHX-701', {'title': '甲' * 80})
                meta.remember('PCHX-702', {'title': '乙' * 80})
                self.assertEqual(list(meta.records), ['PCHX-702'])
                saved, version = meta.path.read_bytes(), meta.revision
                with patch.object(metadata, 'atomic_write_text', side_effect=OSError('fixture')):
                    with self.assertRaises(OSError):
                        meta.remember('PCHX-703', {'title': '丙' * 80})
                self.assertEqual((list(meta.records), meta.revision), (['PCHX-702'], version))
                with self.assertRaises(PublicSourceUnavailable):
                    meta.remember('PCHX-704', {'title': '丁' * 500})
                self.assertEqual((list(meta.records), meta.revision), (['PCHX-702'], version))
                self.assertEqual(meta.path.read_bytes(), saved)
                return saved
        self.replay(scenario)

    def test_batch_deduplicates_before_bound_and_stops_at_request_budget(self):
        def scenario(_app, meta):
            codes = ['PCHX-701', 'pchx701', 'FC2-PPV-3701252', *[f'EXM-{n}' for n in range(200, 400)]]
            def fetch(code, **_):
                budget = meta.api.request_context.get()
                budget.check()
                budget.requests += 1
                return dict(number=code, title='ok')
            with patch.object(metadata, 'PublicRequestBudget', return_value=PublicRequestBudget(max_requests=1)), \
                    patch.object(meta.api, 'movie', side_effect=fetch):
                meta.ensure(codes, refresh=True)
                meta.job.thread.join(6)
            state = meta.current()
            self.assertEqual((state['total'], state['completed'], state['requests']), (100, 1, 1))
            self.assertEqual((state['status'], state['stop_reason']), ('stopped', 'request_budget'))
            self.assertEqual(state['codes'][:3], ['PCHX-701', 'FC2-PPV-3701252', 'EXM-200'])
            meta.cancel(state['job_id'])
            self.assertEqual(json.loads(meta.job_path.read_text())['javdb_rule'], RULE)
            return state['codes'], meta.peek('PCHX-701')
        self.replay(scenario)
        self.assertTrue(self.spy.discovery_codes.called)

    def test_freshest_record_wins_before_metadata_projection_and_actor_resolution(self):
        def scenario(app, meta):
            with app.database.write_transaction() as db:
                seed_releases(db)
                db.executemany("INSERT INTO feed_discovery(code,title,release_date,discovered_at,studio)"
                               " VALUES(?,?,?,'2026-01-09','晨光')", [
                                   ('pchx701', '远山新版', '2026-01-05'),
                                   ('PCHX-702', 'ＢＥＳＴ', '2026-01-09'),
                                   ('PCHX-704', 'BESTIE 239分', '2026-01-04'),
                                   ('PCHX-705', '２４０分', '2026-01-04')])
            with patch.object(releases, '_cached_movie', wraps=releases._cached_movie) as read, \
                    patch.object(releases, '_identity', side_effect=AssertionError('no taste requested')), \
                    patch.object(meta.api, 'movie', side_effect=AssertionError('read must stay local')):
                result = dispatch_api_get(app, '/api/jav/releases', {'size': '1'})
            self.assertEqual(result['candidate_total'], 4)
            self.assertEqual(result['items'][0]['title'], '远山新版')
            self.assertEqual(result['total'], 4)
            self.assertEqual(read.call_count, 4)
            self.assertFalse(meta.path.exists())
            return result
        self.replay(scenario)
        self.assertTrue(self.spy.release_unique.called)

    def test_scoped_choices_sorting_search_ranges_and_unread_cohort(self):
        def scenario(app, meta):
            with app.database.write_transaction() as db:
                seed_releases(db)
            meta.remember('259LUXU-891', dict(number='LUXU-891', score=4, duration=108, tags=['样本']))
            meta.remember('PCHX-701', dict(number='PCHX-701', score=4, duration=104, tags=['样本']))
            def query(**args):
                return dispatch_api_get(app, '/api/jav/releases', args)
            responses = []
            for field in ('release_date', 'source_score', 'code', 'duration', 'random'):
                for direction in ('asc', 'desc'):
                    listing = query(sort=field, direction=direction, seed='a')
                    self.assertEqual((listing['total'], listing['metadata_unread']), (3, 1))
                    if field in ('source_score', 'duration'):
                        self.assertEqual(listing['items'][-1]['code'], 'FC2-PPV-3701252')
                    responses.append(listing)
            by_code = query(code='ｌｕｘｕ＿８９１')
            self.assertEqual([r['code'] for r in by_code['items']], ['259LUXU-891'])
            restricted = query(q='纪行', column_filters=json.dumps({
                'studio': {'exclude': ['午后']}, 'dur': {'range': {'min': 6100}}}))
            self.assertEqual([r['code'] for r in restricted['items']], ['PCHX-701'])
            self.assertEqual(len(restricted['facets']['studios']), 2)
            self.assertEqual(query(column_filters='{"people":[]}')['total'], 0)
            self.assertEqual(query(column='release')['date_values'], ['2026-01-01', '2026-01-02', '2026-01-03'])
            with patch.object(meta, 'ensure', return_value=None) as start:
                dispatch_api_post(app, '/api/jav/releases/metadata', {'action': 'start', 'q': '星空'})
                start.assert_called_once_with(['FC2-PPV-3701252'], refresh=True)
            return responses, by_code, restricted
        self.replay(scenario)
        for name in ('release_order', 'release_matches', 'release_unread'):
            self.assertTrue(getattr(self.spy, name).called, name)


class NewReleasesPage(unittest.TestCase):
    @desktop_playback
    def test_three_query_spellings_load_one_snapshot_each_and_keep_facet_identity(self):
        from tests.test_web_e2e import offline_attempts
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        with closing(sqlite3.connect(server.db)) as db, db:
            seed_releases(db)
        pages = release_pages()
        with catalog_server(pages, installer=install_discovery) as paths:
            server.visit('new-releases')
        self.assertEqual(paths, list(pages))
        self.assertEqual(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy), [])
        stored = json.loads((server.data / f'generated/jav-discovery-metadata.javdb-{RULE}.json').read_text('utf-8'))
        self.assertEqual({code: item['movie']['number'] for code, item in stored['records'].items()},
                         {code: number for code, _, number, *_ in RELEASES})
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM feed_discovery').fetchone()[0], 3)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
