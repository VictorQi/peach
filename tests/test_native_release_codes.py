"""同一文件在账本、站点查询与商品回执中的编号可以有不同写法。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from peach import catalog_rules as rules, library_processing as library, native_stream
from peach.http import HttpResponse
from peach.sources import AVBaseSource, FailureReason, Session, SourceFailure, dmm, fc2, r18dev
from support.conditions import desktop_playback
from support.native_stream import playback_module, playback_sample


def work(key, product, title='Harbour'):
    return dict(work_id=key, title=title, products=[
        dict(product_id=product, title=title, source='mgstage', maker=dict(name='Fixture Studio'))])


def document(*works):
    data = json.dumps({'props': {'pageProps': {'works': works}}})
    return ('<script id="__NEXT_DATA__" type="application/json">' + data + '</script>').encode()


class Catalog:
    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def __call__(self, request, timeout, limit):
        parsed = urlsplit(request.url)
        assert parsed.path == '/works'
        query = parse_qs(parsed.query)['q'][0]
        self.asked.append(query)
        result = self.pages[query]
        status, data = (result, b'') if isinstance(result, int) else (200, result)
        return HttpResponse(status, {}, data, request.url)


class ReleaseCodes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spy = Mock(wraps=self.native)

    def replay(self, steps):
        outcomes = []
        for name, impl in [('reference', None), ('native', self.spy)]:
            root = self.root / name
            root.mkdir()
            with patch.object(native_stream, 'extension', return_value=impl):
                outcomes.append(steps(root))
        self.assertEqual(*outcomes)

    def test_filename_identity_retains_the_original_label_and_rejects_ambiguous_titles(self):
        def steps(_root):
            checked = {}
            for name, expected in [
                ('200GANA-98761-javgg.net.mp4', '200GANA-98761'),
                ('300MIUM-98763.mp4', '300MIUM-98763'),
                ('865TEST-03201-javgg.net.mp4', '865TEST-3201'),
                ('PCHX-702-CD1.mp4', 'PCHX-702'), ('PCHX-702 CD-01.mp4', 'PCHX-702'),
                ('PCHX-702 PCHX-702.mp4', 'PCHX-702'),
                ('BAD-001 ABC-004.mp4', None), ('PCHX-702 另一部 PCHX-703.mp4', None),
                ('200GANA-99901 201GANA-99901.mkv', None), ('part-01.mp4', None),
                ('092415_001.mp4', '092415_001'), ('092415-001.mp4', '092415-001'),
                ('FC2-PPV-1234567.mp4', 'FC2-PPV-1234567'), ('IBW-483z.mp4', 'IBW-483Z'),
                ('MCDV-24.mp4', 'MCDV-24'), ('MCDV-024.mp4', 'MCDV-024'),
                ('tokyo-hot-n0762.mp4', 'n0762'), ('T28-612.mp4', 'T28-612'),
            ]:
                with self.subTest(name=name):
                    checked[name] = library.release_code_from_filename(name)
                    self.assertEqual(checked[name], expected)
                    self.assertEqual(rules.release_code_from_filename(name), expected)
            custom = rules.compile_code_patterns([r'(?<code>ABC-\d+)'])
            self.assertEqual(library.release_code_from_filename('BAD-001 ABC-004.mp4', patterns=custom), 'ABC-004')
            return checked
        self.replay(steps)
        self.assertTrue(self.spy.release_filename.called)

    def test_generated_filename_noise_agrees_with_the_catalogue_across_quality_and_release_markers(self):
        import random
        rng = random.Random(0xDEC2901)
        labels = ['PCHX', 'AB', 'S2M', 'T28', 'MCDV', 'HEYZO', 'RED', 'IBW', 'IMG', 'NO',
                  '300MIUM', '865TEST', '259LUXU', '200GANA', 'CDRP', 'X264', 'PART', 'VIDEO',
                  'FC', 'FHD', 'HD', 'SD', 'UHD', 'ABP']
        names = ['FHD-03043.mp4', '[98t.tv]FHD-09017.mp4', 'UHD-2160.mp4']
        for _ in range(2048):
            head = rng.choice(['', '[98t.tv]', '[tag]', 'X-Y-', 'Mosaic_reduce_'])
            serial = str(rng.randrange(10000)).zfill(rng.randrange(2, 7))
            tail = rng.choice(['', '-javgg.net', '-CD1', 'U', '-C', '_4K', '[Title]', '-1', ' title'])
            names.append(head + rng.choice(labels) + rng.choice(['-', '_', '.', ' ']) + serial + tail + '.mp4')
        with patch.object(native_stream, 'extension', return_value=self.native):
            for name in names:
                self.assertEqual(library.release_code_from_filename(name), rules.release_code_from_filename(name), name)

    def test_typed_site_codes_match_when_the_source_returns_extra_zeroes_or_ambiguous_prefixes(self):
        from peach.release_codes import content_matches
        def steps(_root):
            results = []
            for code in ['MCDV-24', 'MCDV-024', 'PCHX-702', 'DANDY-851C', '300MIUM-1239']:
                for values in [
                    ['mcdv24', 'mcdv024', 'mcdv00024'],
                    ['h_011pchx00702', '112pchx702', '112pchx00702ai', '112pchx00702v'],
                    ['1dandy00851c', '1dandy00851', '1dandy00851c'],
                    ['3001mium01239', '300mium01239', '300MIUM01239', 'h_300mium01239']]:
                    results.append(dmm.matching_cids(code, values))
                    results.extend(content_matches(code, value, None) for value in values)
            return results
        self.replay(steps)

    def test_search_forms_do_not_change_the_ledger_or_override_a_manual_number(self):
        def steps(_root):
            product = library.avbase_product_code
            name = '865TEST-03201-javgg.net.mp4'
            self.assertEqual(product('865TEST-3201', name), '865TEST-03201')
            for manual in ('865TEST-3202', '866TEST-3201', 'TEST-3201', '300MIUM-03201', '092415_001'):
                self.assertEqual(product(manual, name), manual)
            for wrong in ('865TEST-03201A.mp4', '865TEST-03201 ABC-123.mp4', 'prefix/865TEST-03201.mp4'):
                self.assertEqual(product('865TEST-3201', wrong), '865TEST-3201')
            self.assertEqual(rules.code_query_variants('348NTR-123'), ('348NTR-123', 'NTR-123'))
            self.assertFalse(rules.same_release_code('348NTR-123', 'NTR-123'))
            self.assertFalse(rules.same_release_code('390JAC-040', 'JAC-040'))
            self.assertFalse(rules.same_release_code('092415-001', '092415_001'))
            self.assertEqual(fc2.video_id('FC2-PPV-1234567'), '1234567')
            self.assertEqual(fc2.video_id('FC2-PPV-1234567/other'), '')
            self.assertTrue(r18dev.R18DevSource().detail_url('PCHX-702').endswith('/dvd_id=PCHX-702/json'))
            self.assertEqual(dmm.guessed_cid('DANDY-851C'), 'dandy00851c')
            self.assertEqual(dmm.guessed_cid('300MIUM-1239'), '300mium01239')
            self.assertEqual(dmm.guessed_cid('MCDV-24'), 'mcdv24')
            self.assertEqual(dmm.guessed_cid('MCDV-024'), 'mcdv00024')
            self.assertEqual(dmm.guessed_cid('092415-001'), '')
            return rules.code_query_variants('200GANA-98761')
        self.replay(steps)
        self.assertTrue(self.spy.release_product.called)
        self.assertTrue(self.spy.release_dmm.called)
        self.assertTrue(self.spy.release_fc2.called)

    def test_only_one_edition_and_matching_product_can_supply_fields(self):
        def steps(_root):
            results = []
            for full, short, title, pid in [
                ('200GANA-98761', 'GANA-98761', 'GANA-98761', 'GANA-98761'),
                ('300MIUM-98763', 'MIUM-98763', 'MIUM-98763', '300MIUM-98763'),
                ('865TEST-03201', 'TEST-03201', 'TEST-032-01', '865TEST-03201'),
                ('348NTR-123', 'NTR-123', 'NTR-123', '348NTR-123'),
            ]:
                http = Catalog({full: document(), short: document(work(title, pid))})
                record = AVBaseSource().query(full, session=Session(http))
                self.assertEqual(http.asked, [full, short])
                self.assertEqual((record.code, record.title), (full, 'Harbour'))
                results.append(record.payload())
                exact = Catalog({full: document(work(title, pid))})
                self.assertEqual(AVBaseSource().query(full, session=Session(exact)), record)
                self.assertEqual(exact.asked, [full])
            return results
        self.replay(steps)
        self.assertTrue(self.spy.release_avbase.called)

    def test_bare_work_collision_requires_one_unambiguous_release_product_in_either_order(self):
        def steps(_root):
            direct = work('PCHX-702', 'pchx00702')
            other = work('PCHX-702', '48pchx00702', 'Different label')
            for rival in (other, work('PCHX-702', 'foreign-123', 'Other catalogue')):
                for rows in ((direct, rival), (rival, direct)):
                    http = Catalog({'PCHX-702': document(*rows)})
                    found = AVBaseSource().query('PCHX-702', session=Session(http))
                    self.assertEqual(found.title, 'Harbour')
                    self.assertEqual(http.asked, ['PCHX-702'])
            for rows in [(direct, work('PCHX-702', 'pchx702', 'Unresolved')),
                         (other, work('PCHX-702', '72pchx00702', 'Also unresolved'))]:
                http = Catalog({'PCHX-702': document(*rows)})
                with self.assertRaises(SourceFailure):
                    AVBaseSource().query('PCHX-702', session=Session(http))
                self.assertEqual(http.asked, ['PCHX-702'])
        self.replay(steps)

    def test_title_collisions_wrong_volumes_and_unrelated_products_cannot_be_adopted(self):
        def steps(_root):
            for code, entries in [
                ('865TEST-03201', [work('TEST-032-01', '865TEST-3201')]),
                ('865TEST-03201', [work('TEST-032-02', '865TEST-03201')]),
                ('865TEST-03201', [work('865TEST-03201', '865TEST-03202')]),
                ('348NTR-123', [work('348NTR-123', 'NTR-123')]),
                ('390JAC-040', [work('JAC-040', 'JAC-040')]),
                ('300MIUM-98763', [work('MIUM-98763', '300MIUM-98763'), work('300MIUM-98763', 'MIUM-98763')]),
                ('200GANA-98761', [work('GANA-98761', '201GANA-98761')]),
                ('200GANA-98761', [work('GANA-98761', 'GANA-98761A')]),
            ]:
                data = document(*entries)
                http = Catalog({code: data, code[3:]: data})
                with self.subTest(code=code, entries=entries), self.assertRaises(SourceFailure):
                    AVBaseSource().query(code, session=Session(http))
                self.assertLessEqual(len(http.asked), 2)
        self.replay(steps)

    def test_refusal_bad_responses_and_expired_deadlines_stop_the_search(self):
        def steps(_root):
            code = '200GANA-98761'
            for bad in (401, 403, 429, 503, b'<title>Just a moment...</title>', b'broken',
                        b'<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{}}}</script>'):
                http = Catalog({code: bad})
                with self.assertRaises(SourceFailure) as failure:
                    AVBaseSource().query(code, session=Session(http))
                self.assertNotEqual(failure.exception.reason, FailureReason.NOT_FOUND)
                self.assertEqual(http.asked, [code])
            http = Catalog({})
            with self.assertRaises(library.DeadlineExceeded):
                AVBaseSource().query(code, session=Session(http, deadline=time.monotonic() - 1))
            self.assertFalse(http.asked)
        self.replay(steps)

    def test_duplicate_dmm_results_do_not_consume_the_second_detail_slot(self):
        def steps(_root):
            from tests.test_metadata_dmm import ITEM, asked, graphql
            transport = graphql(contents=['ssis00057', '1ssis00057', '1ssis00057', '2ssis00057'],
                                items={'1ssis00057': dict(ITEM, id='wrong', makerContentId='SSIS-057'),
                                       '2ssis00057': dict(ITEM, id='2ssis00057')})
            record = dmm.DmmSource().query('SSIS-057', session=Session(transport))
            self.assertEqual(record.extra['content_id'], '2ssis00057')
            self.assertEqual(asked(transport), [('detail', 'ssis00057'), ('search', 'SSIS 057'),
                                               ('detail', '1ssis00057'), ('detail', '2ssis00057')])
            return record.payload()
        self.replay(steps)
        self.assertTrue(self.spy.release_cids.called)

    def test_cli_reuses_the_avbase_fallback_without_a_third_request(self):
        from scripts import scrape_codes
        from types import SimpleNamespace

        def steps(root):
            keys = ('avbase',)
            provider = library.LibraryMetadataProvider.__new__(library.LibraryMetadataProvider)
            adapter = scrape_codes.ChainAdapter(lambda: provider)
            args = SimpleNamespace(raw_dir=root, refresh=False)
            for code, other in [('200GANA-98761', 'GANA-98761'), ('LUXU-1111', '259LUXU-1111')]:
                http = Catalog({code: document(), other: document()})
                provider.transport = http
                replies = []
                for _ in range(2):
                    results, network = scrape_codes._ask_stage(adapter, query=code, variants=rules.code_query_variants(code),
                        stage='community', members=keys, args=args, health=scrape_codes._health_rows(keys, 'fixture'))
                    replies.append((results['avbase'][1].kind, network))
                self.assertEqual(replies, [('not_found', True), ('not_found', False)])
                self.assertEqual(http.asked, [code, other])
            return replies
        self.replay(steps)

    def test_official_detail_requires_both_the_content_and_any_declared_publisher_number(self):
        from peach.sources import Page

        def steps(_root):
            for source, field, publisher in [(dmm.DmmSource(), 'id', 'makerContentId'),
                                              (r18dev.R18DevSource(), 'content_id', 'dvd_id')]:
                def parse(content, number, source=source, field=field, publisher=publisher):
                    raw = json.dumps({field: content, publisher: number, 'title': 'Harbour'})
                    return source.parse(Page('https://example.invalid/work', raw.encode()), 'PCHX-702')
                self.assertEqual(parse('h_011pchx00702', 'PCHX-702').code, 'PCHX-702')
                for content, number in [('h_011pchx00703', 'PCHX-702'), ('pchx00702', 'PCHX-703'),
                                        ('pchx00702/extra', 'PCHX-702'), ('pchx00702?x=123', 'PCHX-702'),
                                        ('pchx00702ai', 'PCHX-702')]:
                    with self.subTest(field=field, content=content, number=number), self.assertRaises(SourceFailure):
                        parse(content, number)
            return True
        self.replay(steps)
        self.assertTrue(self.spy.release_content.called)

    def test_a_valid_short_hit_after_an_identity_mismatch_does_not_change_the_primary_number(self):
        def steps(_root):
            code, short = '200GANA-98761', 'GANA-98761'
            http = Catalog({code: document(work(code, '201GANA-98761', 'wrong')),
                            short: document(work(short, code))})
            hit = AVBaseSource().query(code, session=Session(http))
            self.assertEqual((hit.code, hit.title), (code, 'Harbour'))
            self.assertEqual(http.asked, [code, short])
            return hit.payload()
        self.replay(steps)

    def test_no_new_lookup_after_a_paused_source_and_no_short_query_after_a_challenge(self):
        from peach.scraping_access import SourcePaused

        def steps(_root):
            paused = Mock(side_effect=SourcePaused('errors.scrapingAccess.coolingDown'))
            with self.assertRaises(SourcePaused):
                AVBaseSource().query('200GANA-98761', session=Session(paused))
            self.assertEqual(paused.call_count, 1)
            code = '200GANA-98761'
            http = Catalog({code: b'<title>Just a moment...</title>' + document()})
            with self.assertRaises(SourceFailure) as failure:
                AVBaseSource().query(code, session=Session(http))
            self.assertEqual(failure.exception.reason, FailureReason.CLOUDFLARE_CHALLENGE)
            self.assertEqual(http.asked, [code])
        self.replay(steps)

    def test_remote_session_keeps_verified_product_evidence_per_serial_and_reuses_it_after_restart(self):
        from peach.settings_file import PeachConfig

        def steps(root):
            config = PeachConfig(root, root / 'config.toml', present=True)
            http = Catalog({'865TEST-03201': document(),
                            'TEST-03201': document(work('TEST-032-01', '865TEST-03201')),
                            '865TEST-3201': document(work('865TEST-3201', '865TEST-3201', 'Lighthouse'))})
            def new():
                provider = library.LibraryMetadataProvider.__new__(library.LibraryMetadataProvider)
                provider.transport = http
                return library._RemoteSession(config, lambda: provider, library._MissCache(root / 'misses.json'),
                                               retrying=False, routes={'amateur': ('avbase',)})
            def collect(session, name):
                problems = []
                row = dict(id=1, name=name, code='865TEST-3201', studio='', path='B:\\Movies\\' + name)
                entries = session._metadata(row, row['code'], ['title'], update=lambda **_: None,
                    issue=lambda *args, **kwargs: problems.append(kwargs))
                self.assertFalse(problems, problems)
                self.assertEqual(len(entries), 1)
                source, data, path = entries[0]
                self.assertEqual(source, 'avbase')
                self.assertEqual(json.loads(path.read_text('utf-8')), data)
                return data['title']
            session = new()
            for active in [session, session, new()]:
                self.assertEqual(collect(active, '865TEST-03201-javgg.net.mp4'), 'Harbour')
            self.assertEqual(collect(session, '865TEST-3201.mp4'), 'Lighthouse')
            self.assertEqual(collect(new(), '865TEST-03201.mp4'), 'Harbour')
            self.assertEqual(http.asked, ['865TEST-03201', 'TEST-03201', '865TEST-3201'])
            return http.asked
        self.replay(steps)


class CollectionPage(unittest.TestCase):
    @desktop_playback
    def test_original_collection_sends_only_the_product_and_keeps_the_matching_volume(self):
        from peach import media_identity, settings_file
        from support.native_release import catalog_server
        from tests.test_web_e2e import offline_attempts

        server, movie = playback_sample(self, filename='865TEST-03201-javgg.net.mp4')
        config = settings_file.load_config(environ={'PEACH_DATA_ROOT': str(server.data)})
        libraries, roots = media_identity.catalog(config)
        for volume in libraries.values():
            volume.update(policy='custom', stages='metadata')
        settings_file.write(media_identity.project(config, libraries, roots), force=True)
        entry = work('TEST-032-01', '865TEST-03201', '灯塔记录')
        entry['products'][0]['date'] = 'Fri May 26 2023 09:00:00 GMT+0900'
        entry['products'][0]['maker']['name'] = 'Test Studio'
        entry['products'].insert(0, dict(title='错误分卷', source='fanza', product_id='865TEST-03202'))
        pages = {'/works?q=865TEST-03201': document(), '/works?q=TEST-03201': document(entry)}
        with catalog_server(pages) as requests:
            server.visit('scan-release-online', released=movie)
        self.assertEqual(requests, list(pages))
        self.assertEqual(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy), [])
        with closing(sqlite3.connect(server.db)) as db:
            code, title, owner = db.execute('SELECT code,catalog_title,field_owners FROM asset WHERE id=1').fetchone()
            self.assertEqual((code, title), ('865TEST-3201', '灯塔记录'))
            self.assertEqual(json.loads(owner)['catalog_title'], 'auto:avbase')
            self.assertEqual(json.loads(owner)['code'], 'scan:filename')
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
        snapshot = config.directory('sources') / 'library-metadata' / '865TEST-03201-avbase.json'
        self.assertEqual(json.loads(snapshot.read_text('utf-8'))['id'], '865TEST-03201')

    @desktop_playback
    def test_filename_is_normalized_once_on_real_collection_with_a_local_source(self):
        from peach import media_identity, settings_file
        server, movie = playback_sample(self, filename='865TEST-03201-javgg.net.mp4')
        config = settings_file.load_config(environ={'PEACH_DATA_ROOT': str(server.data)})
        libraries, roots = media_identity.catalog(config)
        for volume in libraries.values():
            volume.update(policy='local')
        settings_file.write(media_identity.project(config, libraries, roots), force=True)
        movie.with_suffix('.nfo').write_text('<movie><title>灯塔记录</title><num>865TEST-03201</num></movie>', encoding='utf-8')
        server.visit('scan-nfo-release', released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute('SELECT id,name,code,catalog_title FROM asset').fetchall(),
                             [(1, movie.name, '865TEST-3201', '灯塔记录')])
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
