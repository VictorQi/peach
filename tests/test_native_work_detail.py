"""库外详情与评论共享同一个经核实的站内作品编号。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, web_jav_detail as detail
from peach.javdb_identity import RULE
from peach.javdb_public import MAX_REVIEW_PAGES, PublicAPI, PublicSourceUnavailable, public_cache_scope
from peach.jav_discovery_metadata import discovery_metadata
from peach.user_messages import UserValueError
from peach.web_contract import WebContract
from peach.web_router import dispatch_api_get
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_detail
from support.native_stream import media_server, playback_module


def detail_pages():
    movie = dict(id='Sample1', number='LUXU-891', title='展示译名', origin_title='湖畔纪行', maker_name='午后',
                 release_date='2020-02-04', actors=[dict(name='示例演员')], score=4, comments_count=2,
                 duration=98, tags=[dict(name='示例标签')], summary='回环来源的合成资料')
    reviews = [dict(id=str(index), username='演示观众' if index else '', content=f'样本评论 {index}',
                    score=4, created_at='2026-12-10T00:00:00Z') for index in range(2)]
    return {'/v2/search?q=LUXU-891&type=movie&page=1': json.dumps({'movies':[movie]}).encode(),
            '/v4/movies/Sample1': json.dumps({'movie':movie}).encode(),
            '/v1/movies/Sample1/reviews?page=1': json.dumps({'reviews':reviews}).encode()}


class WorkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def replay(self, scenario):
        outcomes = []
        for impl in (None, self.spy):
            with tempfile.TemporaryDirectory() as folder, patch.object(native_stream, 'extension', return_value=impl):
                root = Path(folder).resolve()
                app = WebContract(fresh_ledger(root), cover_root=root / 'generated/covers', follow_secrets_root=root/'secrets')
                try:
                    app.followups.stop()
                    api = PublicAPI(sleeper=lambda _: None)
                    with patch.object(detail, 'PUBLIC_API', api), patch.object(api, '_get', side_effect=AssertionError('offline')):
                        outcomes.append(scenario(app, api))
                    with app.database.read_connection() as db:
                        self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*outcomes)

    def test_an_ambiguous_identity_never_uses_the_stale_preview_on_retry(self):
        def scenario(app, api):
            code = 'PCHX-701'
            discovery_metadata(app).remember(code, {'id': 'Old', 'number': code, 'javdb_rule': RULE})
            with public_cache_scope(app.cover_root.parent / 'jav-public'):
                api._remember('movie-id:' + code, ['Old', 'Rival'])
            with patch.object(detail, '_preview_fields', return_value={'preview_state':'wrong'}) as preview:
                answer = detail.q_jav_detail(app, dict(code=code, part='preview', refresh='1'))
                self.assertEqual(answer['preview_state'], 'unavailable')
                self.assertEqual(answer['preview_video_url'], '')
                preview.assert_not_called()
                return answer
        self.replay(scenario)

    def test_a_new_source_identity_cannot_inherit_the_old_movie_or_its_reviews(self):
        def scenario(app, api):
            code = 'PCHX-701'
            discovery_metadata(app).remember(code, {'id': 'Old', 'number': code, 'javdb_rule': RULE})
            with public_cache_scope(app.cover_root.parent / 'jav-public'):
                api._remember('movie-id:' + code, ['Current'])
            with patch.object(detail, '_preview_fields', return_value={'preview_state':'missing'}) as preview:
                detail.q_jav_detail(app, dict(code=code, part='preview'))
                self.assertNotEqual(preview.call_args.args[2].get('id'), 'Old')
            with patch.object(api, 'movie', return_value={'id': 'Current', 'number': code}), \
                    patch.object(api, 'reviews', return_value=[]) as reviews:
                answer = detail.q_jav_reviews(app, dict(code=code, page='2', source_id='Old'))
                self.assertFalse(answer['ok'])
                self.assertTrue(answer['identity_changed'])
                self.assertEqual(answer['items'], [])
                reviews.assert_not_called()
                return answer
        self.replay(scenario)

    def test_invalid_review_or_identity_is_rejected_before_refresh(self):
        def scenario(app, api):
            with patch.object(api, 'movie', return_value={'id':'A1', 'number':'PCHX-701'}) as fetch, \
                    patch.object(api, 'reviews', return_value=[]) as reviews:
                for args in [dict(page='0'), dict(page='-1'), dict(page=str(MAX_REVIEW_PAGES + 1)),
                             dict(page='invalid'), dict(source_id='abc/other'), dict(source_id='a' * 129)]:
                    with self.subTest(args=args), self.assertRaises(UserValueError):
                        detail.q_jav_reviews(app, dict(args, code='PCHX-701', refresh='1'))
                fetch.assert_not_called()
                reviews.assert_not_called()
        self.replay(scenario)

    def test_reviews_use_the_same_confirmed_movie_and_keep_anonymous_and_paging_contracts(self):
        def scenario(app, api):
            movie = {'id':'A1', 'number':'PCHX-701'}
            rows = [dict(id=i + 1, content=f'留言 {i}', username=None, score=3, created_at='2026-10-01')
                    for i in range(12)]
            with patch.object(api, 'movie', return_value=movie) as fetch, patch.object(api, 'reviews', return_value=rows) as load:
                first = dispatch_api_get(app, '/api/jav/reviews', dict(code='pchx701', page=1, source_id='A1', refresh='1'))
                self.assertTrue(first['more'])
                self.assertEqual(len(first['items']), 10)
                self.assertEqual(first['items'][0]['username_code'], 'labels.webJavDetail.anonymousUser')
                fetch.assert_called_once_with('PCHX-701', refresh=True)
                load.assert_called_once_with('PCHX-701', 1, refresh=True, movie=movie)
                last = detail.q_jav_reviews(app, dict(code='PCHX-701', page=str(MAX_REVIEW_PAGES), source_id='A1'))
                self.assertFalse(last['more'])
                return first, last
        self.replay(scenario)
        self.assertTrue(self.spy.work_review.called)

    def test_missing_review_ids_keep_distinct_comments_but_a_repeated_page_reuses_its_keys(self):
        def scenario(app, api):
            examples = [dict(content='正文甲'), dict(content='正文乙'), dict(content='正文甲')]
            with patch.object(api, 'reviews', return_value=examples):
                def read(page):
                    result = detail.q_jav_reviews(app, {'code': 'PCHX-701', 'page': page})
                    return [item['id'] for item in result['items']]
                initial = read(1)
                self.assertEqual(len(set(initial)), len(examples))
                self.assertTrue(all('正文' not in key for key in initial))
                self.assertEqual(read(2), initial)
                return initial
        self.replay(scenario)

    def test_stored_identity_and_product_number_must_both_match_before_reusing_a_movie(self):
        def scenario(app, api):
            code = 'PCHX-701'
            with public_cache_scope(app.cover_root.parent / 'jav-public'):
                for wrong in [{'id':'B2', 'number': code}, {'id':'A1','number':'PCHX-702'}]:
                    with self.subTest(wrong=wrong), patch.object(api, '_cached',return_value=wrong):
                        with self.assertRaises(PublicSourceUnavailable):
                            api.movie(code,source_id='A1')
            return None
        self.replay(scenario)

    def test_invalid_remembered_identities_never_construct_an_external_request(self):
        def scenario(app, api):
            code = 'PCHX-701'
            for broken in ('A', 8, {'id':'Old'}, [8], ['Old','not/an/id'], ['A' * 129]):
                with self.subTest(broken=broken), patch.object(api, '_cached', return_value=broken), \
                        patch.object(api, '_movie', side_effect=AssertionError('unexpected movie')) as movie, \
                        patch.object(api, 'search_movies', side_effect=AssertionError('unexpected search')) as search:
                    with self.assertRaises(PublicSourceUnavailable):
                        api.movie(code)
                    search.assert_not_called()
                    movie.assert_not_called()
            return None
        self.replay(scenario)

    def test_unusable_public_fields_never_replace_a_local_heading(self):
        def scenario(app, api):
            original = dict(title='本地标题',studio='原厂牌',release_date='2025-01-01')
            saved = dict(original)
            detail._header(saved, 'PCHX-701', dict(title=123,origin_title=['错误'],maker_name={},release_date=42))
            self.assertEqual(saved, original)
            return saved
        self.replay(scenario)

    def test_minimum_filtering_keeps_zeroes_date_separators_and_nonstandard_families(self):
        def scenario(app, api):
            codes = {'PCHX-701':'pchx00701','HEYZO-0707':'heyzo707','MCDV-024':'mcdv0024','T28-612':'t28612',
                     'FC2-PPV-1234567':'FC2-1234567','092415_001':'092415_001','DANDY-851C':'dandy00851c'}
            with app.database.write_transaction() as db:
                db.executemany("INSERT INTO feed_discovery(code,title,discovered_at) VALUES(?,?,'2025-01-02')",
                               [(raw,code) for code,raw in codes.items()])
                db.executemany("INSERT INTO feed_discovery(code,title,discovered_at) VALUES(?,'非目标','2026-01-01')",
                               [(code,) for code in ('PCHX-701C','MCDV-24','092415-001','DANDY-851')])
            with app.database.read_connection() as db:
                selected={code:detail._work_local(db,code)['title'] for code in codes}
                self.assertEqual(selected,{code:code for code in codes})
            return selected
        self.replay(scenario)

    def test_latest_catalog_title_and_want_state_survive_source_outage(self):
        def scenario(app, api):
            from peach import wants
            with app.database.write_transaction() as db:
                db.executemany("INSERT INTO feed_discovery(code,title,release_date,discovered_at,studio)"
                               " VALUES(?,?,?,'2025-01-01','样本厂牌')",
                               [('PCHX-701','旧标题','2025-01-01'),('pchx701','新标题','2026-02-01')])
                wants.add_code(db,'PCHX-701', now='2026-01-01')
            with patch.object(api, 'movie', side_effect=PublicSourceUnavailable('errors.javdbPublic.unavailable')), \
                    patch('peach.jav_discovery_metadata.official_movie', return_value=None):
                result = detail.q_jav_detail(app, dict(code='pchx701', part='metadata'))
                self.assertEqual((result['state'], result['title']), ('partial', '新标题'))
                self.assertEqual((result['wanted'], result['want_id']), (True, 1))
                self.assertEqual(result['code'], 'PCHX-701')
                return result
        self.replay(scenario)
        self.assertTrue(self.spy.work_header.called)
        self.assertTrue(self.spy.work_local.called)


class OriginalWork(unittest.TestCase):
    @desktop_playback
    def test_confirmed_work_and_reviews_reload_without_a_second_request(self):
        from tests.test_web_e2e import offline_attempts
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        pages = detail_pages()
        with catalog_server(pages, installer=install_detail) as paths:
            server.visit('jav-work')
        self.assertEqual(paths, list(pages))
        self.assertEqual(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy), [])
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM feed_discovery').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM want_item').fetchone()[0], 0)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
