"""复核决定必须能用同一批来源、在两份隔离账本上重放。"""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import csv
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import metadata_auto_apply as auto, native_stream, web_auto_landings as landings, web_review as review
from peach.field_owners import RevisionConflict
from peach.web_state import WebContract
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_module, playback_sample
from support.web import route_client

STAMP = '2026-01-01T00:00:00Z'


def candidates(folder):
    rows = [('first', 'Sample Artist', '风景|旅行', 'candidate'),
            ('second', 'Sample Artist', '纪录片', 'candidate'),
            ('first', 'First Copy', '重复', 'candidate'),
            ('', 'No Key', '空键', 'candidate')]
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'creator-tags-candidate-20260101.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('board', 'creator', 'tags', 'status'))
        writer.writerows(rows)


def link_creator(db):
    db.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
               "VALUES(71,'creator','Sample Artist','sample artist',?,?)", (STAMP, STAMP))
    db.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(1,71,'creator','board',1)")


def decision(contract, key, status, **kwargs):
    return review.w_review_decision(contract, dict(category='creator_tags', item_key=key, status=status, **kwargs))


def snapshot(contract):
    with contract.read_connection() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        return [list(map(tuple, db.execute(query))) for query in (
            "SELECT category,item_key,status,reviewer,note FROM review_decision ORDER BY item_key",
            "SELECT category,item_key,status,reviewer,note,decided_at FROM review_decision_history ORDER BY item_key",
            "SELECT source_genre,raw_genre,peach_tag FROM genre_decision ORDER BY source_genre",
            "SELECT id,catalog_title,release_date,field_owners,mutation_revision FROM asset ORDER BY id",
            "SELECT asset_id,tag,confidence,source FROM asset_tag ORDER BY tag",
            "SELECT asset_id,entity_id,role,source,confidence,metadata_json FROM asset_entity ORDER BY entity_id",
        )]


