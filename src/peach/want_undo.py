"""本机想要清单的撤销回执。清单版本由原有触发器维护，回执只在当前应用实例有效。"""
from collections import deque
import hashlib
import json
import threading

from . import wants
from .user_messages import UserValueError


def _fingerprint(rows: list[dict]) -> bytes:
    # 原页面原样交回 previous，字段顺序不影响比对。历史不保留影片资料。
    encoded = json.dumps(rows, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('ascii')).digest()


def _revision(db) -> int:
    return int(db.execute("SELECT n FROM ledger_revision WHERE tbl='want_item'").fetchone()[0])


def _matches(rows, expected) -> bool:
    # 原客户端只传 ids。新版页面同时带上用户选中时的作品身份，防止删除已复用的行号。
    if expected is None:
        return True
    if not isinstance(expected, list) or len(expected) != len(rows):
        return False
    actual = {r['id']: r for r in rows}
    for item in expected:
        if not isinstance(item, dict) or type(item.get('id')) is not int or 'code' not in item:
            return False
        row = actual.pop(item['id'], None)
        if row is None or item['code'] not in (row['code'], row['code_key']):
            return False
        if item['code'] is None and 'follow_item_id' not in item:
            return False
        if any(key in item and item[key] != row[key] for key in ('follow_item_id', 'created_at')):
            return False
    return not actual


class WantHistory:
    def __init__(self):
        self._lock = threading.Lock()
        self._history: deque[tuple[bytes, bool]] = deque(maxlen=10)
        self._version: tuple[int, int] | None = None

    def change(self, database, ids: list[int], *, reset: bool, expected=None) -> list[dict]:
        with self._lock:
            with database.write_transaction() as db:
                db.execute('BEGIN IMMEDIATE')
                generation = database.restore_generation
                current = generation, _revision(db)
                rows = wants.snapshot(db, ids)
                if len(rows) != len(ids) or not _matches(rows, expected):
                    raise UserValueError('api.entityBatch.selectionChanged')
                if reset:
                    rows = [r for r in rows if r['state'] != wants.ACQUIRED]
                if not rows:
                    return []
                apply = wants.reset_search if reset else wants.remove
                if apply(db, ids) != len(rows):
                    raise UserValueError('api.entityBatch.selectionChanged')
                version = _revision(db)
                # 连续重置同一条目时，更新时刻和旧值都可能完全相同。
                rows[0]['_revision'] = version
                receipt = _fingerprint(rows)
            if current != self._version:
                self._history.clear()
            self._history.append((receipt, reset))
            self._version = generation, version
            return rows

    def restore(self, database, rows: list[dict]) -> int:
        if not isinstance(rows, list) or not 0 < len(rows) <= 1000 or not all(isinstance(r, dict) for r in rows):
            raise UserValueError('api.entityBatch.selectionInvalid')
        digest = _fingerprint(rows)
        with self._lock:
            if not self._history or self._history[-1][0] != digest:
                raise UserValueError('api.entityBatch.selectionChanged')
            with database.write_transaction() as db:
                db.execute('BEGIN IMMEDIATE')
                generation = database.restore_generation
                if self._version != (generation, _revision(db)):
                    raise UserValueError('api.entityBatch.selectionChanged')
                changed = wants.restore_rows(db, rows, reset=self._history[-1][1])
                version = _revision(db)
            self._history.pop()
            self._version = generation, version
            return changed
