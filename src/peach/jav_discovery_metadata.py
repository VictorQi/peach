"""发现卡的可撤回资料边车与固定集合、有硬预算的匿名补齐任务。"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import OrderedDict
from datetime import datetime
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

from . import native_stream
from .catalog_rules import normalise_code_key, same_release_code
from .fsutil import atomic_write_text
from .javdb_public import (PUBLIC_API, PublicBudgetExceeded, PublicRequestBudget, PublicSourceUnavailable,
                          public_cache_scope, cache_checked_at, cache_failure, work_hold)
from .jav_cache import held, hold_until
from .javdb_identity import RULE
from .jobs import BackgroundJob
from .metadata import relay_args
from .release_codes import content_matches

MAX_ITEMS = 100
#: 资料边车不限条数，只防文件失控；超出时先丢最早的记录。
MAX_FILE_BYTES = 64 * 1024 * 1024
FIELDS = ("id", "number", "title", "origin_title", "release_date", "maker_name", "series_name", "duration", "score", "tags", "actors", "javdb_rule",
          "fallback_source")
#: JavDB 没答上时有码作品依次改问的官方目录：DMM 与它的镜像 r18.dev。给标题、发行日、厂牌、系列、时长、类别与演员，
#: 没有评分；这份资料一天后重新排进待补，再问 JavDB。
OFFICIAL_FALLBACK = ("dmm", "r18dev")
FALLBACK_RETRY_SECONDS = 86400


def official_movie(secrets_root, code: str) -> dict | None:
    """JavDB 作品资料的退路：有码作品问 DMM、r18.dev，拼成同样的字段；都没有或不是有码作品交 None。"""
    from .library_processing import LibraryMetadataProvider, SourceBudget
    from .metadata_routes import classify
    if classify(code) != "censored":
        return None
    batch = PUBLIC_API.request_context.get()
    if batch is None:
        provider = LibraryMetadataProvider(secrets_root)
    else:
        # 单个来源的默认整趟预算不能用于一次回退。剩余时间也包括站内第二次请求。
        remaining = batch.remaining_seconds()
        batch.check()
        budget = SourceBudget(requests=batch.max_requests - batch.requests, bytes=batch.max_bytes - batch.bytes,
                              seconds=remaining)
        provider = LibraryMetadataProvider(secrets_root, budget=budget)
    try:
        for source in OFFICIAL_FALLBACK:
            if batch is not None and provider.budget_spent():
                break
            try:
                seconds = min(30, batch.remaining_seconds()) if batch is not None else 30
                if seconds <= 0:
                    break
                payload = provider.query(code, source, deadline=time.monotonic() + seconds)
            except Exception:  # noqa: BLE001 - 这一站没答上就问下一站
                continue
            movie = movie_from_payload(code, payload, source)
            if movie:
                return movie
    finally:
        try:
            if batch is not None:
                requests, size = provider.source_usage()
                batch.requests += requests
                batch.bytes += size
        finally:
            provider.close()
    return None


def _official_identity(code, payload):
    """发行号与商品号各自核对。没有附带编号的旧投影仍可读取。"""
    raw = payload.get('raw') if isinstance(payload.get('raw'), dict) else {}
    declared = [payload[key] for key in ('id', 'number', 'maker_code', 'dvd_id') if key in payload]
    declared.extend(raw[key] for key in ('makerContentId', 'dvd_id') if key in raw and raw[key] not in ('', None))
    products = [part['content_id'] for part in (payload, raw) if 'content_id' in part]
    if any(not isinstance(number, str) or not number.strip() for number in declared):
        return False
    if products:
        if any(not isinstance(product, str) or product != products[0] for product in products):
            return False
        return all(content_matches(code, products[0], number) for number in declared or [None])
    return all(same_release_code(code, number) for number in declared)


def movie_from_payload(code: str, payload: dict, source: str) -> dict | None:
    """官方目录快照换成 JavDB 作品资料的字段名；演员都是女优（DMM 只列女优）。"""
    if not isinstance(payload, dict) or not payload.get("title") or not _official_identity(code, payload):
        return None
    actors = [{"name": str(row.get("japanese_name") or row.get("name") or ""), "gender": "female",
               **({"dmm_id": str(row["dmm_id"])} if row.get("dmm_id") else {})}
              for row in payload.get("actresses") or [] if isinstance(row, dict)]
    movie = {"number": normalise_code_key(code), "title": payload["title"],
             "release_date": payload.get("release_date") or "", "maker_name": payload.get("maker") or "",
             "series_name": payload.get("series") or "", "duration": payload.get("runtime"),
             "tags": [str(tag) for tag in payload.get("genres") or [] if tag],
             "actors": [actor for actor in actors if actor["name"]], "fallback_source": source}
    return movie


def actor_record(actor):
    from .javdb_public import public_image_url
    record = {key: actor[key] for key in ('id', 'name', 'gender') if key in actor}
    address = str(actor.get('avatar_url') or actor.get('avatar_image') or '')
    record['has_avatar'] = public_image_url(address)
    if record['has_avatar'] and not urlsplit(address).query and not urlsplit(address).fragment:
        record['avatar_image'] = address
    return record


def source_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def verified_movie(code, movie):
    if not isinstance(movie, dict):
        return False
    number = movie.get('number')
    return 'number' not in movie or (isinstance(number, str) and len(number) <= 512
                                     and same_release_code(code, number))


def _batch_codes(codes):
    """只归一化到凑齐本轮所需的不同番号为止，限制一次跨语言调用的大小。"""
    keys = (normalise_code_key(code) for code in codes if isinstance(code, str) and code.strip())
    module = native_stream.extension()
    selected = []
    while len(selected) < MAX_ITEMS and (batch := list(islice(keys, MAX_ITEMS))):
        if module is not None:
            selected = module.discovery_codes(selected + batch, MAX_ITEMS)
        else:
            selected = list(dict.fromkeys(key for key in selected + batch if key))[:MAX_ITEMS]
    return selected


def active_job(snapshot, requested=None):
    if not snapshot or not isinstance(snapshot.get('job_id'), str):
        return False
    if requested is not None and not isinstance(requested, str):
        return False
    if module := native_stream.extension():
        return module.discovery_active(snapshot['job_id'], str(snapshot.get('status')), requested)
    return snapshot.get('status') == 'running' and (requested is None or requested == snapshot['job_id'])


class DiscoveryMetadata:
    """缓存只承载来源资料；任务进度与控制沿用任务中心。"""

    def __init__(self, path: Path, *, api=PUBLIC_API, clock=time.time, runs=None, fallback=None):
        path = Path(path)
        self.path = path.with_name(f'{path.stem}.javdb-{RULE}{path.suffix}')
        self.api, self.clock = api, clock
        #: JavDB 没答上时按番号给出替代资料的函数（`official_movie`），没有就只记失败。
        self.fallback = fallback
        self.lock = threading.RLock()
        self._commands = threading.Lock()
        self.job = BackgroundJob('jav-discovery-metadata', runs=runs)
        self.last_job = None
        self.records = OrderedDict()
        #: 资料记录每改一次加一，发现页的打分缓存据此判断要不要重算（`web_jav_discovery._ranked`）。
        self.revision = 0
        self._load()
        self.job_path = self.path.with_suffix('.job.json')
        try:
            saved = json.loads(self.job_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict) or saved.get('javdb_rule') != RULE:
            saved = {}
        if saved and not isinstance(saved.get('job_id'), str):
            saved = {}
        if saved.get('status') == 'running' and runs is None:
            self.ensure(saved.get('codes') or [], _resume=saved)
        elif saved.get('job_id'):
            self.last_job = saved

    def _save_job(self):
        with self.lock:
            state = self.job.snapshot()
            if state:
                atomic_write_text(self.job_path, json.dumps({**state, 'javdb_rule': RULE}, ensure_ascii=False))

    def _load(self):
        try:
            if self.path.stat().st_size > MAX_FILE_BYTES:
                return
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            rows = payload.get("records", {}) if payload.get("version") == RULE else {}
            if isinstance(rows, dict):
                for code, record in rows.items():
                    if not isinstance(record, dict) or len(code) > 512:
                        continue
                    retry = record.get('retry_after', 0)
                    if type(retry) not in (int, float) or not 0 <= retry < 2**53:
                        continue
                    if verified_movie(code, record.get("movie", {})):
                        self.records[normalise_code_key(code)] = record
        except (OSError, ValueError, TypeError, AttributeError):
            return

    def _save(self, code, record):
        """写入完整快照后再发布。新记录本身太大时保留原文件及原有历史。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        pending = self.records.copy()
        pending[code] = record
        pending.move_to_end(code)
        encoded = json.dumps({"version": RULE, "records": pending}, ensure_ascii=False)
        size = len(encoded.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            while size > MAX_FILE_BYTES and len(pending) > 1:
                key, old = pending.popitem(last=False)
                # 单个条目的花括号与集合中的逗号加空格均为两个字节。
                size -= len(json.dumps({key: old}, ensure_ascii=False).encode('utf-8'))
            if size > MAX_FILE_BYTES:
                raise PublicSourceUnavailable('errors.javdbPublic.unrecognizedFormat')
            encoded = json.dumps({"version": RULE, "records": pending}, ensure_ascii=False)
        atomic_write_text(self.path, encoded)
        self.records = pending
        self.revision += 1

    def remember(self, code, movie=None, *, error="", checked_at=None):
        code = normalise_code_key(code)
        if movie is not None and not verified_movie(code, movie):
            raise PublicSourceUnavailable('errors.javdbPublic.identityMismatch')
        with self.lock:
            previous = self.records.get(code, {})
            projected = {key: movie[key] for key in FIELDS if key in movie} if movie else previous.get("movie", {})
            # 头像仅保存公开静态地址；带签名参数的图片与播放地址不进入资料边车。
            if movie and "actors" in projected:
                projected["actors"] = [actor_record(actor)
                                       for actor in movie.get("actors") or [] if isinstance(actor, dict)][:100]
            stand_in = bool(movie and movie.get("fallback_source"))
            if stand_in:
                # 退路资料不算 JavDB 答过：取得时刻不前移，一天后照常再问 JavDB。
                hold = {}
            elif movie:
                today = datetime.fromtimestamp(self.clock()).date()
                hold = work_hold('movie:' + code, movie, movie.get('release_date'), today)
            else:
                hold = {key: previous[key] for key in ('durable', 'until') if key in previous}
            record = {"movie": projected,
                      "checked_at": previous.get('checked_at', 0) if error or stand_in else
                      self.clock() if checked_at is None else checked_at,
                      "retry_after": self.clock() + 900 if error else
                      self.clock() + FALLBACK_RETRY_SECONDS if stand_in else 0, "error": error, **hold}
            self._save(code, record)

    def peek(self, code):
        with self.lock:
            record = self.records.get(normalise_code_key(code), {})
            movie = dict(record.get("movie", {}))
            fields = {"tags": ("ready" if movie["tags"] else "empty") if isinstance(movie.get("tags"), list) else "unavailable",
                      "source_score": "ready" if source_number(movie.get("score")) is not None else "unavailable",
                      "duration": "ready" if source_number(movie.get("duration")) is not None else "unavailable"}
            complete = 'unavailable' not in fields.values()
            fresh = bool(movie) and self._fresh(record, 0)
            if module := native_stream.extension():
                state = module.discovery_state(bool(movie), complete, fresh, bool(record.get("error")))
            elif record.get("error"):
                state = "stale" if movie else "unavailable"
            elif movie:
                state = "stale" if not fresh else "ready" if complete else "partial"
            else:
                state = "pending"
            return movie, {"metadata_state": state, "metadata_fields": fields,
                           "metadata_message": record.get("error", ""), "metadata_checked_at": record.get("checked_at")}

    def _fresh(self, record, missing):
        """发行后取齐的资料固定，发行前取齐的留到发行日，其余按发行日期缓存规则过期。"""
        return held(record.get('checked_at', missing), record.get('movie', {}).get('release_date'), self.clock(),
                    durable=record.get('durable') is True, until=hold_until(record.get('until')))

    def _pending_codes(self, codes, successful, refresh):
        """排除本批成功项、冷却项与仍新鲜的缓存。"""
        with self.lock:
            if module := native_stream.extension():
                records = [self.records.get(code, {}) for code in codes]
                rows = [(code in successful, record.get('retry_after', 0),
                         not refresh and self._fresh(record, -1))
                        for code, record in zip(codes, records)]
                return [codes[i] for i in module.discovery_pending(rows, self.clock(), refresh)]
            return [code for code in codes if code not in successful
                    and self.records.get(code, {}).get('retry_after', 0) <= self.clock()
                    and (refresh or not self._fresh(self.records.get(code, {}), -1))]

    def ensure(self, codes, *, refresh=False, job_id=None, _resume=None):
        with self._commands:
            return self._ensure(codes, refresh, job_id, _resume)

    def _ensure(self, codes, refresh, job_id, _resume):
        snapshot = None if _resume else self.job.snapshot() or self.last_job
        if job_id and not _resume and (not snapshot or snapshot.get('job_id') != job_id):
            return snapshot
        if _resume:
            refresh = bool(_resume.get('refresh'))
        successful = set((_resume or {}).get('completed_codes') or [])
        attempted = set((_resume or {}).get('attempted_codes') or [])
        failures = set((_resume or {}).get('failed_codes') or [])
        # 同一页的轮询只观察固定集合，完成后不会自行领下一批。
        if snapshot and (snapshot["status"] == "running" or
                         (not refresh and snapshot.get('status') != 'complete')):
            return snapshot
        if snapshot and not refresh:
            codes = snapshot['codes']
        codes = _batch_codes(codes)
        pending = self._pending_codes(codes, successful, refresh)
        if snapshot and not pending:
            return snapshot
        budget = PublicRequestBudget()
        budget.requests = (_resume or {}).get('requests', 0)
        budget.bytes = (_resume or {}).get('bytes', 0)
        previous_elapsed = (_resume or {}).get('active_seconds', 0)
        budget.max_seconds = max(0, budget.max_seconds - previous_elapsed)
        started = time.monotonic()
        initial = {"total": len(codes), "completed": (_resume or {}).get('completed', len(codes) - len(pending)),
                   "failed": len(failures), 'refresh': refresh,
                   'completed_codes': sorted(successful), 'attempted_codes': sorted(attempted),
                   'failed_codes': sorted(failures), 'active_seconds': previous_elapsed,
                   'started_at': (_resume or {}).get('started_at', self.clock()),
                   "requests": budget.requests, "bytes": budget.bytes, "stop_reason": "", "codes": codes,
                   "budget": {"max_items": MAX_ITEMS, "max_requests": budget.max_requests,
                              "max_bytes": budget.max_bytes, "max_seconds": budget.max_seconds}}

        def work(current_id):
            self._run_batch(current_id, initial=initial, pending=pending, refresh=refresh, budget=budget,
                previous_elapsed=previous_elapsed, started=started, successful=successful,
                attempted=attempted, failures=failures)

        from .job_recovery import current_job_id
        token = current_job_id.set(_resume.get('job_id')) if _resume else None
        try:
            result = self.job.start(work, initial=initial, restart=bool(snapshot),
                                    recovery={'codes': codes, 'refresh': refresh})
            self._save_job()
            return result
        finally:
            if token is not None:
                current_job_id.reset(token)

    def _run_batch(self, current_id, *, initial, pending, refresh, budget, previous_elapsed, started,
                   successful, attempted, failures):
        from .task_control import CURRENT
        control = CURRENT.get()
        def elapsed():
            return previous_elapsed + time.monotonic() - started - (control.paused_seconds if control is not None else 0.0)
        completed = initial['completed']
        stop_reason = ""
        with public_cache_scope(self.path.parent / 'jav-public'), self.api.request_budget(budget):
            for code in pending:
                if not active_job(self.job.snapshot(), current_id):
                    return
                with self.lock:
                    prior = self.records.get(code)
                try:
                    budget.check()
                    movie = self.api.movie(code, refresh=True) if refresh else self.api.movie(code)
                    if failure := cache_failure('movie:' + code):
                        raise PublicSourceUnavailable(*relay_args(failure))
                    self._record_result(current_id, code, prior, movie,
                                        checked_at=cache_checked_at('movie:' + code, exact=True))
                    successful.add(code)
                    failures.discard(code)
                except PublicBudgetExceeded:
                    stop_reason = budget.stop_reason
                    break
                except PublicSourceUnavailable as error:
                    try:
                        stand_in = self._fallback(current_id, code, budget)
                    except PublicBudgetExceeded:
                        stop_reason = budget.stop_reason
                        break
                    if stand_in and verified_movie(code, stand_in):
                        # JavDB 冷却时这一问不发请求，批次照样往下走，后面几部也改问官方目录。
                        self._record_result(current_id, code, prior, stand_in)
                        successful.add(code)
                        failures.discard(code)
                    else:
                        self._record_result(current_id, code, prior, error=str(error))
                        failures.add(code)
                        if self.api.paused_until > self.api.clock():
                            stop_reason = "source_cooldown"
                if code not in attempted:
                    completed += 1
                    attempted.add(code)
                if not self.job.checkpoint(current_id, completed=completed, failed=len(failures),
                        completed_codes=sorted(successful), attempted_codes=sorted(attempted), failed_codes=sorted(failures),
                        active_seconds=elapsed(),
                        requests=budget.requests, bytes=budget.bytes, batch=(completed + 9) // 10):
                    return
                self._save_job()
                if stop_reason:
                    break
        self.job.update(current_id, status="stopped" if stop_reason else "complete", stop_reason=stop_reason,
                        completed=completed, failed=len(failures), requests=budget.requests, bytes=budget.bytes,
                        active_seconds=elapsed())
        self._save_job()

    def _fallback(self, job_id, code, budget):
        if self.fallback is None or not active_job(self.job.snapshot(), job_id):
            return None
        budget.check()
        movie = self.fallback(code)
        if not movie:
            budget.check()
        return movie

    def _record_result(self, job_id, code, prior, movie=None, **options):
        """已发出的请求可以完成。若换了任务或期间已有新记录，保留后来取得的资料。"""
        with self.lock:
            live = self.job.snapshot()
            if live and live.get('job_id') != job_id:
                return
            if self.records.get(code) is prior:
                self.remember(code, movie, **options)

    def current(self):
        """当前或上一轮读取的快照；只读，不起任务。"""
        return self.job.snapshot() or self.last_job

    def stop(self):
        self._save_job()
        self.job.stop()

    def cancel(self, job_id=None):
        with self._commands:
            return self._cancel(job_id)

    def _cancel(self, job_id):
        snapshot = self.job.snapshot() or self.last_job
        if not active_job(snapshot, job_id):
            return snapshot
        self.job.stop(resume=False)
        live = self.job.snapshot() or snapshot
        snapshot.update(status='cancelled' if live.get('status') == 'cancelled' else 'cancelling',
                        stop_reason='cancelled')
        self.last_job = snapshot
        with self.lock:
            atomic_write_text(self.job_path, json.dumps({**snapshot, 'javdb_rule': RULE}, ensure_ascii=False))
        return snapshot


def discovery_metadata(contract):
    with contract.cache_lock:
        if not hasattr(contract, "jav_discovery_metadata"):
            from functools import partial
            contract.jav_discovery_metadata = DiscoveryMetadata(
                contract.cover_root.parent / 'jav-discovery-metadata.json', runs=contract.task_runs,
                fallback=partial(official_movie, contract.follow_secrets_root))
        return contract.jav_discovery_metadata
