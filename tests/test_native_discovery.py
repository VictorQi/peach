"""发现页与关联队列共用排序，核对相同记录的选择、理由与回写范围。"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import partial
import json
from operator import itemgetter
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, related, taste_browsing, taste_preferences, web_jav_discovery as discovery
from peach.web_contract import WebContract
from peach.web_router import dispatch_api_get, dispatch_api_post
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_release import catalog_server, install_discovery
from support.native_stream import playback_module, playback_sample
from tests.test_native_releases import release_pages, seed_releases


def corpus(size=130):
    seed = 0x7358

    def roll(n):
        nonlocal seed
        seed = (seed * 1664525 + 1013904223) & 0xffffffff
        return seed % n

    rows = []
    for n in range(1, size + 1):
        features = {'tag': {31 + roll(7), 41 + roll(4)}, 'performer': {51 + roll(6)}, 'series': {61 + roll(5)},
                    'creator': {71 + roll(7)}, 'studio': {81 + roll(3)}}
        year = 2015 + roll(10)
        rows.append(dict(id=n, code=f'PCHX-{n:04}', release_date=str(year), year=year, duration=100 + roll(5400),
                         entities=features, preference_score=roll(16) * .0625, source_score=None if n % 7 == 0 else n % 5 + 1))
    return rows


class Ranking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def compare(self, action):
        with patch.object(native_stream, 'extension', return_value=None):
            expected = action()
        with patch.object(native_stream, 'extension', return_value=self.spy):
            actual = action()
        self.assertEqual(actual, expected)
        return actual

    def test_generated_selection_keeps_order_reasons_and_original_precision(self):
        source = {'id': 0, 'entities': {'tag': {31, 41}, 'performer': {51}, 'studio': {81}}}
        for size in (130, 4000):
            candidates = corpus(size)
            for field in (None, 'release_date', 'source_score', 'duration', 'code'):
                for desc in ((True, False) if field else (True,)):
                    rank = partial(related.rank_related, source, candidates, 60, seed='jav:external',
                                   order_by=field, descending=desc, relevance_for=itemgetter('preference_score'))
                    with self.subTest(size=size, field=field, descending=desc):
                        selected = self.compare(rank)
                        self.assertEqual(len(set(r['id'] for r in selected)), 60)
                        self.assertTrue(all(r['preference_score'] > 0 for r in selected))
            self.assertFalse(any('why_codes' in row or 'related_score' in row for row in candidates))
        self.assertEqual(self.spy.rank_discoveries.call_count, 18)

    def test_equal_tag_weights_can_mix_local_ids_with_unresolved_names(self):
        source = {'id': 0, 'entities': {'tag': {17, 'name:sample', 'name:17'}}}
        rows = [dict(id=1, entities=source['entities'], preference_score=0.9),
                dict(id=2, entities={}, preference_score=0.5),
                dict(id=3, entities={'tag': {9}}, preference_score=0.0)]
        def rank():
            return related.rank_related(source, rows, 3, relevance_for=lambda r: r['preference_score'])
        selected = self.compare(rank)
        self.assertEqual([r['id'] for r in selected], [1, 2])
        self.assertEqual(selected[0]['shared_tags'], [17, 'name:17', 'name:sample'])
        self.assertEqual(selected[0]['why_codes'], ['labels.related.similarTags'])
        self.assertFalse(selected[1]['why_codes'])
        self.assertTrue(self.spy.rank_discoveries.called)

    def test_field_order_leaves_unknown_values_at_the_end_and_never_loses_a_tie(self):
        rows = [dict(id=n, duration=value) for n, value in enumerate([None, 0, None, 50, 50, 100, None], start=1)]
        for desc in (True, False):
            rank = partial(related.rank_related, {'id': 0}, rows, 10, seed='jav:library', order_by='duration',
                           descending=desc, relevance_for=lambda _: .5)
            selected = self.compare(rank)
            self.assertEqual([r['duration'] for r in selected],
                             ([100, 50, 50, 0] if desc else [0, 50, 50, 100]) + [None] * 3)
            self.assertEqual(len({r['id'] for r in selected}), 7)
        self.assertTrue(self.spy.rank_discoveries.called)

    def test_preference_dimensions_share_one_people_weight_and_average_all_tags(self):
        profile = {'performer': {11: .5}, 'creator': {22: .7}, 'studio': {44: .4},
                   'tag': {'name:alpha': .4, 2: .8}, 'series': {}, 'era': {'2025': .2}, 'length': {'2': .4}}
        names = {key: {eid: str(eid) for eid in values} for key, values in profile.items()}
        sources = {key: {eid: ['watched'] for eid in values} for key, values in profile.items()}
        def score():
            row = dict(entities={'performer': {11}, 'creator': {22}, 'studio': set(), 'tag': {'name:alpha', 2, 9}},
                       duration=7200, release_date='2026-12-30')
            return taste_preferences.preference_score(row, profile, names, sources), row['reason_params']
        (value, reasons), params = self.compare(score)
        expected = (.4 * .7 + .34 * .4 + .03 * .2 + .03 * .4) / (.4 + .12 + .34 + .03 + .03)
        self.assertEqual(value, round(expected, 4))
        self.assertEqual(len(params), len(reasons))
        self.assertTrue(self.spy.discovery_score.called)

    def test_non_selected_items_do_not_render_explanations(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            app = WebContract(fresh_ledger(root), cover_root=root / 'generated/covers',
                              follow_secrets_root=root / 'secrets', taste_history_store=root / 'private/history.sqlite')
            try:
                app.followups.stop()
                profile = ({'era': {'2025': .85}}, {'era': {}}, {'era': {'2025': ['watched']}})
                candidates = [dict(id=i, code=f'PCHX-{i}', release_date='2026-01-01', entities={})
                              for i in range(1, 4101)]
                with patch.object(native_stream, 'extension', return_value=self.spy), \
                        patch.object(discovery, 'preference_profile', return_value=profile), \
                        patch.object(discovery, '_external', return_value=candidates), \
                        patch.object(taste_preferences, 'taste_text', wraps=taste_preferences.taste_text) as format_reason:
                    ranked = discovery._ranked(app, 'external', 'taste', True, 9)
                    self.assertEqual((ranked['total'], len(ranked['bounded']), len(ranked['picked'])), (4100, 4000, 9))
                    self.assertEqual(format_reason.call_count, 9)
                    self.assertEqual([r['id'] for r in ranked['bounded']], list(range(1, 4001)))
                    self.assertEqual([r['rank'] for r in ranked['picked']], list(range(1, 10)))
                    self.assertTrue(all(r['reasons'] for r in ranked['picked']))
            finally:
                app.stop_background_jobs()

    def test_browsing_changes_invalidate_the_list_but_repeated_visits_on_one_day_do_not(self):
        def scenario():
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                app = WebContract(fresh_ledger(root), cover_root=root / 'generated/covers',
                                  follow_secrets_root=root / 'secrets', taste_history_store=root / 'private/history.sqlite')
                try:
                    app.followups.stop()
                    with app.database.write_transaction() as db:
                        db.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at)"
                                   " VALUES(3,'performer','示例甲','示例甲','1','1')")
                        db.execute("INSERT INTO feed_discovery(code,title,performers,release_date,discovered_at,scrape_error)"
                                   " VALUES('PCHX-701','样本一','示例甲','2026-01-01','2026-01-01','offline')")
                    clock = [datetime(2026, 12, 27, 1, tzinfo=timezone.utc)]
                    browser = taste_browsing.BrowsingRecorder(app, clock=lambda: clock[0])
                    def read():
                        return dispatch_api_get(app, '/api/jav/discoveries', {})['items']
                    with patch.object(discovery, 'preference_profile', wraps=discovery.preference_profile) as profile:
                        self.assertFalse(read())
                        observed = []
                        for hours in (0, 6, 24):
                            clock[0] += timedelta(hours=hours)
                            self.assertTrue(browser.work('PCHX-701', lambda: ['示例甲']))
                            item, = read()
                            observed.append(item['score'])
                        self.assertEqual(profile.call_count, 3)
                        self.assertEqual(observed[0], observed[1])
                        self.assertGreater(observed[2], observed[0])
                    return observed
                finally:
                    app.stop_background_jobs()
        self.compare(scenario)

    def test_history_wal_commit_changes_version_without_rewriting_the_main_database(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            history = root / 'history.sqlite'
            app = WebContract(fresh_ledger(root), cover_root=root / 'generated/covers',
                              follow_secrets_root=root / 'secrets', taste_history_store=history)
            try:
                app.followups.stop()
                with closing(sqlite3.connect(history)) as db:
                    db.execute('PRAGMA journal_mode=WAL')
                    db.execute('PRAGMA wal_autocheckpoint=0')
                    db.execute('CREATE TABLE visits (id INTEGER PRIMARY KEY)')
                    db.commit()
                    stamped = history.stat().st_mtime_ns
                    first = discovery._ranking_inputs(app, 'external')
                    db.execute('INSERT INTO visits VALUES (1)')
                    db.commit()
                    self.assertEqual(history.stat().st_mtime_ns, stamped)
                    self.assertNotEqual(discovery._ranking_inputs(app, 'external'), first)
            finally:
                app.stop_background_jobs()

    def test_metadata_controls_share_the_ranked_cohort_and_cache_and_do_not_reveal_paths(self):
        def scenario():
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                app = WebContract(fresh_ledger(root), cover_root=root / 'generated/covers',
                                  follow_secrets_root=root / 'secrets', taste_history_store=root / 'private/history.sqlite')
                try:
                    app.followups.stop()
                    with app.database.write_transaction() as db:
                        seed_releases(db)
                    profile = ({'era': {'2025': .8}}, {'era': {}}, {'era': {'2025': ['watched']}})
                    cache = discovery.discovery_metadata(app)
                    with patch.object(discovery, 'preference_profile', return_value=profile), \
                            patch.object(cache, 'ensure', return_value=None) as start:
                        args = dict(limit=2, sort='taste')
                        first = dispatch_api_get(app, '/api/jav/discoveries', args)
                        self.assertEqual(len(first['items']), 2)
                        start.assert_not_called()
                        dispatch_api_post(app, '/api/jav/discoveries/metadata', dict(action='refresh', **args))
                        start.assert_called_once_with([r['code'] for r in first['items']], refresh=True, job_id=None)
                        second = dispatch_api_get(app, '/api/jav/discoveries', args)
                        self.assertEqual(first, second)
                        self.assertNotIn(str(root), json.dumps(first))
                        return first
                finally:
                    app.stop_background_jobs()
        self.compare(scenario)
        self.assertTrue(self.spy.discovery_cohort.called)


class DiscoveryPage(unittest.TestCase):
    @desktop_playback
    def test_original_page_ranks_local_and_remote_works_with_the_same_session(self):
        from tests.test_web_e2e import offline_attempts
        server, media = playback_sample(self, subtitles=False)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.execute("UPDATE asset SET code='PCHX-880',studio='晨光',release_date='2026-01-01',"
                       "catalog_title='本地纪行',region='jp' WHERE id=1")
            seed_releases(db)
        pages = release_pages()
        with catalog_server(pages, installer=install_discovery) as paths:
            server.visit('discoveries', released=media)
        self.assertEqual(sorted(paths), sorted(pages))
        self.assertEqual(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy), [])
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT id,code FROM asset").fetchall(), [(1, 'PCHX-880')])
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
