"""独立同意的公共资料贡献；每周一份候选快照，与口味研究授权无关。"""
from __future__ import annotations

from datetime import datetime, timezone
import gzip
import json
import threading
import time
import uuid

from filelock import FileLock

from . import library_sharing, native_stream, remote_reporting
from .fsutil import atomic_write_text
from .research_participation import instance as valid_instance
from .seed_contributions import FILENAME, MAX_BYTES, MAX_RAW_BYTES, SCHEMA, collect, parse_snapshot
from .user_messages import UserValueError


def _within_budget(raw_size, compressed_size):
    if module := native_stream.extension():
        return module.sharing_budget((raw_size, compressed_size), (MAX_RAW_BYTES, MAX_BYTES))
    return raw_size <= MAX_RAW_BYTES and compressed_size <= MAX_BYTES


def _compressed(raw):
    if len(raw) > MAX_RAW_BYTES:
        raise UserValueError('errors.seedSharing.tooLarge')
    data = gzip.compress(raw, mtime=0)
    if not _within_budget(len(raw), len(data)):
        raise UserValueError('errors.seedSharing.tooLarge')
    return data


def _projection(proposals, pack, receipt):
    states = [(path.stem in pack.facts, path.stem in pack.withdrawals) for path in proposals]
    if module := native_stream.extension():
        counts, public = module.sharing_snapshot(states, receipt)
        return dict(zip(('pending', 'adopted', 'withdrawn'), counts, strict=True)), public
    names = {'pending': 0, 'adopted': 0, 'withdrawn': 0}
    for adopted, withdrawn in states:
        names['adopted' if adopted else 'withdrawn' if withdrawn else 'pending'] += 1
    public = {key: value for key, value in receipt.items()
              if key in {'status', 'period', 'raw_bytes', 'compressed_bytes', 'reason', 'snapshot_id'}}
    return names, public


def _delivery_result(matched, saved, result):
    prior = str(saved.get('status') or '')
    status = str(result.get('status', 'unknown'))
    reason = str(result.get('reason') or 'unknown')
    if module := native_stream.extension():
        return module.sharing_delivery(matched, prior, status, reason)
    if not all(matched) or prior not in {'queued', 'unknown'}:
        return None
    if status not in {'accepted', 'failed', 'unknown', 'blocked'}:
        return None
    public = {'network', 'http_status', 'rate_limit', 'queue_full', 'consent', 'disabled'}
    return status, reason if reason in public else 'unknown'


def _attempt_state(saved, period):
    return str(saved.get('status') or ''), bool(saved.get('attempted')), saved.get('period') == period


def _same_attempt(current, saved, identity):
    same_choice = current.get('revision') == identity['revision'] == saved.get('revision')
    return same_choice, saved.get('snapshot_id') == identity['snapshot_id']


def _can_send(matched, stopped, state):
    if module := native_stream.extension():
        return module.sharing_send(matched, stopped, state)
    status, attempted, same_week = state
    return all(matched) and not stopped and same_week and not attempted and status == 'queued'


