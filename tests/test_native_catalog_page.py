"""在线目录的商品号、发行号、分页和回执。只使用合成的 DMM 应答。"""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, web_feeds
from peach.http import HttpResponse
from peach.sources.dmm import DmmSource
from peach.user_messages import UserValueError
from peach.web_contract import WebContract
from peach.web_router import dispatch_api_get
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_dmm
from support.native_stream import media_server, playback_module


def dmm_pages():
    def item(cid, name, pre=False):
        return dict(id=cid, title=name, deliveryStartAt='2026-12-01T00:00:00+09:00',
                    packageImage=dict(largeUrl=f'https://pics.dmm.co.jp/digital/video/{cid}/{cid}pl.jpg'),
                    maker={'id':'3152', 'name':'样本厂牌'}, releaseStatus='PRE_ORDER' if pre else None,
                    actresses=[{'id':'1099472','name':'样本艺人'}])
    listed = {'legacySearchPPV': {'result': {'pageInfo':{'totalCount':3, 'hasNext':False}, 'contents':[
        item('pchx00701','远山纪行'),item('h_068mxdlp00343','湖畔纪行',True),item('pchx00703','星空纪行')]}}}
    details = {
        'a0': dict(id='pchx00701', makerContentId='PCHX-701', duration=6100, genres=[]),
        'a1': dict(id='h_068mxdlp00343', makerContentId='MXDLP-0343', duration=4700, genres=[]),
        'a2': dict(id='pchx00799', makerContentId='PCHX-799', duration=8800, genres=[dict(id='5016', name='错位标签')]),
    }
    return {'/catalog/0': json.dumps({'data':listed}).encode(),
            '/details/pchx00701,h_068mxdlp00343,pchx00703': json.dumps({'data':details}).encode()}


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.native)

    def compare(self, scenario):
        outcomes = []
        for impl in (None, self.spy):
            with patch.object(native_stream, 'extension', return_value=impl):
                outcomes.append(scenario())
        self.assertEqual(*outcomes)

    def test_graphql_alias_is_not_a_product_identity_and_repeated_ids_only_cost_one_slot(self):
        def scenario():
            site = DmmSource()
            ask = ['pchx00701', 'pchx00701', 'pchx00702', 'pchx00703', 'pchx00704', 'pchx00705']
            rows = {
                'pchx00701': dict(id='pchx00799', makerContentId='PCHX-799', duration=997),
                'pchx00702': dict(id='pchx00702', makerContentId='PCHX-702', duration=702),
                'pchx00703': dict(id='pchx00703', makerContentId='PCHX-704', duration=998),
                'pchx00704': None,
                'pchx00705': dict(makerContentId='PCHX-705'),
            }
            calls = []
            def send(query, _variables, **_):
                keys = re.findall(r'ppvContent\(id: "([^"]+)"\)', query)
                calls.append(keys)
                return {f'a{i}': rows[key] for i, key in enumerate(keys)}
            with patch.object(site, 'graphql', side_effect=send):
                items = site.catalog_details(ask, session=None)
                self.assertEqual(items, {'pchx00702': rows['pchx00702']})
                self.assertEqual(site.maker_codes(ask, session=None), {'pchx00702': 'PCHX-702'})
            self.assertEqual(calls, [list(rows), list(rows)])
            return items, calls
        self.compare(scenario)
        self.assertTrue(self.spy.dmm_batch.called)

    def test_distinct_products_match_explicit_people_and_studios_before_detail_lookup(self):
        def scenario():
            site = DmmSource()
            def title(cid, actor='1099472', maker='3152'):
                return {'id': cid, 'title': '样本', 'actresses': [{'id': actor, 'name': '演员'}],
                        'maker': {'id': maker, 'name': '厂牌'}}
            data = {'legacySearchPPV': {'result': {'pageInfo': {'totalCount': 5}, 'contents': [
                title('pchx00701'), title('pchx00701'), title('pchx00702', actor='900'),
                title('pchx00703', maker='1'), title('bad/id')]}}}
            with patch.object(site, 'graphql', return_value=data):
                rows, total, more = site.catalog_page(session=None, limit=24, offset=0, actress_id='1099472',
                                                      maker_id='3152', delivery_date='')
            self.assertEqual([row['id'] for row in rows], ['pchx00701'])
            self.assertEqual((total, more), (5, False))
            return rows
        self.compare(scenario)
        self.assertTrue(self.spy.dmm_listed.called)

    def test_issuer_prefixes_zero_padding_short_serial_and_product_letter(self):
        pairs = [('h_068mxdlp00343', 'MXDLP-0343', True), ('1sdjs00304v', 'SDJS-304-V', True),
                 ('1dandy00851c', 'DANDY-851C', True), ('1dandy00851c', 'DANDY-851', False),
                 ('mcdv24', 'MCDV-24', True), ('mcdv00024', 'MCDV-24', False),
                 ('mcdv00024', 'MCDV-024', True), ('300mium01239', '300MIUM-1239', True),
                 ('300mium01239', '301MIUM-1239', False), ('ibw00483z', 'IBW-483Z', True)]
        def scenario():
            site = DmmSource()
            results = []
            for cid, code, ok in pairs:
                with patch.object(site, 'graphql', return_value={'a0': dict(id=cid, makerContentId=code)}):
                    value = site.maker_codes([cid], session=None)
                self.assertEqual(value, {cid: code} if ok else {}, (cid, code))
                results.append(value)
            return results
        self.compare(scenario)

    def test_overlapping_pages_reuse_the_first_authoritative_code_and_preserve_source_count(self):
        def scenario():
            from peach.sources.base import Session
            from tests.test_metadata_dmm import catalogue, listed
            pages = {0: ([listed('mide00010'), listed('mide00011')], True, 4),
                     2: ([listed('mide00011'), listed('mide00012')], False, 4)}
            source = catalogue(pages, {'mide00010': 'MIDE-010', 'mide00011': 'MIDE-011', 'mide00012': 'MIDE-012'})
            result = DmmSource().actress_works('1061586', session=Session(source))
            self.assertEqual([entry.maker_code for entry in result.works],
                             ['MIDE-010', 'MIDE-011', 'MIDE-011', 'MIDE-012'])
            self.assertEqual(result.total, 4)
            self.assertEqual([call[1] for call in source.calls if call[0] == 'codes'],
                             [['mide00010', 'mide00011'], ['mide00012']])
            return result
        self.compare(scenario)

    def test_request_count_is_bounded_and_malformed_ids_do_not_reach_the_site(self):
        def scenario():
            keys = [f'pchx{i:05}' for i in range(2048)]
            seen = []
            def send(query, _variables, **_):
                batch = re.findall(r'ppvContent\(id: "([^"]+)"\)', query)
                self.assertLessEqual(len(batch), 100)
                seen.extend(batch)
                return {f'a{i}': dict(id=key, makerContentId=f'PCHX-{int(key[4:]) + (int(key[4:]) % 2):03}')
                        for i, key in enumerate(batch)}
            with patch.object(DmmSource, 'graphql', side_effect=send):
                result = DmmSource().maker_codes([*keys, *keys, '12/34', 'abc#12', '', None, 'x' * 97], session=None)
            self.assertEqual(seen, keys)
            self.assertEqual(list(result), keys[::2])
            return result
        self.compare(scenario)

    def test_cast_lookup_keeps_unique_people_across_providers_with_a_small_sqlite_limit(self):
        from contextlib import nullcontext
        from peach import web_jav_catalog
        def scenario():
            with tempfile.TemporaryDirectory() as folder, closing(sqlite3.connect(fresh_ledger(folder))) as db:
                db.executemany("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at)"
                               " VALUES(?,'performer',?,?,'t','t')", [(1,'甲','甲'),(2,'乙','乙')])
                db.executemany("INSERT INTO entity_external_ref(entity_id,provider,external_kind,external_id)"
                               " VALUES(?,?,'performer',?)", [(1,'dmm','41'), (1,'r18dev','41'),
                                                             (2,'dmm','42'), (1,'r18dev','42')])
                db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 32)
                app = Mock()
                app.database.read_connection.return_value = nullcontext(db)
                with patch.object(web_jav_catalog.web_catalog, 'entity_ref', side_effect=lambda *_args: _args[-1]):
                    people = web_jav_catalog._portraits(app, {str(i) for i in range(1920)})
                self.assertEqual(people, {'41':'甲'})
                return people
        self.compare(scenario)
        self.assertTrue(self.spy.dmm_portraits.called)

    def test_failed_or_successful_queries_close_the_owned_transport_and_validate_before_io(self):
        def scenario():
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                app = WebContract(fresh_ledger(folder), cover_root=root/'covers', follow_secrets_root=root/'secrets',
                                  follow_state_root=root/'state')
                try:
                    app.followups.stop()
                    pages = dmm_pages()
                    calls = []
                    def serve(request, _timeout, _limit):
                        payload = json.loads(request.body)
                        calls.append(payload)
                        if 'PeachCatalogDetails' in payload['query']:
                            path = '/details/pchx00701,h_068mxdlp00343,pchx00703'
                        else:
                            path = '/catalog/0'
                        return HttpResponse(200, {}, pages[path], request.url)
                    transport = Mock(side_effect=serve)
                    with patch.object(web_feeds, '_transport', return_value=transport):
                        def read(**args):
                            return dispatch_api_get(app, '/api/jav/catalog', args)
                        for filters in ({'actress': '１２'}, {'maker': 'abc'}, {'date': '2026-02-29'},
                                        {'genre': '1,,2'}, {'genre': ','.join(map(str, range(25)))}):
                            with self.assertRaises(UserValueError):
                                read(**filters)
                        transport.assert_not_called()
                        args = dict(genre='5016,4106,5016', actress='1099472', maker='3152', date='2026-12-01')
                        result = read(**args)
                        self.assertEqual(read(**args), result)
                        self.assertEqual(transport.call_count, 2)
                        self.assertEqual(transport.close.call_count, 1)
                        self.assertEqual(calls[0]['variables']['filter'], {
                            'actressIds': {'ids': [{'id': '1099472'}]}, 'makerIds': {'ids': [{'id': '3152'}]},
                            'deliveryStartDate': '2026-12-01', 'genreIds': {'ids': [{'id': '5016'}, {'id': '4106'}]}})
                        transport.side_effect = OSError('fixture')
                        with self.assertRaises(UserValueError):
                            read(page='2')
                        self.assertEqual(transport.close.call_count, 2)
                    return [(row['id'], row['code'], row['duration']) for row in result['items']]
                finally:
                    app.stop_background_jobs()
        self.compare(scenario)
        self.assertTrue(self.spy.dmm_catalog_page.called)


class CatalogPage(unittest.TestCase):
    @desktop_playback
    def test_live_catalogue_filters_by_the_published_number_and_verifies_cover_ownership(self):
        from tests.test_web_e2e import offline_attempts
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        server = media_server(self, root)
        pages = dmm_pages()
        with catalog_server(pages, installer=install_dmm) as paths:
            server.visit('dmm-catalog')
        self.assertEqual(paths, list(pages))
        self.assertFalse(offline_attempts((root / 'serve.log').read_text('utf-8'), server.proxy))
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM feed_discovery').fetchone()[0], 0)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
