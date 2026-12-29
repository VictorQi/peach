"""站点返回样张先核对作品和商品，再按来源顺序写入原有空图集。"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, sample_followup, sample_images as samples
from support.ledger import fresh_ledger
from support.native_stream import playback_module
from tests.test_sample_images import dmm


class GalleryIdentity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.native)

    def compare(self, scenario):
        outcomes = []
        for impl in (None, self.spy):
            with tempfile.TemporaryDirectory() as directory, patch.object(native_stream, 'extension', return_value=impl):
                root = Path(directory).resolve()
                with closing(sqlite3.connect(fresh_ledger(root))) as db, db:
                    result = scenario(root, db)
                    self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                    self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
                    rows = db.execute("SELECT code,site,position,url,source FROM code_sample_image ORDER BY code,position").fetchall()
                    outcomes.append((result, rows))
        self.assertEqual(*outcomes)

    def test_wrong_series_and_neighboring_serial_cannot_take_gallery_slots(self):
        def scenario(_root, db):
            wrong = [dmm('syn00702', i) for i in range(1, 35)] + [dmm('pchx00703', 1)]
            right = [dmm('pchx00702', i) for i in range(1, 31)]
            candidates = [*wrong, dmm('pchx00702', 1, small=True) + '?small=1', *right, dmm('pchx00702', 31)]
            self.assertEqual(samples.land(db, 'PCHX-702', 'dmm', wrong, source='auto:sample-images@1'), 0)
            self.assertEqual(samples.land(db, 'PCHX-702', 'dmm', candidates, source='auto:sample-images@2'), 30)
            self.assertEqual(samples.official_refs(db, 'PCHX-702'), list(enumerate(right, 1)))
            self.assertEqual(samples.land(db, 'PCHX-702', 'r18dev', right[::-1], source='auto:sample-images@3'), 0)
            self.assertEqual(samples.revert(db, 'auto:sample-images', 'auto:sample-images@3'), 0)
            return samples.detail_refs(db, 'PCHX-702')
        self.compare(scenario)
        self.assertTrue(self.spy.sample_candidate.called)

    def test_delivery_prefix_short_serial_and_product_letters_do_not_collapse(self):
        def scenario(_root, db):
            for code, good, wrong in (
                    ('MCDV-24', 'mcdv24', 'mcdv00024'),
                    ('DANDY-851C', '1dandy00851c', '1dandy00851'),
                    ('MXDLP-0343', 'h_068mxdlp00343', 'h_068mxdlp00342'),
                    ('IBW-483Z', 'ibw00483z', 'ibw00483')):
                urls = [dmm(good, 0), dmm(good, 1000000), dmm(wrong, 1), dmm(good, 2),
                        dmm(good, 3).replace(good, wrong, 1), dmm(good, 4) + '#fragment']
                self.assertEqual(samples.land(db, code, 'dmm', urls, source='fixture'), 1, code)
                self.assertEqual(samples.sample_url(db, code, 1), dmm(good, 2))
        self.compare(scenario)

    def test_mgs_folder_file_and_full_number_all_agree(self):
        def scenario(_root, db):
            ok = 'https://image.mgstage.com/images/x/300mium/1000/cap_e_0_300mium-1000.jpg'
            urls = [ok.replace('/1000/', '/1001/'), ok.replace('1000.jpg', '1001.jpg'),
                    ok.replace('/300mium/', '/301mium/'), ok.replace('/cap_e_', '/pb_e_'),
                    ok + '?small=1', ok]
            self.assertEqual(samples.land(db, '300MIUM-1000', 'mgstage', urls, source='fixture'), 1)
            self.assertEqual(samples.sample_url(db, '300MIUM-1000', 1), ok)
        self.compare(scenario)

    def test_snapshot_cannot_borrow_a_neighboring_gallery_or_hide_a_valid_mirror(self):
        def scenario(root, db):
            bad = root / 'PCHX-702-dmm.json'
            mirror = root / 'PCHX-702-r18dev.json'
            bad.write_text(json.dumps({'content_id': 'pchx00702',
                                       'sample_images': [dmm('1pchx00702', 1), dmm('pchx00703', 1)]}))
            data = {'content_id': 'pchx00702', 'combined': {'content_id': 'pchx00703',
                    'gallery': [{'image_full': dmm('pchx00702', 1)}]}}
            self.assertFalse(samples.r18dev_gallery(data))
            data['combined']['content_id'] = 'pchx00702'
            mirror.write_text(json.dumps(data))
            result = samples.snapshot_samples([bad, mirror])
            self.assertEqual(result, ('r18dev', [dmm('pchx00702', 1)]))
            return result
        self.compare(scenario)

    def test_a_conflicting_source_record_is_a_failure_not_a_negative_lookup(self):
        from types import SimpleNamespace
        def scenario(_root, _db):
            for site, fetch, provider, data in [
                ('dmm', samples.fetch_dmm, 'peach.sources.DmmSource.query',
                 {'content_id': 'pchx00702', 'raw': {'id': 'pchx00703'}, 'sample_images': [dmm('pchx00702', 1)]}),
                ('r18dev', samples.fetch_r18dev, 'peach.sources.R18DevSource.query',
                 {'content_id': 'pchx00702', 'combined': {'content_id': 'pchx00703',
                   'gallery': [{'image_full': dmm('pchx00703', 1)}]}}),
            ]:
                with self.subTest(site=site), patch(provider, return_value=SimpleNamespace(extra=data)):
                    with self.assertRaises(ValueError):
                        fetch(None, 'PCHX-702')
        self.compare(scenario)

    def test_foreign_products_are_not_remembered_as_a_week_without_samples(self):
        def scenario(root, db):
            misses = samples.Misses(root / 'none.json')
            sites = dict(dmm=Mock(return_value=[dmm('pchx00703', 1)]),
                         r18dev=Mock(return_value=[dmm('pchx00702', 1)]))
            with patch.dict(samples.FETCHERS, sites, clear=True):
                result = sample_followup._ask_sites(None, 'PCHX-702', ('dmm', 'r18dev'),
                                                    misses=misses, paused=set(), room=2, deadline=10)
            self.assertEqual(result, ('r18dev', [dmm('pchx00702', 1)], '', 2))
            self.assertFalse(misses.fresh('dmm', 'PCHX-702'))
            return result
        self.compare(scenario)

    def test_other_registered_galleries_keep_their_explicit_owner(self):
        def scenario(_root, db):
            source = 'https://www.prestige-av.com/images/sample-1.jpg'
            self.assertEqual(samples.land(db, 'PCHX-702', 'prestige', [source], source='manual'), 1)
            self.assertEqual(samples.land(db, 'PCHX-702', 'dmm', [dmm('pchx00702', 1)], source='auto:sample-images@1'), 0)
            self.assertEqual(samples.sample_url(db, 'PCHX-702', 1), source)
        self.compare(scenario)