class Service:
    def __init__(self, config, contract):
        self.config, self.contract = config, contract
        self.root = config.directory('state')
        self.choice_path = self.root / 'seed-sharing.json'
        self.receipt_path = self.root / 'seed-sharing-attempt.json'
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread = None
        self._preview = None
        self._mutex = threading.RLock()

    def lock(self):
        self.root.mkdir(parents=True, exist_ok=True)
        return FileLock(str(self.choice_path) + '.lock', timeout=5)

    def choice(self):
        value = remote_reporting._read(self.choice_path)
        return value if (value.get('enabled') is True and type(value.get('consent_schema')) is int
                         and value['consent_schema'] == SCHEMA
                         and all(valid_instance(value.get(key)) for key in ('instance', 'revision'))) else {}

    def snapshot(self):
        from .seed_catalog import load
        pack = load()
        names, last = _projection((self.root / 'seed-name-proposals').glob('*.json'), pack,
                                  remote_reporting._read(self.receipt_path))
        return {'enabled': bool(self.choice()), 'available': bool(library_sharing.target()), 'schema': SCHEMA,
                'name_candidates': names, 'seed_revision': pack.revision,
                'last_attempt': last}

    def preview(self):
        payload = collect(self.contract, self.config).model_dump(mode='json', exclude_none=True)
        raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
        _compressed(raw)
        token = uuid.uuid4().hex
        with self._mutex:
            self._preview = token, time.monotonic() + 600
        return {'data': payload, 'bytes': len(raw), 'token': token, 'schema': SCHEMA}

    def validate_choice(self, body):
        if type(body.get('enabled')) is not bool:
            raise UserValueError('errors.seedSharing.invalidChoice')
        if body['enabled'] and not library_sharing.accepts_preview(body, self._preview, SCHEMA):
            raise UserValueError('errors.seedSharing.previewFirst')

    def save(self, body):
        with self._mutex:
            self.validate_choice(body)
            return self._save_valid_choice(body['enabled'])

    def _save_valid_choice(self, enabled):
        with self.lock():
            instance = remote_reporting._read(self.choice_path).get('instance')
            atomic_write_text(self.choice_path, json.dumps({'enabled': enabled, 'consent_schema': SCHEMA,
                'revision': uuid.uuid4().hex, 'instance': instance if valid_instance(instance) else uuid.uuid4().hex}))
            attempt = remote_reporting._read(self.receipt_path)
            if attempt.get('status') == 'queued':
                atomic_write_text(self.receipt_path, json.dumps({**attempt,
                    'status': 'unknown' if attempt.get('attempted') else 'blocked', 'reason': 'consent'}))
        self._preview = None
        self._wake.set()
        return self.snapshot()

    def _gate(self, identity, envelope):
        if self._stop.is_set() or [item.type for item in envelope.items] != ['event', 'attachment']:
            return False
        attachment = envelope.items[1]
        if attachment.headers.get('filename') != FILENAME:
            return False
        import io
        data = attachment.payload.get_bytes()
        if len(data) > MAX_BYTES:
            return False
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as zipped:
                raw = zipped.read(MAX_RAW_BYTES + 1)
            if not _within_budget(len(raw), len(data)):
                return False
            payload = parse_snapshot(raw)
            period = datetime.now(timezone.utc).strftime('%G-W%V')
            if not payload.claims or payload.period != period:
                return False
        except (ValueError, OSError, EOFError):
            return False
        with self.lock():
            current = self.choice()
            saved = remote_reporting._read(self.receipt_path)
            if not _can_send(_same_attempt(current, saved, identity), self._stop.is_set(), _attempt_state(saved, period)):
                return False
            atomic_write_text(self.receipt_path, json.dumps({**saved, 'attempted': True}))
        event = envelope.items[0].get_event()
        keep = {key: value for key, value in event.items() if key in {'event_id', 'timestamp', 'platform'}}
        metadata = remote_reporting.event_metadata('research')
        metadata['tags'].update(purpose='public-metadata-contributions', contribution_instance=current['instance'],
                                snapshot_id=identity['snapshot_id'], schema=str(SCHEMA))
        event.clear()
        event.update(**keep, **metadata, message='Peach public metadata contributions', level='info')
        envelope.headers = {key: value for key, value in envelope.headers.items() if key in {'event_id', 'sent_at'}}
        return True

    def _delivery(self, identity, result):
        with self.lock():
            saved = remote_reporting._read(self.receipt_path)
            outcome = _delivery_result(_same_attempt(self.choice(), saved, identity), saved, result)
            if outcome is None:
                return
            status, reason = outcome
            atomic_write_text(self.receipt_path, json.dumps({**saved, 'status': status, 'reason': reason}))

    def _can_reserve(self, current, period):
        # 每次在文件锁内重读选择与回执，迟到的采集不能覆盖关闭或新一轮任务。
        same = self.choice().get('revision') == current['revision']
        state = _attempt_state(remote_reporting._read(self.receipt_path), period)
        if module := native_stream.extension():
            return module.sharing_reserve(same, self._stop.is_set(), state)
        status, attempted, same_week = state
        return same and not self._stop.is_set() and not (same_week and (attempted or status == 'queued'))

    def attempt(self):
        current, target = self.choice(), library_sharing.target()
        if not current or not target or self._stop.is_set() or remote_reporting._disabled:
            return
        period = datetime.now(timezone.utc).strftime('%G-W%V')
        with self.lock():
            if not self._can_reserve(current, period):
                return
        identity = {'revision': current['revision'], 'snapshot_id': uuid.uuid4().hex}
        value = {**identity, 'period': period, 'attempted': False}
        try:
            snapshot = collect(self.contract, self.config)
            raw = snapshot.model_dump_json(exclude_none=True).encode()
            wire = _compressed(raw)
            value.update(raw_bytes=len(raw), compressed_bytes=len(wire), status='queued' if snapshot.claims else 'waiting-data')
        except (ValueError, OSError):
            with self.lock():
                if self._can_reserve(current, period):
                    atomic_write_text(self.receipt_path, json.dumps({**value, 'status': 'failed', 'reason': 'collection'}))
            return
        with self.lock():
            if not self._can_reserve(current, period):
                return
            atomic_write_text(self.receipt_path, json.dumps(value))
        if not snapshot.claims:
            return
        client = None
        try:
            from sentry_sdk.attachments import Attachment
            client = remote_reporting._new_client(target,
                envelope_gate=lambda envelope: self._gate(identity, envelope),
                delivery_callback=lambda result: self._delivery(identity, result))
            client.capture_event({'message': 'Peach public metadata contributions', 'level': 'info'},
                hint={'attachments': [Attachment(bytes=wire, filename=FILENAME, content_type='application/gzip')]})
            client.flush(timeout=5)
        except Exception:
            # 贡献数据与错误原文不转交技术诊断。
            self._delivery(identity, {'status': 'unknown', 'reason': 'unknown'})
        finally:
            if client is not None:
                client.close(timeout=0)
            self._delivery(identity, {'status': 'unknown', 'reason': 'unknown'})

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        def run():
            while not self._stop.is_set():
                try:
                    self.attempt()
                except Exception:
                    pass
                self._wake.wait(3600)
                self._wake.clear()
        self._thread = threading.Thread(target=run, name='PeachSeedSharing', daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=6)