class Decisions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spy = Mock(wraps=self.native)

    def library(self, name):
        folder = self.root / name
        folder.mkdir()
        db = fresh_ledger(folder)
        with closing(sqlite3.connect(db)) as conn, conn:
            fixture = Path(__file__).resolve().parent / 'fixtures/native-playback.sql'
            conn.execute(fixture.read_text('utf-8'), dict(name='fourthmovie.mp4', size=1024))
            link_creator(conn)
        candidates(folder / 'generated')
        return WebContract(db, candidate_root=folder / 'generated', cover_root=folder / 'covers',
                           logo_root=folder / 'logos', avatar_root=folder / 'avatars')

    def replay(self, run):
        states = []
        for name, module in [('reference', None), ('native', self.spy)]:
            with patch.object(native_stream, 'extension', return_value=module), patch.object(review, 'time') as clock:
                clock.strftime.return_value = STAMP
                contract = self.library(name)
                states.append((run(contract), snapshot(contract)))
        self.assertEqual(*states)

    def test_original_routes_match_for_signed_in_and_anonymous_requests(self):
        from peach.api import create_app
        from peach.config import PeachSettings

        def steps(contract):
            root = contract.db_path.parent
            app = create_app(PeachSettings(
                db_path=contract.db_path, token='fixture', configured=True, candidate_root=contract.candidate_root,
                logo_root=root / 'logos', cover_root=root / 'covers', avatar_root=root / 'avatars',
                follow_state_root=root / 'state', entry_links_root=root / 'state'))
            body = dict(category='creator_tags', item_key='first', status='skipped')
            results = []
            with closing(app.state.http_transport), route_client(app) as client:
                for path, payload in [('', None), ('/decision', body), ('/genre', {'genre': 'Nature', 'tag': '自然'}),
                                      ('/auto-landings', None), ('/auto-landings/revert', {'items': ['gone']})]:
                    url = '/api/review' + path
                    response = client.get(url) if payload is None else client.post(url, json=payload)
                    self.assertEqual(response.status_code, 401, response.text)
                    results.append(response.json())
                self.assertFalse(snapshot(contract)[0])
                client.params = {'t': 'fixture'}
                for path, payload, status in [
                    ('', None, 200), ('/decision', body, 200), ('', None, 200),
                    ('/decision', dict(body, status='restore'), 200), ('/decision', dict(body, status='restore'), 400),
                    ('/decision', dict(body, status='approved'), 200),
                    ('/genre', {'genre': 'Nature', 'tag': '自然'}, 200),
                    ('/auto-landings', None, 200), ('/auto-landings/revert', {'items': ['gone']}, 400),
                ]:
                    url = '/api/review' + path
                    response = client.get(url) if payload is None else client.post(url, json=payload)
                    self.assertEqual(response.status_code, status, response.text)
                    results.append(response.json())
            return results
        self.replay(steps)

    def test_a_later_decision_reopens_once_and_approval_writes_the_two_tag_projections(self):
        def steps(contract):
            pending = review.q_review(contract)
            self.assertEqual(pending['skipped_rows']['creator_tags'], 1)
            self.assertEqual([r['item_key'] for r in pending['sections']['creator_tags']], ['first', 'second'])
            self.assertEqual(review.q_review_counts(contract)['counts'], pending['counts'])
            receipt = decision(contract, 'second', 'skipped', note='check later')
            decision(contract, 'first', 'rejected', note='manual')
            held = review.q_review(contract)
            self.assertEqual(held['queues']['ignored']['counts']['creator_tags'], 1)
            self.assertEqual(held['queues']['later']['counts']['creator_tags'], 1)
            decision(contract, 'second', 'restore')
            with self.assertRaises(ValueError):
                decision(contract, 'second', 'restore')
            decision(contract, 'first', 'restore')
            result = decision(contract, 'first', 'approved', selected_ids=[1, 1], tags='风景|旅行')
            self.assertEqual(result['applied_assets'], 1)
            self.assertEqual(decision(contract, 'first', 'approved'), result)
            current = snapshot(contract)
            self.assertEqual(len(current[1]), 2)
            self.assertEqual(len(current[4]), 2)
            self.assertEqual(len([r for r in current[5] if r[2] == 'tag']), 2)
            return pending, held, receipt, result, review.q_review(contract)
        self.replay(steps)
        self.assertTrue(self.spy.review_queues.called)
        self.assertTrue(self.spy.review_record.called)
        self.assertTrue(self.spy.review_restore.called)
        self.assertTrue(self.spy.review_creator_tags.called)

    def test_counts_and_cards_share_members_and_queue_classification(self):
        contract = self.library('projection')
        with patch.object(native_stream, 'extension', return_value=self.spy), \
                patch.object(review, '_review_queue', side_effect=AssertionError('unexpected queue fallback')):
            counts = review.q_review_counts(contract)
            listing = review.q_review(contract)
        self.assertEqual(counts['counts'], listing['counts'])
        self.assertEqual(counts['counts']['creator_tags'], 2)
        self.assertEqual(self.spy.review_queues.call_count, 1)
        self.assertTrue(self.spy.review_candidates.called)

    def test_a_late_restore_cannot_archive_a_newer_decision(self):
        def steps(contract):
            decision(contract, 'first', 'skipped', note='old')
            original = review._queue_rows

            def changed(*args):
                rows = original(*args)
                with closing(sqlite3.connect(contract.db_path)) as other, other:
                    other.execute("UPDATE review_decision SET status='rejected',note='new' WHERE item_key='first'")
                return rows

            with patch.object(review, '_queue_rows', side_effect=changed), self.assertRaises(ValueError):
                decision(contract, 'first', 'restore')
            after = snapshot(contract)
            self.assertEqual(after[0][0][2:], ('rejected', 'local-default', 'new'))
            self.assertEqual(after[1], [])
        self.replay(steps)

    def test_invalid_scope_stale_approval_and_an_interrupted_second_tag_roll_back(self):
        def steps(contract):
            for claims in ({'selected_ids': [1, 2]}, {'creator': 'Wrong'}, {'tags': '旅行|风景'}):
                with self.assertRaises(ValueError):
                    decision(contract, 'first', 'approved', **claims)
            with self.assertRaises(ValueError):
                decision(contract, 'missing', 'approved')
            before = snapshot(contract)
            self.assertFalse(before[0])
            with contract.write_transaction() as db:
                db.execute("CREATE TRIGGER reject_second BEFORE INSERT ON asset_tag WHEN new.tag='旅行' "
                           "BEGIN SELECT RAISE(ABORT,'second tag'); END")
            with self.assertRaisesRegex(sqlite3.IntegrityError, 'second tag'):
                decision(contract, 'first', 'approved')
            self.assertEqual(snapshot(contract), before)
            with contract.write_transaction() as db:
                db.execute("UPDATE asset SET disposal='trash' WHERE id=1")
            with self.assertRaisesRegex(ValueError, '没有匹配'):
                decision(contract, 'first', 'approved')
            self.assertFalse(snapshot(contract)[0])
        self.replay(steps)

    def test_matching_metadata_approval_records_source_versions_and_rejects_late_writes(self):
        def steps(contract):
            candidate = {'candidate_key': 'title:fixture', 'source': 'local_nfo',
                         'value': 'Coast', 'display_value': 'Coast', 'confidence': 1.0}
            group = {'item_key': 'asset:1:title', 'asset_id': 1, 'asset_path': r'B:\Movies\fourthmovie.mp4',
                     'status': 'candidate', 'field': 'title', 'candidates_json': json.dumps([candidate])}
            file = contract.candidate_root / 'library-metadata-field-candidates.csv'
            with file.open('w', encoding='utf-8-sig', newline='') as target:
                writer = csv.DictWriter(target, fieldnames=group)
                writer.writeheader()
                writer.writerow(group)
            body = dict(category='metadata_fields', item_key=group['item_key'], status='approved',
                        expected_revision=0, candidate_key='title:fixture', note='looks good')
            with self.assertRaises(ValueError):
                review.w_review_decision(contract, dict(body, candidate_key='missing'))
            self.assertFalse(snapshot(contract)[0])
            result = review.w_review_decision(contract, body)
            self.assertEqual(result['asset_revisions'], {'1': {'before': 0, 'after': 1}})
            before = snapshot(contract)
            self.assertEqual(before[3][0][1], 'Coast')
            self.assertEqual(json.loads(before[0][0][4])['user_note'], 'looks good')
            with self.assertRaises(RevisionConflict) as stale:
                review.w_review_decision(contract, dict(body, note='late'))
            self.assertEqual(snapshot(contract), before)
            return result, type(stale.exception).__name__
        self.replay(steps)
        self.assertTrue(self.spy.review_receipt.called)

    def test_genre_and_rejection_states_preserve_manual_and_automatic_boundaries(self):
        def steps(contract):
            for genre, tag in [('', 'scene'), ('view', 'performer:Name'), ('view', 'x' * 81)]:
                with self.assertRaises(ValueError):
                    review.w_review_genre(contract, dict(genre=genre, tag=tag))
            results = [review.w_review_genre(contract, dict(genre=' Example  Genre ', tag=tag))
                       for tag in ('风景', '', '旅行')]
            self.assertEqual(len(snapshot(contract)[2]), 1)
            with contract.write_transaction() as db:
                db.execute("INSERT INTO review_decision(category,item_key,status,note,updated_at) "
                           "VALUES('creator_tags','first','rejected',?,?)", (json.dumps({'auto_rejected': True}), STAMP))
            decision(contract, 'second', 'rejected', note='{"auto_rejected":1}')
            with self.assertRaises(ValueError):
                decision(contract, 'first', 'restore')
            queue = review.q_review(contract)['queues']['ignored']['sections']['creator_tags']
            self.assertEqual([x['item_key'] for x in queue], ['second'])
            return results, queue
        self.replay(steps)
        self.assertTrue(self.spy.review_genre.called)

    def test_two_restore_requests_archive_exactly_one_prior_decision(self):
        contract = self.library('concurrent')
        with patch.object(native_stream, 'extension', return_value=self.native):
            decision(contract, 'second', 'skipped')
            def restore(_):
                try:
                    decision(contract, 'second', 'restore')
                    return True
                except ValueError:
                    return False
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(pool.map(restore, range(2)), [False, True])
            current = snapshot(contract)
            self.assertFalse(current[0])
            self.assertEqual(len(current[1]), 1)

    def test_old_plan_cannot_remove_a_new_decision_or_overwrite_a_manually_owned_value(self):
        def steps(contract):
            rule = auto.VERIFIED_REPLACE_RULE
            item = 'SAMPLE-101:title'
            note = dict(rule=rule, source='makers', value='Beach', batch=rule + '@1',
                        previous=[dict(asset_id=1, value='Coast', owner='scan')])
            with contract.write_transaction() as db:
                db.execute("UPDATE asset SET catalog_title='Beach',field_owners=? WHERE id=1",
                           (json.dumps({'catalog_title': 'auto:makers'}),))
                db.execute("INSERT INTO review_decision(category,item_key,status,note,updated_at) "
                           "VALUES('metadata_fields',?,'approved',?,?)", (item, json.dumps(note), STAMP))
                plan = auto.planned_verified_revert(db, rule)
                db.execute("UPDATE review_decision SET note=? WHERE item_key=?", (json.dumps(dict(note, batch=rule + '@2')), item))
            before = snapshot(contract)
            with self.assertRaises(ValueError), contract.write_transaction() as db:
                auto.revert_verified(db, plan)
            self.assertEqual(snapshot(contract), before)
            with contract.write_transaction() as db:
                fresh = auto.planned_verified_revert(db, rule)
                db.execute("UPDATE asset SET field_owners=? WHERE id=1",
                           (json.dumps({'catalog_title': 'user:manual'}),))
            manual = snapshot(contract)
            with self.assertRaises(ValueError), contract.write_transaction() as db:
                auto.revert_verified(db, fresh)
            self.assertEqual(snapshot(contract), manual)
            with contract.write_transaction() as db:
                db.execute("UPDATE asset SET field_owners=? WHERE id=1",
                           (json.dumps({'catalog_title': 'auto:makers'}),))
                done = auto.revert_verified(db, fresh)
            self.assertEqual(done, {'restored': 1, 'removed_tags': 0, 'decisions': 1})
            current = snapshot(contract)
            self.assertEqual(current[3][0][1], 'Coast')
            self.assertEqual(json.loads(current[3][0][3]), {'catalog_title': 'scan'})
            return done
        self.replay(steps)

    def test_revert_preview_rejects_changes_and_preserves_a_later_manual_edit(self):
        def steps(contract):
            rule = auto.VERIFIED_REPLACE_RULE
            item = 'SAMPLE-101:release_date'
            payload = dict(rule=rule, source='makers', value='2025-01-02', batch=rule + '@2026-01-01T00:00:00Z',
                           previous=[dict(asset_id=1, value='2025-01-01', owner='')])
            with contract.write_transaction() as db:
                db.execute("UPDATE asset SET release_date=?,field_owners=? WHERE id=1",
                           (payload['value'], json.dumps({'release_date': 'auto:makers'})))
                db.execute("INSERT INTO review_decision(category,item_key,status,note,updated_at) "
                           "VALUES('metadata_fields',?,'approved',?,?)", (item, json.dumps(payload), STAMP))
            preview = landings.q_auto_landings(contract, dict(items=[item, item]))
            self.assertEqual(len(preview['restores']), 1)
            with contract.write_transaction() as db:
                db.execute("UPDATE asset SET release_date='2025-01-03',field_owners=? WHERE id=1",
                           (json.dumps({'release_date': 'user:manual'}),))
            with self.assertRaises(ValueError):
                landings.w_auto_landing_revert(contract, preview)
            self.assertEqual(list(contract.db_path.parent.glob('ledger.pre-*.db')), [])
            changed = landings.q_auto_landings(contract, dict(items=[item]))
            outcome = landings.w_auto_landing_revert(contract, changed)
            backup = outcome.pop('backup')
            self.assertTrue((contract.db_path.parent / backup).is_file())
            self.assertEqual(outcome['restored'], 0)
            self.assertEqual(outcome['decisions'], 1)
            self.assertEqual(snapshot(contract)[3][0][2], '2025-01-03')
            return preview, changed, outcome
        self.replay(steps)
        self.assertTrue(self.spy.review_revert.called)
        self.assertTrue(self.spy.review_landings.called)


class OriginalReview(unittest.TestCase):
    @desktop_playback
    def test_original_review_page_defers_restores_and_applies_creator_tags_after_restart(self):
        server, movie = playback_sample(self)
        with closing(sqlite3.connect(server.db)) as conn, conn:
            link_creator(conn)
        candidates(server.data / 'generated')
        server.visit('review-later', released=movie)
        with closing(sqlite3.connect(server.db)) as conn:
            self.assertEqual(conn.execute('SELECT item_key,status FROM review_decision').fetchall(),
                             [('first', 'skipped')])
        server.visit('review-approve', released=movie)
        with closing(sqlite3.connect(server.db)) as conn:
            self.assertEqual(conn.execute('SELECT item_key,status FROM review_decision').fetchall(),
                             [('first', 'approved')])
            self.assertEqual(conn.execute('SELECT item_key,status FROM review_decision_history').fetchall(),
                             [('first', 'skipped')])
            self.assertEqual(set(conn.execute('SELECT tag FROM asset_tag WHERE asset_id=1')),
                             {('风景',), ('旅行',)})
            self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
