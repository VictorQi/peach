"""番号发现源的读写契约：订阅管理、拉取、未入库新作的列表与已读/忽略（ADR-0042）。

这里是 Feed 唯一会向站点发请求的地方。HTTP 走 `scraping_access.SourceTransport`
（按来源的凭据、代理与冷却）套 `HostLimitedTransport`（按主机的间隔），
和刮削链同一套预算——Feed 是后台跑的，不因此另开一套限流。
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import PureWindowsPath
from urllib.parse import quote

from httpx import TransportError
from itsdangerous import BadData, URLSafeTimedSerializer

from . import (
    avatar_followup, entities, entry_links, feed_followup, feeds, interface_text, javdb,
    performer_alias_followup as alias, performer_profile_followup, wants, web_catalog,
    native_stream, web_settings, web_wants,
)
from .catalog_rules import normalise_code_key
from .coded_text import Said, from_error
from .follow_scheduler import CHECK_WAIT_SECONDS
from .followups import Attempts, attempts_root
from .jobs import TaskRunConflict
from .http import HttpRequest, public_https_url
from .kanji import japanese_search_spelling
from .task_runs import MAX_FOLLOWUPS
from .user_messages import UserFacingError, UserInterruptedError, UserValueError

#: 一次拉取的超时与体积上限。JavDB 演员页 78 KB；2 MiB 之外的东西不是演员页，
#: 是被替换成了别的页面。
FETCH_TIMEOUT = 30.0
FETCH_MAX_BYTES = 2 * 1024 * 1024

#: 一轮里最多拉几个源。源多的时候分几轮拉完，而不是让一轮跑到限流上去。
MAX_SOURCES_PER_RUN = 20

#: 定时那几轮多久派一次存量后继：旧壳重试、补封面、缺头像的存量女优与想要作品重试
#: （ADR-0134）。定时拉取每 `feeds.TICK_MINUTES` 一跳，存量跟着每跳派一次就成了原来的十几倍；
#: 本轮新发现的番号不受它管，照旧当场派取资料。
STOCK_INTERVAL = timedelta(hours=6)

_NOT_MODIFIED = 304


def _cooling_until(contract, url: str) -> datetime | None:
    """这个地址所属的来源还在冷却就返回冷却结束的时刻（UTC），否则 None。"""
    from .scraping_access import paused_until, source_for

    source = source_for(url)
    until = paused_until(contract.follow_secrets_root, source) if source else 0.0
    return datetime.fromtimestamp(until, timezone.utc) if until else None


def _same_source(url: str, other: str) -> bool:
    """两个订阅地址是不是同一个来源的：冷却按来源记，顺延也只顺延同一来源的那几个。"""
    from .scraping_access import source_for

    return source_for(url) == source_for(other)


def _paused_by_source(error: Exception) -> bool:
    """来源冷却挡下的这一次；本趟预算耗尽（`SourceBudgetExhausted`）不算来源冷却。"""
    from .scraping_access import SourceBudgetExhausted, SourcePaused

    return isinstance(error, SourcePaused) and not isinstance(error, SourceBudgetExhausted)


def _parse_source(kind: str, body: bytes, url: str):
    """演员页受登录限制时返回可操作的原因。"""
    if kind == feeds.KIND_JAVDB_ACTOR and javdb.login_page(body.decode("utf-8", "replace")):
        raise UserValueError("api.feeds.javdbLoginRequired")
    parsed = feeds.parse(kind, body, url)
    if parsed is None:
        raise UserValueError("api.feeds.pageUnparsable")
    return parsed


def _transport(contract):
    from .jav_cover_fetch import HostLimitedTransport
    from .library_processing import SOURCE_LIMITER
    from .scraping_access import SourceTransport

    return HostLimitedTransport(
        SourceTransport(contract.follow_secrets_root, javdb_account_fallback=True), 2.0, limiter=SOURCE_LIMITER)


def fetch(transport, url: str, *, etag: str | None = None,
          last_modified: str | None = None):
    """取一次订阅地址。304 不是失败，原样交给调用方判。"""
    if not public_https_url(url):
        raise UserValueError("api.feeds.publicHttpsRequired")
    headers = {"Accept": "text/html"}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    return transport(HttpRequest("GET", url, headers), FETCH_TIMEOUT, FETCH_MAX_BYTES)


def _reason(code: str, **params) -> dict:
    """结果行上的一句失败原因：`error` 是 zh-CN 原文，`error_code` 与 `error_params` 给界面取译文。"""
    return {"error": interface_text.text(f"server:{code}", params), "error_code": code, "error_params": params}


def _failure(error: BaseException) -> dict:
    """异常写成结果行的失败原因：带 code 的连同 code 一起给，别的只给原文。"""
    if isinstance(error, UserFacingError):
        return {"error": error.message, "error_code": error.code, "error_params": dict(error.params)}
    return {"error": str(error)}


def poll_source(contract, transport, source) -> dict:
    """拉一个源并落库，返回这一轮的账。任何失败都写进源的 `last_error`。

    四条返回路径（请求失败、304、解析失败、正常）都经 `feeds.settle` 写下次时间，
    所以任何一种结局都不会让这个源卡住不再排队。
    """
    source_id = int(source["id"])
    interval = int(source["interval_minutes"])
    # `ok` 与 `added` 两个键名跟着 `follow_scheduler` 读结果的那一套写：它按
    # `ok` 数失败、按 `added` 数新增，两个调度对象共用同一段结算。
    report = {"source": source_id, "name": source["name"] or source["url"],
              "ok": True, "seen": 0, "added": 0, "without_code": 0, "error": None}
    if source["kind"] == feeds.KIND_DMM_ACTRESS:
        return _poll_dmm(contract, transport, source, report)
    try:
        response = fetch(transport, source["url"], etag=source["etag"],
                         last_modified=source["last_modified"])
    except Exception as error:  # noqa: BLE001 - 原因写到源那一行上给人看
        report.update(ok=False, **_failure(error))
        # 整站冷却挡回来的，冷却一过就重拉，不跟着间隔再等一整轮。
        retry_at = _cooling_until(contract, source["url"]) if _paused_by_source(error) else None
        if retry_at is not None:
            report["paused"] = True
        with _feed_writer(contract, source) as connection:
            feeds.settle(connection, source_id, error=from_error(error),
                         interval_minutes=interval, retry_at=retry_at)
        return report
    if response.status == _NOT_MODIFIED:
        with _feed_writer(contract, source) as connection:
            feeds.settle(connection, source_id, error=None, interval_minutes=interval)
        report["not_modified"] = True
        _backfill_solo_works(contract, transport, source, report)
        return report
    if response.status != 200:
        failure = Said("api.feeds.sourceHttpStatus", status=response.status)
        report.update(ok=False, error=str(failure), error_code=failure.code, error_params=dict(failure.params))
        with _feed_writer(contract, source) as connection:
            feeds.settle(connection, source_id, error=failure, interval_minutes=interval)
        return report
    try:
        parsed = _parse_source(source["kind"], response.body, source["url"])
    except ValueError as error:
        message = from_error(error)
        report.update(ok=False, **_failure(error))
        with _feed_writer(contract, source) as connection:
            feeds.settle(connection, source_id, error=message, interval_minutes=interval)
        return report
    headers = {key.lower(): value for key, value in (response.headers or {}).items()}
    with _feed_writer(contract, source) as connection:
        outcome = feeds.poll(connection, source, parsed)
        feeds.settle(connection, source_id, error=None,
                     etag=headers.get("etag"), last_modified=headers.get("last-modified"),
                     interval_minutes=interval, seen=outcome["seen"],
                     new=len(outcome["created"]), page_name=parsed.title)
    report.update(seen=outcome["seen"], fresh=outcome["fresh"],
                  conflicts=outcome["conflicts"], without_code=outcome["without_code"],
                  added=len(outcome["created"]),
                  codes=[code for _id, code in outcome["created"]])
    _backfill_solo_works(contract, transport, source, report)
    return report


def _poll_dmm(contract, transport, source, report: dict) -> dict:
    """拉一条 DMM 片单源（ADR-0135）：按地址里的女优编号问 GraphQL，不 GET 那个地址。

    请求走同一条 `SourceTransport` 与主机限流，包在 `holding` 里：验证页、封禁、地区限制与
    限流让 DMM 整站进冷却，刮削链之后的请求在同一关停下。任何失败都按原因写进这一行。
    """
    from .sources.base import Session, SourceFailure
    from .sources.dmm import DmmSource

    source_id = int(source["id"])
    interval = int(source["interval_minutes"])
    site = DmmSource()

    def seen_on_page(ids):
        with contract.database.read_connection() as connection:
            if not _feed_current(connection, source):
                raise _FeedChanged()
            return feeds.seen_keys(connection, source_id, ids)

    session = Session(transport)
    try:
        with site.holding(session):
            works = site.actress_works(feeds.dmm_actress_id(source["url"]), session=session,
                                       seen_on_page=seen_on_page, limit=feeds.MAX_ENTRIES)
    except _FeedChanged:
        raise
    except Exception as error:  # noqa: BLE001 - 原因写到源那一行上给人看
        message = from_error(error)
        report.update(ok=False, **{**_failure(error), "error": message},
                      reason=str(error.reason) if isinstance(error, SourceFailure) else None)
        # 和演员页同一条：整站冷却挡回来的，冷却一过就重拉（ADR-0134）。
        retry_at = _cooling_until(contract, source["url"]) if _paused_by_source(error) else None
        if retry_at is not None:
            report["paused"] = True
        with _feed_writer(contract, source) as connection:
            feeds.settle(connection, source_id, error=message, interval_minutes=interval,
                         retry_at=retry_at)
        return report
    parsed = feeds.parse_dmm_actress(works)
    hidden = web_settings.hidden_compilations(contract.database)
    with _feed_writer(contract, source) as connection:
        outcome = feeds.poll(connection, source, parsed, hidden)
        feeds.settle(connection, source_id, error=None, interval_minutes=interval,
                     seen=outcome["seen"], new=len(outcome["created"]), page_name=parsed.title)
    report.update(seen=outcome["seen"], fresh=outcome["fresh"], total=works.total,
                  pre_order=sum(work.pre_order for work in works.works),
                  conflicts=outcome["conflicts"], without_code=outcome["without_code"], compilations=outcome["compilations"],
                  added=len(outcome["created"]), codes=[code for _id, code in outcome["created"]])
    return report


#: 人物页那一行能列出的新作少于这个数，就再拉她的「單體作品」页补一批。隐退的人主页
#: 最近几十条全是合集，收起合集后那一行是空的；在役的人主页就够，不多花配额。
BACKFILL_BELOW = 12


def _backfill_solo_works(contract, transport, source, report: dict) -> None:
    """关联了人物的演员页列不满一行时，补拉「單體作品」页，用同一个源落库。

    条目身份是 `/v/<id>`，和主页同一套，已经见过的自动跳过。补拉失败不算这个源失败：
    主页那一轮已经成了，原因记在 `backfill_error` 上。
    """
    entity_id = source["entity_id"]
    if source["kind"] != feeds.KIND_JAVDB_ACTOR or not entity_id:
        return
    with contract.database.read_connection() as connection:
        if not _feed_current(connection, source):
            raise _FeedChanged()
        register_listed(contract, connection)
        listed = connection.execute(
            "SELECT count(*) FROM feed_discovery d WHERE d.ignored_at IS NULL"
            f" AND {' AND '.join(LISTED)} AND EXISTS (SELECT 1 FROM feed_discovery_entity de"
            " WHERE de.discovery_id=d.id AND de.entity_id=?)", (int(entity_id),)).fetchone()[0]
    if int(listed or 0) >= BACKFILL_BELOW:
        return
    url = feeds.solo_works_url(source["url"])
    try:
        response = fetch(transport, url)
        if response.status != 200:
            raise UserValueError("api.feeds.sourceHttpStatus", {"status": response.status})
        parsed = _parse_source(source["kind"], response.body, url)
    except Exception as error:  # noqa: BLE001 - 主页已经落库，补拉只记原因
        report["backfill_error"] = str(error)
        return
    with _feed_writer(contract, source) as connection:
        outcome = feeds.poll(connection, source, parsed)
    codes = [code for _id, code in outcome["created"]]
    report["backfilled"] = len(codes)
    report["added"] = int(report.get("added") or 0) + len(codes)
    report["codes"] = list(report.get("codes") or []) + codes


def _feed_scope(body):
    """显式请求只取指定来源。无效的选择不能变成全部或到期来源。"""
    if any(key in body and type(body[key]) is not bool for key in ('all', 'automatic', 'background')):
        raise UserValueError('api.feeds.invalidSelection')
    if 'source' in body:
        raise UserValueError('api.feeds.invalidSelection')
    if 'sources' not in body:
        if 'source_keys' in body:
            raise UserValueError('api.feeds.invalidSelection')
        return None
    values = body['sources']
    if (not isinstance(values, list) or not values or
            not all(type(n) is int and 0 < n < 2**63 for n in values)):
        raise UserValueError('api.feeds.invalidSelection')
    if 'source_keys' in body:
        keys = body['source_keys']
        if not isinstance(keys, dict) or set(keys) != {str(n) for n in values} or not all(
                isinstance(key, str) and len(key) == 64 for key in keys.values()):
            raise UserValueError('api.feeds.invalidSelection')
    return set(values)


def _feed_version(source):
    """恢复订阅任务时，还须比对开始本轮检查时的启用状态。"""
    return feeds.source_key(source, include_enabled=True)


def _check_sources(contract, body, previous):
    """恢复时取原计划和当前指定范围的交集，跳过已改动的订阅。"""
    requested = _feed_scope(body)
    if 'source_ids' in previous:
        original = previous['source_ids']
        if not isinstance(original, list) or not all(type(n) is int and 0 < n < 2**63 for n in original):
            raise UserValueError('api.feeds.invalidSelection')
        requested = set(original) if requested is None else requested.intersection(original)
    versions = previous.get('source_versions')
    if 'source_versions' in previous and not isinstance(versions, dict):
        raise UserValueError('api.feeds.invalidSelection')
    with contract.database.read_connection() as connection:
        if requested is not None:
            rows = list(connection.execute(
                "SELECT * FROM feed_source WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id LIMIT ?",
                (json.dumps(sorted(requested)), MAX_SOURCES_PER_RUN)))
        elif body.get("all"):
            rows = list(connection.execute(
                "SELECT * FROM feed_source WHERE enabled=1 ORDER BY id LIMIT ?", (MAX_SOURCES_PER_RUN,)))
        else:
            rows = feeds.due_sources(connection)[:MAX_SOURCES_PER_RUN]
    if 'source_keys' in body:
        rows = [row for row in rows if body['source_keys'].get(str(row['id'])) == feeds.source_key(row)]
    if versions is not None:
        rows = [row for row in rows if versions.get(str(row['id'])) == _feed_version(row)]
    return rows


class _FeedChanged(Exception):
    """拉取中的订阅已被删除、替换或切换状态。"""


def _feed_current(connection, source):
    return connection.execute(
        'SELECT 1 FROM feed_source WHERE id=? AND kind=? AND url=? AND entity_id IS ? AND created_at=? AND enabled=?',
        tuple(source[key] for key in ('id', 'kind', 'url', 'entity_id', 'created_at', 'enabled')),
    ).fetchone() is not None


@contextmanager
def _feed_writer(contract, source=None):
    """从核对身份起锁定这一轮写入。站点请求和后继任务在事务之外执行。"""
    with contract.database.write_transaction() as connection:
        if not connection.in_transaction:
            connection.execute("BEGIN IMMEDIATE")
        if source is not None and not _feed_current(connection, source):
            raise _FeedChanged()
        yield connection


def _feed_result(contract, transport, source):
    try:
        with contract.database.read_connection() as connection:
            if not _feed_current(connection, source):
                raise _FeedChanged()
        return poll_source(contract, transport, source)
    except _FeedChanged:
        return {'source': int(source['id']), 'name': source['name'] or source['url'],
                'ok': True, 'changed': True, 'added': 0, 'seen': 0, 'without_code': 0,
                'error': None, 'codes': []}


def _prepare_check(contract, body, job_id):
    """确定本轮来源并保存可恢复的初始进度，成功后才允许建立连接。"""
    previous = contract.feed_job.snapshot() or {}
    if 'source_ids' not in previous and _feed_scope(body) is None:
        # 订阅中的人后来刮到了 DMM 编号的，这一轮前补上她的 DMM 片单源（ADR-0135）。
        with _feed_writer(contract) as connection:
            feeds.sync_dmm_sources(connection)
    rows = _check_sources(contract, body, previous)
    versions = {str(row['id']): _feed_version(row) for row in rows}
    results = [row for row in previous.get('results') or [] if str(row['source']) in versions]
    completed = {row['source'] for row in results if row.get('ok') and not row.get('backfill_error')}
    codes = [code for row in results for code in row.get('codes') or []]
    if not contract.feed_job.checkpoint(job_id, source_ids=[int(row['id']) for row in rows],
                                        source_versions=versions, results=results, checked=len(results),
                                        total=len(rows), added=len(set(codes))):
        raise UserInterruptedError("errors.webFeeds.checkStopped")
    return rows, results, completed, codes


def _execute_check(contract, body, job_id: str) -> dict:
    rows, results, completed, codes = _prepare_check(contract, body, job_id)
    deferred, held = 0, set()
    transport = _transport(contract) if len(completed) < len(rows) else None
    try:
        for index, source in enumerate(rows):
            if int(source['id']) in completed | held:
                continue
            until = _cooling_until(contract, source["url"])
            if until is not None:
                # 只顺延同一来源的：JavDB 冷却挡不住 DMM 片单，反过来也一样（ADR-0135）。
                pending = [row for row in rows[index:] if int(row['id']) not in completed | held
                           and _same_source(row["url"], source["url"])]
                results, count = _defer_round(contract, pending, until, results)
                deferred += count
                held.update(int(row['id']) for row in pending)
                if not contract.feed_job.checkpoint(job_id, results=results, checked=len(results),
                                                    total=len(rows), added=len(set(codes))):
                    raise UserInterruptedError("errors.webFeeds.checkStopped")
                continue
            if not contract.feed_job.update(job_id, checked=len(results), total=len(rows),
                                            current=source["name"] or source["url"]):
                raise UserInterruptedError("errors.webFeeds.checkStopped")
            report = _feed_result(contract, transport, source)
            results = [row for row in results if row['source'] != report['source']]
            results.append(report)
            codes.extend(report.get("codes") or [])
            if not contract.feed_job.checkpoint(job_id, results=results, checked=len(results),
                                                total=len(rows), added=len(set(codes))):
                raise UserInterruptedError("errors.webFeeds.checkStopped")
    finally:
        close = getattr(transport, "close", None)
        if close:
            close()
    contract.cache_bust()
    codes = list(dict.fromkeys(codes))
    planned, stock = _plan_followups(contract, codes, automatic=bool(body.get("automatic")), selected="sources" in body)
    return {"ok": True, "checked": len(results), "total": len(rows), "results": results,
            "added": len(codes), "deferred": deferred, "stock": stock,
            # 后继由结果声明，调度端统一派（ADR-0040）：这里只把清单交出去。
            "followups": [dict(key=item.key, task_key=item.task_key, label=item.label)
                          for item in planned]}


def _plan_followups(contract, codes: list[str], *, automatic: bool, selected: bool = False) -> tuple[list, bool]:
    """这一轮拉完要派的后继，以及这一轮有没有带上存量。

    取资料：新发现的先排，没取到资料的旧壳留着保底名额，同一批一条后继。不在这一批里的缺封面
    壳另成一批补封面，还没轮到取资料的也在内。定时那一轮只带到了重试时间的，手动点的那一轮全带；已在队里的番号都不再带。
    存量部分（旧壳、封面、头像）定时那几轮隔 `STOCK_INTERVAL` 才派一次，新番号每轮都派。
    """
    busy = feed_followup.in_flight(contract.task_runs)
    fresh = [code for code in dict.fromkeys(codes) if normalise_code_key(code) not in busy]
    # 点名拉取只取本次新发现的资料，不顺带检查其他人、补旧封面或启动想要清单。
    if selected or (automatic and not _stock_due(contract)):
        return feed_followup.plan(fresh[:feed_followup.MAX_BATCH]), False
    retry_after = feed_followup.RETRY_AFTER if automatic else timedelta(0)
    hidden = web_settings.hidden_compilations(contract.database)
    with contract.database.read_connection() as connection:
        batch = feed_followup.scrape_batch(
            connection, fresh, exclude=[*codes, *busy], retry_after=retry_after, hidden=hidden,
            cover_root=contract.cover_root)
        covers = feed_followup.cover_backlog(
            connection, contract.cover_root, exclude=[*codes, *batch, *busy],
            retry_after=retry_after, hidden=hidden)
        planned = feed_followup.plan(batch) + feed_followup.plan_covers(covers)
        # 余下的名额给缺头像的存量女优（ADR-0097）。资料处理收尾也派这一份，但没有新片
        # 入库的日子它一轮都不跑，存量就一直停在原地；定时拉取每天都跑。
        planned += avatar_followup.stock(
            connection, contract.avatar_root, Attempts(attempts_root(contract.candidate_root)),
            limit=MAX_FOLLOWUPS - len(planned))
    contract.feed_stock_planned_at = time.monotonic()
    return planned, True


def _defer_round(contract, pending, until: datetime, results: list) -> tuple[list, int]:
    """来源在冷却：这一轮剩下的源都顺延到冷却结束，整轮只记一条失败（ADR-0134）。

    冷却是整个来源的状态，不是哪个订阅的毛病；每个源各记一条「正在冷却」只会把真正的
    原因淹掉。本轮撞上 403 的那一行已经写了原因，就在它后面补一句顺延了几个；本轮一开始
    来源就在冷却（别的任务撞出来的），就用第一个源那一行说明，它的上次结论不改。
    """
    with _feed_writer(contract) as connection:
        pending = [row for row in pending if _feed_current(connection, row)]
        for row in pending:
            feeds.defer(connection, int(row["id"]), until)
    if not pending:
        return results, 0
    results = list(results)
    trigger = next((row for row in reversed(results) if row.get("paused")), None)
    rest = len(pending)
    if trigger is None:
        from .scraping_access import SOURCES, source_for
        first = pending[0]
        label = SOURCES.get(source_for(first["url"]) or "", {}).get("label")
        trigger = {"source": int(first["id"]), "name": first["name"] or first["url"],
                   "ok": False, "seen": 0, "added": 0, "without_code": 0, "paused": True,
                   **(_reason("labels.webFeeds.sourceCooling", source=label) if label
                      else _reason("labels.webFeeds.cooling"))}
        results.append(trigger)
        rest -= 1
    if rest:
        # 顺延了几个另成一句：前面的原因可能是别处的报错，两句各带各的 code。`error` 仍是连起来的原文，
        # 读 `error_code` 的界面要把 `deferred_note` 接在后面。
        note = _reason("labels.webFeeds.deferredRest", count=rest)
        trigger.update(deferred_note=note["error"], deferred_note_code=note["error_code"],
                       deferred_note_params=note["error_params"])
        trigger["error"] = f"{trigger['error']}{interface_text.text('server:outcome.semicolon')}{note['error']}"
    return results, len(pending)


def _stock_due(contract) -> bool:
    """定时这一轮该不该派存量后继：本进程里还没派过，或上次派过已经满 `STOCK_INTERVAL`。"""
    last = getattr(contract, "feed_stock_planned_at", None)
    return last is None or time.monotonic() - last >= STOCK_INTERVAL.total_seconds()


def w_feed_check(contract, body) -> dict:
    """拉一轮订阅。不带参数只拉到期的源，`all` 拉全部启用的源。

    定时那一跳没有到期的源就什么也不起：每半小时一跳（`feeds.TICK_MINUTES`），任务中心
    不该每半小时多一行空跑。定时那一跳也顺带给「想要」查资源：有到期的才起一轮，与订阅源到没到期无关。
    """
    selected = _feed_scope(body)
    if selected is None and body.get("automatic") and not body.get("background"):
        # 续跑的那一次带 `background`，跑在订阅源任务的恢复上下文里，不顺带起别的任务。
        web_wants.start_search(contract)
    if body.get("automatic") and "sources" not in body and not body.get("all"):
        with contract.database.read_connection() as connection:
            if not feeds.due_sources(connection):
                return {"ok": True, "idle": True, "checked": 0, "total": 0, "results": []}
    finished = threading.Event()
    request_id = uuid.uuid4().hex

    def work(job_id):
        try:
            result = _execute_check(contract, body, job_id)
            contract.feed_job.update(job_id, **result, status="complete",
                                     current=None, completed_at=time.time())
            # 「想要」里取不到资料或封面的，跟着派存量的那几轮再试（隔 `web_wants.RETRY_AFTER`）。
            if result["stock"]:
                web_wants.start_scrape(contract, trigger="scheduled" if body.get("automatic") else "manual")
        finally:
            finished.set()

    started = contract.feed_job.start(
        work, restart=True,
        trigger="scheduled" if body.get("automatic") else "manual",
        recovery={**{key: body[key] for key in (
            'sources', 'source_keys', 'all', 'automatic') if key in body}, 'background': True},
        initial={"ok": True, "checked": 0, "total": 0, "results": [], "added": 0,
                 "request_id": request_id, "current": None})
    if body.get("background") or started.get('waiting_for_update'):
        return started
    if started["request_id"] != request_id:
        return {"ok": False, "busy": True, "checked": 0, "results": []}
    # 到期还没跑完（多半在任务中心被暂停了）就先回现状，`status` 仍是 running；见 `CHECK_WAIT_SECONDS`。
    finished.wait(CHECK_WAIT_SECONDS)
    return contract.feed_job.snapshot() or started


def q_feed_check(contract, args) -> dict:
    return contract.feed_job.snapshot() or {"status": "idle"}


def q_feed_schedule(contract, _args) -> dict:
    """订阅源定时拉取的档位与上次运行状态，形状与 `/api/follow/schedule` 相同。"""
    scheduler = contract.feed_scheduler
    if scheduler is None:
        return {"ok": True, "available": False, "enabled": False,
                "interval_minutes": feeds.DEFAULT_INTERVAL_MINUTES, "running": False, "next_run_at": None}
    return scheduler.status()


def w_feed_schedule(contract, body) -> dict:
    """订阅源定时拉取的开关与每个源的间隔，校验与关注那一份同一套（15 分钟到一周）。"""
    scheduler = contract.feed_scheduler
    if scheduler is None:
        raise UserValueError("api.feeds.scheduleDisabled")
    return scheduler.update(**{key: body[key] for key in ('enabled', 'interval_minutes') if key in body})


def w_feed_schedule_run(contract, _body) -> dict:
    """让订阅源定时拉取立刻跑一轮，结果照常记进调度状态。"""
    scheduler = contract.feed_scheduler
    if scheduler is None:
        raise UserValueError("api.feeds.scheduleDisabled")
    return scheduler.run_now()


def q_feeds(contract, args) -> dict:
    """设置页「订阅源」小节的首屏。"""
    with contract.database.read_connection() as connection:
        register_listed(contract, connection)
        rows = feeds.sources(connection)
        # 表里名字前面那个圆框：有图走 `/entity-image`，判据与取景都取自身份引用那一份。
        for row in rows:
            ref = web_catalog.entity_ref(contract, "performer", row["entity_id"], row["name"])
            row["has_image"] = ref["has_image"]
            row["image_version"] = ref.get("image_version", "")
            row["avatar_focus"] = ref.get("avatar_focus")
        pending = connection.execute(
            "SELECT count(*) FROM feed_discovery d WHERE d.ignored_at IS NULL"
            f" AND d.read_at IS NULL AND {' AND '.join(LISTED)}").fetchone()[0]
    return {"ok": True, "sources": rows, "unread": int(pending or 0)}


def w_feed_source(contract, body) -> dict:
    """订阅的移除与开关、人物页的「订阅新作」，以及按搜索结果选页订阅。

    这里不收页面送来的地址：地址由服务端按这位的 JavDB 身份现拼，按名字订时页面送的也只是
    她在站上的演员 ID（ADR-0047、ADR-0083、ADR-0175）。
    """
    action = str(body.get("action") or "")
    if action in ("remove", "enabled"):
        source_id = body.get("id")
        enabled = body.get("enabled") if action == 'enabled' else None
        if type(source_id) is not int or not 0 < source_id < 2**63:
            raise ValueError("id must be a positive integer feed source id")
        if action == 'enabled' and not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        guard = None
        if 'source_key' in body or 'expected' in body:
            key, before = body.get("source_key"), body.get("expected")
            if not isinstance(key, str) or len(key) != 64 or not isinstance(before, bool):
                raise UserValueError("api.feeds.selectionChanged", status_code=409)
            guard = (key, before)
        with _feed_writer(contract) as connection:
            feeds.change_source(connection, source_id, enabled, guard)
        contract.cache_bust()
        if action == 'remove':
            return {"ok": True, "removed": source_id}
        return {"ok": True, "source": source_id, "enabled": enabled}
    if action == "follow":
        return _follow_entity(contract, body)
    if action == "follow-name":
        return _follow_by_name(contract, body)
    if action == "follow-pages":
        return _follow_by_name(contract, body, selected_only=True)
    raise ValueError(f"unknown feed source action: {action}")


def subscribe_performer(connection, entity_id: int, canonical_name: str) -> list[int]:
    """这位的每个 JavDB 演员页与 DMM 片单各订一条，返回源 id。地址按账本里她的编号现拼。"""
    pages = _performer_feed_pages(connection, entity_id, canonical_name)
    if not pages:
        raise UserValueError("api.feeds.noSourceIds")
    feeds.set_manual_pages(connection, entity_id, False)
    return feeds.follow_entity(connection, entity_id, pages)


def _performer_feed_pages(connection, entity_id: int, name: str) -> list[str]:
    refs = [dict(ref) for ref in connection.execute(
        "SELECT provider,external_kind,external_id,metadata_json FROM entity_external_ref"
        " WHERE entity_id=?", (int(entity_id),))]
    return [*entry_links.javdb_actor_pages(name, refs), *feeds.dmm_actress_pages(connection, entity_id)]


def fetch_new_sources(contract, ids: list[int]) -> None:
    """新订的当场在后台拉：订的人要的是马上看到她有哪些新作，不是等下一轮到期扫描。

    已有一轮在跑时就交给那一轮之后的到期扫描——新源 `next_fetch_at` 为空，下一轮一定带上它。
    """
    contract.cache_bust()
    if ids:
        try:
            w_feed_check(contract, {"sources": ids, "background": True})
        except TaskRunConflict:
            pass


def _follow_entity(contract, body) -> dict:
    """人物页「订阅新作」开关。地址按这位的 JavDB 演员页现拼，不收页面传来的地址。"""
    entity_id, enabled = body.get("entity_id"), body.get("enabled")
    if type(entity_id) is not int or not 0 < entity_id < 2**63 or not isinstance(enabled, bool):
        raise ValueError("entity_id must be an integer and enabled must be a boolean")
    with _feed_writer(contract) as connection:
        entity_id = entities.resolve_entity_id(connection, entity_id) or entity_id
        row = connection.execute(
            "SELECT canonical_name FROM entity WHERE id=? AND kind='performer'",
            (entity_id,)).fetchone()
        if row is None:
            raise UserValueError("api.feeds.performerMissing")
        if not enabled:
            feeds.unfollow_entity(connection, entity_id)
            ids: list[int] = []
        else:
            ids = subscribe_performer(connection, entity_id, row["canonical_name"])
    fetch_new_sources(contract, ids)
    return {"ok": True, "entity_id": entity_id, "following": enabled, "sources": ids}


#: 订阅源页签按名字订的那条路写下的来源：新建的实体与绑上的演员 id 都记这一个，
#: 回溯「这位是谁登记的」时一眼看得出是用户当场点选的，不是自动后继猜的。
FOLLOW_SOURCE = "user:feed-follow"

#: JavDB 演员 id 的写法。页面送来的 id 只认这一种，拼出的地址才一定还在演员页那一档。
ACTOR_ID = re.compile(r"^[A-Za-z0-9]{1,16}$")

#: 搜索页的超时。它比演员页小，体积上限沿用演员页那一档。
LOOKUP_TIMEOUT = 20.0
_DMM_SELECTION = URLSafeTimedSerializer(secrets.token_urlsafe(32), salt="peach-dmm-feed-lookup")
_DMM_SELECTION_AGE = 30 * 60


def _lookup_spellings(name, known, cards):
    """只向 DMM 补充已绑定的姓名，或 JavDB 唯一对应人物的别名。"""
    terms = [name, japanese_search_spelling(name)]
    if known is not None:
        terms.extend(written for source in known["sources"] if source["provider"] == "dmm" for written in source["names"])
    terms.extend(written for card in cards for written in card["names"])
    return list(dict.fromkeys(terms))


def _lookup_portraits(cards, held):
    """跨站复用照片前，先确认两个来源都只指向同一个账本人物。"""
    portraits = {}
    for card in cards:
        owners = held.get(('javdb', card['id']), {})
        if len(owners) == 1 and card.get("avatar_url"):
            portraits.setdefault(next(iter(owners)), card["avatar_url"])
    return portraits


def q_feed_lookup(contract, args) -> dict:
    """按艺名查 JavDB、DMM 和账本中的订阅页，保留各来源的失败原因。"""
    name = entities.canonicalize_entity_name("performer", str(args.get("q") or ""))
    if not name:
        raise UserValueError("api.feeds.nameRequired")
    url = javdb.SEARCH.format(quote(name))
    with contract.database.read_connection() as connection:
        found = entities.resolve_entity(connection, "performer", name)
        known = _known_performer(contract, connection, found) if found else None
    result = {"ok": True, "q": name, "url": url, "known": known}
    try:
        cards = javdb.search_cards(_search_javdb(contract, url))
    except UserFacingError as error:
        result.update(unavailable=error.message, unavailable_code=error.code, unavailable_params=dict(error.params))
        cards = []
    cards, conflicting = _distinct_cards(cards)
    actors = dict.fromkeys(card['id'] for card in cards)
    numbers = {}
    if known is not None:
        for source in known['sources']:
            (actors if source['provider'] == 'javdb' else numbers)[source['id']] = None
    spellings = [entities.normalize_entity_name(text) for card in cards for text in card['names']]
    with contract.database.read_connection() as connection:
        owners, aliases = _directory(connection, actors, (), spellings)
        rows = _page_rows(connection, [('javdb', code) for code in actors])
    held = {pair: _holders(pair, owners, rows) for pair in rows.keys() | owners.keys()}
    unique = _suggest(cards, alias.match_key(name), known, held, conflicting)
    try:
        dmm_pages = _search_dmm_actresses(contract, _lookup_spellings(name, known, unique))
    except UserFacingError as error:
        result["dmm_unavailable"] = _failure(error)
        dmm_pages = {}
    numbers.update(dict.fromkeys(dmm_pages))
    if numbers:
        with contract.database.read_connection() as connection:
            linked, _ = _directory(connection, (), numbers)
            owners.update(linked)
            rows.update(_page_rows(connection, [('dmm', code) for code in numbers]))
    candidates = [_describe_card(contract, card, rows, owners, aliases) for card in cards]
    portraits = _lookup_portraits(unique, held)
    dmm_candidates = [_describe_dmm_page(contract, number, written, rows, owners, portraits)
                      for number, written in dmm_pages.items()]
    keys = [('javdb', code) for code in actors] + [('dmm', number) for number in numbers]
    result.update(candidates=candidates, suggested=[card["id"] for card in unique], dmm_candidates=dmm_candidates,
                  page_versions=_versions(known['id'] if known else None, keys, owners, rows))
    if dmm_pages:
        result["dmm_selection"] = _DMM_SELECTION.dumps([name, list(dmm_pages)])
    return result


def q_feed_suggest(contract, args) -> dict:
    """订阅框的在线联想，返回经过名称匹配的公开来源候选。"""
    term = str(args.get("q") or "").strip()[:120]
    key = alias.match_key(term)
    if len(key) < (3 if key.isascii() else 2):
        return {"items": []}
    items = []
    first_error = None
    try:
        cards = javdb.search_cards(_search_javdb(contract, javdb.SEARCH.format(quote(term)), timeout=5))
        for card in _distinct_cards(cards)[0]:
            match = next((name for name in card["names"] if key in alias.match_key(name)), "")
            if match:
                items.append({
                    "name": match, "provider": "JavDB", "avatar_url": card.get("avatar_url"),
                })
    except UserFacingError as error:
        first_error = error
    if len({alias.match_key(item['name']) for item in items}) < 8:
        try:
            for name in _search_dmm_actresses(contract, [term, japanese_search_spelling(term)],
                                              prefix=True, timeout=5).values():
                items.append({"name": name, "provider": "DMM"})
        except UserFacingError as error:
            if first_error is None:
                first_error = error
    if not items and first_error is not None:
        raise first_error
    positions = _distinct([alias.match_key(item['name']) for item in items], 8)
    return {"items": [items[i] for i in positions]}


@contextmanager
def _search_connection(contract):
    transport = _transport(contract)
    try:
        yield transport
    finally:
        if close := getattr(transport, 'close', None):
            close()


def _search_dmm_actresses(contract, terms: list[str], *, prefix: bool = False,
                          timeout: float = LOOKUP_TIMEOUT) -> dict[str, str]:
    from .sources.base import Session
    from .sources.dmm import DmmSource

    site = DmmSource()
    try:
        with _search_connection(contract) as transport:
            session = Session(transport, deadline=time.monotonic() + timeout)
            with site.holding(session):
                return site.search_actresses(terms, session=session, prefix=prefix)
    except (OSError, TransportError) as error:
        raise UserValueError("api.feeds.dmmSearchFailed", {"error": str(error)}) from error


def _search_javdb(contract, url: str, *, timeout: float = LOOKUP_TIMEOUT) -> str:
    """取一页 JavDB 演员搜索结果；冷却、限流、断网、登入页都按原因报 ValueError。"""
    from .sources.javdb import SEARCH_LIMITER
    SEARCH_LIMITER.wait(url)
    try:
        with _search_connection(contract) as transport:
            response = transport(HttpRequest("GET", url, {"Accept": "text/html"}), timeout, FETCH_MAX_BYTES)
    except Exception as error:  # noqa: BLE001 - 冷却、限流还是断网，原因原样交给页面
        raise UserValueError("api.feeds.javdbSearchFailed", {"error": str(error)}) from error
    if response.status != 200:
        raise UserValueError("api.feeds.javdbHttpStatus", {"status": response.status})
    html = response.body.decode("utf-8", "replace")
    if javdb.login_page(html):
        raise UserValueError("api.feeds.javdbSearchLogin")
    return html


def subscribable(connection, row) -> bool:
    """这位不经搜索就能订：已有 JavDB 演员页或 DMM 女优编号。"""
    return bool(_performer_feed_pages(connection, int(row["id"]), str(row["canonical_name"])))


def _actor_page(actor_id: str) -> str:
    return f"{javdb.BASE}actors/{actor_id}"


def _subscription_rows(connection, pages: list[str]) -> dict:
    if not pages:
        return {}
    return {row["url"]: row for row in connection.execute(
        "SELECT s.id,s.url,s.name,s.enabled,s.entity_id,s.created_at,e.canonical_name AS owner_name"
        " FROM feed_source s LEFT JOIN entity e ON s.entity_id=e.id"
        " WHERE s.url IN (SELECT value FROM json_each(?))", (json.dumps(pages),))}


def _subscription_state(row) -> str:
    if row is None:
        return "missing"
    return "enabled" if row["enabled"] else "paused"


def _dmm_page_names(contract, connection, entity_id: int, missing: set[str]) -> dict[str, str]:
    """用当地保存的刮削证据核对编号与页名。查询时只读本部署的来源快照。"""
    if not missing:
        return {}
    evidence = (contract.follow_sources_root / "library-metadata").resolve()
    found = {}
    for ref in connection.execute(
            "SELECT provider,external_id,CASE WHEN json_valid(metadata_json)"
            " THEN json_extract(metadata_json,'$.raw_snapshot') END AS snapshot"
            " FROM entity_external_ref WHERE entity_id=? AND external_kind='performer'"
            " AND provider IN ('dmm','r18dev') ORDER BY provider", (entity_id,)):
        provider, number, snapshot = ref
        if number not in missing or number in found or not isinstance(snapshot, str):
            continue
        filename = PureWindowsPath(snapshot).name
        if not filename.endswith(f"-{provider}.json"):
            continue
        try:
            path = (evidence / filename).resolve()
            if not path.is_relative_to(evidence):
                continue
            with path.open("rb") as handle:
                raw = handle.read(FETCH_MAX_BYTES + 1)
            if len(raw) > FETCH_MAX_BYTES:
                continue
            payload = json.loads(raw)
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        document = payload.get("result", payload)
        cast = document.get("actresses") if isinstance(document, dict) else None
        if not isinstance(cast, list):
            continue
        for person in cast:
            if isinstance(person, dict) and str(person.get("dmm_id")) == number:
                if (name := person.get("japanese_name")) and isinstance(name, str):
                    found[number] = name
                break
    return found


def _known_performer(contract, connection, row) -> dict:
    """库里认出的这位：能不能直接订、订没订着。"""
    entity_id = int(row["id"])
    name = str(row["canonical_name"])
    pages = _performer_feed_pages(connection, entity_id, name)
    subscriptions = _subscription_rows(connection, pages)
    dmm_names = _dmm_page_names(contract, connection, entity_id, {
        number for url in pages if (number := feeds.dmm_actress_id(url))
        and not (url in subscriptions and subscriptions[url]["name"])})
    sources = []
    for url in pages:
        subscription = subscriptions.get(url)
        page_name = subscription["name"] if subscription is not None else ""
        number = feeds.dmm_actress_id(url)
        sources.append({"provider": "dmm" if number else "javdb", "url": url,
                        "id": number or url.rsplit("/", 1)[-1],
                        "names": javdb.split_names(page_name or dmm_names.get(number, "")),
                        "subscription": _subscription_state(subscription)})
    return {"id": entity_id, "name": name, "sources": sources,
            "portrait": web_catalog.entity_ref(contract, "performer", entity_id, name),
            "subscribable": bool(sources),
            "following": feeds.entity_following(connection, entity_id)}


def create_followed_performer(connection, name: str) -> int:
    """为订阅新建一位零作品的女优，来源记 `FOLLOW_SOURCE`。"""
    stamp = feeds.stamp()
    return int(connection.execute(
        "INSERT INTO entity(kind,canonical_name,normalized_name,metadata_json,"
        "created_at,updated_at) VALUES('performer',?,?,?,?,?)",
        (name, entities.normalize_entity_name(name),
         json.dumps({"source": FOLLOW_SOURCE}, ensure_ascii=False), stamp, stamp)).lastrowid)


_SITE_OWNERS = """SELECT CASE r.provider WHEN 'javdb' THEN 'javdb' ELSE 'dmm' END,
 r.external_id,e.id,e.canonical_name FROM entity_external_ref r JOIN entity e ON e.id=r.entity_id
 WHERE r.external_kind='performer' AND ((r.provider='javdb' AND r.external_id IN (SELECT value FROM json_each(?1)))
 OR (r.provider IN ('dmm','r18dev') AND r.external_id IN (SELECT value FROM json_each(?2))))
 ORDER BY 1,2,3"""
_PERFORMER_NAMES = """WITH asked(key) AS (SELECT value FROM json_each(?1))
 SELECT normalized_name,id,canonical_name FROM entity WHERE kind='performer'
 AND normalized_name IN (SELECT key FROM asked)
 UNION SELECT a.normalized_alias,e.id,e.canonical_name FROM entity_alias a
 JOIN entity e ON e.id=a.entity_id WHERE e.kind='performer'
 AND a.normalized_alias IN (SELECT key FROM asked) ORDER BY 1,2"""


def _directory(connection, actors, numbers, names=()):
    params = tuple(json.dumps(list(dict.fromkeys(items)), ensure_ascii=False) for items in (actors, numbers, names))
    if module := native_stream.extension():
        references, matches = module.feed_directory(connection, *params)
    else:
        references = connection.execute(_SITE_OWNERS, params[:2])
        matches = connection.execute(_PERFORMER_NAMES, params[2:]) if params[2] != '[]' else ()
    owners, aliases = {}, {}
    for site, code, key, name in references:
        owners.setdefault((site, code), {})[int(key)] = name
    for spelling, key, name in matches:
        aliases.setdefault(spelling, {})[int(key)] = name
    return owners, aliases


def _distinct(keys, limit):
    if module := native_stream.extension():
        return module.feed_distinct(keys, limit)
    positions = {}
    for index, key in enumerate(keys):
        if key:
            positions.setdefault(key, index)
    return list(positions.values())[:limit]


def _distinct_cards(cards):
    positions = _distinct([card["id"] for card in cards], len(cards))
    first = {cards[i]['id']: cards[i] for i in positions}
    conflicting = set()
    for card in cards:
        other = first.get(card["id"])
        if other and (other['names'], other['record']) != (card['names'], card['record']):
            conflicting.add(card['id'])
    return list(first.values()), conflicting


def _suggest(cards, wanted, known, owners, conflicting):
    matches = []
    for card in cards:
        match = any(alias.match_key(written) == wanted for written in card["names"])
        if match and card['id'] in conflicting:
            return []
        matches.append((card['record'], match, list(owners.get(('javdb', card['id']), {}))))
    person = known['id'] if known else None
    if module := native_stream.extension():
        return [cards[i] for i in module.feed_recommend(matches, person)]
    mine = [card for card, (_, matched, _) in zip(cards, matches) if matched]
    held = {owner for _, matched, group in matches if matched for owner in group}
    if person is not None:
        held.add(person)
    return mine if len(held) <= 1 and javdb.one_person(mine) else []


def _page_rows(connection, keys):
    urls = {pair: _actor_page(pair[1]) if pair[0] == 'javdb' else feeds.dmm_actress_url(pair[1]) for pair in keys}
    rows = _subscription_rows(connection, list(urls.values()))
    return {pair: rows[url] for pair, url in urls.items() if url in rows}


def _holders(pair, owners, rows):
    result = dict(owners.get(pair, {}))
    row = rows.get(pair)
    if row is not None and row['entity_id'] is not None and row['owner_name']:
        result[int(row['entity_id'])] = row['owner_name']
    return result


def _versions(known_id, keys, owners, rows):
    result = {}
    for site, code in keys:
        pair = (site, code)
        current = rows.get(pair)
        subscription = (current['id'], current['enabled'], current['created_at']) if current else None
        identity = [known_id, site, code, sorted(_holders(pair, owners, rows).items()), subscription]
        result[f"{site}:{code}"] = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return result


def _describe_card(contract, card, rows, owners, aliases):
    pair = ('javdb', card['id'])
    held = _holders(pair, owners, rows)
    matched = {}
    for written in card["names"]:
        matched.update(aliases.get(entities.normalize_entity_name(written), {}))
    owner, portrait = _owner_portrait(contract, held)
    return {"id": card["id"], "names": card["names"], "record": card["record"],
            "url": _actor_page(card["id"]), "subscription": _subscription_state(rows.get(pair)),
            "avatar_url": card.get("avatar_url"), "portrait": portrait, "held_by": owner,
            "matched": [{"id": key, "name": name} for key, name in matched.items()]}


def _owner_portrait(contract, held):
    if len(held) != 1:
        return None, None
    [(entity_id, canonical)] = held.items()
    return {"id": entity_id, "name": canonical}, web_catalog.entity_ref(contract, "performer", entity_id, canonical)


def _describe_dmm_page(contract, number, name, rows, owners, portraits):
    pair = ('dmm', number)
    owner, portrait = _owner_portrait(contract, _holders(pair, owners, rows))
    avatar = portraits.get(owner["id"]) if owner else None
    return {"id": number, "url": feeds.dmm_actress_url(number), "names": [name], "held_by": owner, "portrait": portrait,
            "avatar_url": avatar, "subscription": _subscription_state(rows.get(pair))}


def _dmm_offered_ids(name: str, token) -> set[str]:
    if not isinstance(token, str) or len(token) > 8192:
        return set()
    try:
        query, numbers = _DMM_SELECTION.loads(token, max_age=_DMM_SELECTION_AGE)
    except BadData:
        return set()
    return set(numbers) if query == name else set()


def _selected_follow_ids(body, selected_only):
    raw = body.get("ids")
    if selected_only and (not isinstance(raw, list) or any(
            not isinstance(value, str) or not ACTOR_ID.fullmatch(value) for value in raw)):
        raise UserValueError("api.feeds.invalidActorId")
    ids = list(dict.fromkeys(value for value in (raw if isinstance(raw, list) else [])
                            if isinstance(value, str) and ACTOR_ID.fullmatch(value)))
    dmm_ids = body.get("dmm_ids", []) if selected_only else []
    if not isinstance(dmm_ids, list) or any(
            not isinstance(number, str) or not re.fullmatch(r"[0-9]{1,10}", number) for number in dmm_ids):
        raise UserValueError("errors.feeds.dmmActressIdDigits")
    if not ids and not dmm_ids:
        raise UserValueError("api.feeds.cardRequired")
    return ids, dmm_ids


def _validate_selection(connection, name, body, actors, numbers, offered):
    known = entities.resolve_entity(connection, "performer", name)
    key = int(known["id"]) if known is not None else None
    if numbers:
        linked = set(feeds.dmm_actress_ids(connection, key)) if key is not None else set()
        if set(numbers) - linked - offered:
            raise UserValueError("api.feeds.dmmPagesNotLinked")
    keys = [('javdb', code) for code in actors] + [('dmm', number) for number in numbers]
    owners, _ = _directory(connection, actors, numbers)
    rows = _page_rows(connection, keys)
    if 'page_versions' in body and body['page_versions'] != _versions(key, keys, owners, rows):
        raise UserValueError("api.feeds.selectionChanged", status_code=409)
    holders = {}
    for pair in keys:
        holders.update(_holders(pair, owners, rows))
    if len(holders) > 1:
        raise UserValueError("api.feeds.cardsSpanPeople", {"names": "、".join(holders.values())})
    if holders:
        [(entity_id, canonical)] = holders.items()
        return entity_id, canonical, False, owners
    if key is not None:
        return key, str(known["canonical_name"]), False, owners
    return create_followed_performer(connection, name), name, True, owners


def _follow_by_name(contract, body, *, selected_only: bool = False) -> dict:
    """保留已确认的来源归属与原始证据，只补登记这次明确勾选且尚未绑定的编号。"""
    name = entities.canonicalize_entity_name("performer", str(body.get("name") or ""))
    if not name:
        raise UserValueError("api.feeds.nameEmpty")
    ids, dmm_ids = _selected_follow_ids(body, selected_only)
    numbers = list(dict.fromkeys(dmm_ids))
    offered = _dmm_offered_ids(name, body.get("dmm_selection")) if numbers else set()
    with _feed_writer(contract) as connection:
        entity_id, canonical, created, owners = _validate_selection(connection, name, body, ids, numbers, offered)
        for provider, refs in (('javdb', ids), ('dmm', numbers)):
            for external in refs:
                if (provider, external) not in owners:
                    performer_profile_followup.bind(connection, entity_id, provider, external, {"source": FOLLOW_SOURCE})
        if selected_only:
            pages = [_actor_page(actor) for actor in ids] + [feeds.dmm_actress_url(number) for number in numbers]
            feeds.set_manual_pages(connection, entity_id, True)
            sources = feeds.follow_entity(connection, entity_id, pages)
        else:
            sources = subscribe_performer(connection, entity_id, canonical)
    fetch_new_sources(contract, sources)
    return {"ok": True, "entity_id": entity_id, "entity_name": canonical, "created": created,
            "sources": sources}


#: 列表一次给多少条。首页那一块只放一行，人物页给一屏。
DISCOVERY_LIMIT = 24

#: 哪些壳算「新作」。已经入库的不算——那条新作的使命已经完成了；设置里收起的那几类
#: 合集不算（`feeds.compilation_kind`）；还没发售、官方只回占位图的不算
#: （`feed_followup.awaiting_official_cover`）。三条都是读的时候现算。
#: 用到它的连接要先 `register_listed`。
#: 已入库那一条写成不相关子查询：库里的番号键只算一遍、建成临时索引，每条壳再去查它。
#: 相关子查询的写法要给每条壳把整张 `asset` 的番号重算一遍（60 条壳 × 2881 部是 486ms），
#: 资料页的形状名单和新作列表都等在它上面。判空与 `=` 一致：键算不出来的壳照常列出。
#: 标「已消失」的行不算入库（ADR-0087），同 `feeds.in_library`。
LISTED = (
    "(normalise_code_key(d.code) IS NULL OR normalise_code_key(d.code) NOT IN"
    " (SELECT key FROM (SELECT normalise_code_key(coalesce(nullif(a.code,''),peach_release_filename(a.name)))"
    " AS key FROM asset a WHERE a.medium='video' AND COALESCE(a.disposal,'')<>'vanished') WHERE key IS NOT NULL))",
    "NOT is_feed_hidden(d.title,d.performers,d.studio)",
    "NOT is_cover_pending(d.code,d.release_date)",
)


def register_listed(contract, connection, *, filter_tags=False) -> tuple[str, ...]:
    """挂上 `LISTED` 用到的两个函数：合集收起按设置，「官方还没出图」按本机封面与取图记录。"""
    feeds.register_functions(connection, web_settings.hidden_compilations(contract.database))
    connection.create_function("is_cover_pending", 2, lambda code, release_date:
        feed_followup.awaiting_official_cover(contract, code, release_date))
    if filter_tags and _register_release_tag_filter(contract, connection):
        return (*LISTED, "NOT is_release_tag_blocked(d.code,d.title)")
    return LISTED


def _register_release_tag_filter(contract, connection) -> bool:
    from functools import lru_cache
    from .genre_decisions import load_genre_decisions
    from .genre_taxonomy import resolve_genre
    from .online_tag_management import OnlineTagPolicy, tag_key

    names = OnlineTagPolicy(connection).blocked_names('jav_releases')
    if not names:
        return False

    from .web_jav_detail import source_tags
    from .web_jav_discovery import _cached_movie
    decisions = load_genre_decisions(connection)
    blocked = {tag_key(resolve_genre(name, decisions) or name) for name in names}

    @lru_cache(maxsize=None)
    def is_blocked(code, title):
        movie = _cached_movie(code, contract, remember=False) if code else {}
        if not movie.get('tags'):
            return 'vr' in blocked and feeds.has_vr_release_prefix(title)
        return any(tag_key(tag['name']) in blocked for tag in source_tags(movie, decisions)[1])

    connection.create_function("is_release_tag_blocked", 2, is_blocked)
    return True


def _discovery_performers(connection, contract, rows, *, projected=False) -> dict[int, list[dict]]:
    """新作出演名单按已有身份解析，头像契约与馆藏卡片共用。"""
    from .web_jav_discovery import _cached_movie
    from .web_jav_detail import discovery_cover_url, source_performer_refs, visible_actors
    names = {name.strip() for row in rows
             for name in re.split(r"[,，、;/]", row["performers"] or "") if name.strip()}
    identities = _new_people(connection, names)
    excluded = entities.male_performer_ids(connection)
    identities = {name: found for name, found in identities.items()
                  if found is None or found['id'] not in excluded}
    identity_refs = {int(found["id"]): web_catalog.entity_ref(
        contract, "performer", int(found["id"]), found["canonical_name"])
        for found in identities.values() if found}
    performers = {}
    for row in rows:
        if projected:
            actors = row.get('_source_actors')
        else:
            source = _cached_movie(row['code'], contract)
            row['cover_url'] = discovery_cover_url(row, source)
            actors = visible_actors(connection, source, excluded) if 'actors' in source else None
        if actors is not None:
            refs = source_performer_refs(contract, connection, actors)
            performers[int(row['id'])] = refs
            row['performers'] = '、'.join(ref['name'] for ref in refs)
            continue
        refs = []
        row['performers'] = '、'.join(name.strip() for name in re.split(r"[,，、;/]", row['performers'] or '')
                                   if name.strip() in identities)
        for name in re.split(r"[,，、;/]", row["performers"] or ""):
            found = identities.get(name.strip())
            if found and found["id"] not in {ref["id"] for ref in refs}:
                refs.append(identity_refs[int(found["id"])])
            elif not found and name.strip() in identities and not any(ref['name'] == name.strip() for ref in refs):
                refs.append({'id': None, 'name': name.strip(), 'has_image': False})
        performers[int(row["id"])] = refs
        row['performers'] = '、'.join(ref['name'] for ref in refs)
    return performers


def cover_state_fields(states: dict, code: str) -> dict:
    """新作卡封面格的字段：`cover_state`（`fetching`／`queued`／`missing`，有封面时为 None）与原因
    （`feed_followup.cover_state_fields`）。首页这一行和 JAV 页「新作」「发现」两个分区共用同一份口径。"""
    return feed_followup.cover_state_fields(states, code)


def _new_page(connection, listed, entity_id, state, limit):
    if module := native_stream.extension():
        return module.feed_new_page(connection, state, len(listed) > len(LISTED), limit, entity_id)
    where = list(listed)
    params = []
    if state != 'all':
        where.append('d.ignored_at IS NOT NULL' if state == 'ignored' else 'd.ignored_at IS NULL')
    if entity_id is not None:
        where.append("EXISTS (SELECT 1 FROM feed_discovery_entity de"
                     " WHERE de.discovery_id=d.id AND de.entity_id=?)")
        params.append(entity_id)
    return connection.execute(
        "SELECT d.*, s.name AS source_name, s.kind AS source_kind"
        " FROM feed_discovery d LEFT JOIN feed_source s ON s.id=d.source_id"
        f" WHERE {' AND '.join(where)}"
        " ORDER BY coalesce(d.release_date,d.discovered_at) DESC,d.id DESC LIMIT ?",
        (*params, limit + 1)).fetchall()


def _new_identity(row):
    identity = (row['id'], row['code'], row['discovered_at'])
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def _new_people(connection, names):
    if not names:
        return {}
    if module := native_stream.extension():
        keys = [(name, entities.normalize_entity_name(name)) for name in sorted(names)]
        resolved = module.feed_new_people(connection, json.dumps(keys, ensure_ascii=False))
        identities = {name: None for name in names}
        for name, key, canonical in resolved:
            identities[name] = {'id': key, 'canonical_name': canonical}
        return identities
    return {name: entities.resolve_entity(connection, "performer", name) for name in names}


def _new_limit(raw):
    if type(raw) not in (int, str):
        return DISCOVERY_LIMIT
    try:
        value = int(raw)
    except ValueError:
        return DISCOVERY_LIMIT
    return min(value, 100) if value > 0 else DISCOVERY_LIMIT

def q_feed_discoveries(contract, args) -> dict:
    """未入库的新作。`entity` 限定到某个人，`state` 切换忽略视图。

    「已入库」是现算的：壳上不存这个布尔，它的真相在 `asset` 那一侧（ADR-0042 第三条）。
    """
    entity_id = args.get("entity")
    state = str(args.get("state") or "active")
    limit = _new_limit(args.get('limit'))
    with contract.database.read_connection() as connection:
        if entity_id is not None:
            if type(entity_id) not in (int, str) or not re.fullmatch("[0-9]{1,19}", str(entity_id)) or not 0 < int(entity_id) < 2**63:
                raise UserValueError("api.entityBatch.selectionInvalid")
            entity_id = entities.resolve_entity_id(connection, int(entity_id)) or int(entity_id)
        listed = register_listed(contract, connection, filter_tags=True)
        rows = [dict(row) for row in _new_page(connection, listed, entity_id, state, limit)]
        studios = {name: _studio_name(connection, name)
                   for name in {row["studio"] for row in rows[:limit]} if name}
        wanted = wants.wanted_keys(connection, (normalise_code_key(row["code"]) for row in rows[:limit]))
        performers = _discovery_performers(connection, contract, rows[:limit])
    more = len(rows) > limit
    # 最近一轮新作资料采集或新作封面采集里封面断在连接上的部数。只看最近这一轮：换了线路之后
    # 下一轮取到，提示就该跟着消失，而不是让一次旧故障一直挂在页面上。
    last = [run for task_key in (feed_followup.TASK_KEY, feed_followup.COVER_TASK_KEY)
            for run in contract.task_runs.query(status="succeeded", task_key=task_key, limit=1)]
    latest = max(last, key=lambda run: run.finished_at or "", default=None)
    cover_network = int(latest.result_summary.get("cover_network") or 0) if latest else 0
    # 还没有封面的那几部，封面格说清在等什么、为什么没有（`cover_states`）。
    states = feed_followup.cover_states(contract, rows[:limit])
    return {"ok": True, "more": more, "cover_network": cover_network, "items": [{
        "id": int(row["id"]), "entry_key": _new_identity(row),
        "code": row["code"],
        "title": row["title"],
        "link": row["link"],
        "cover_url": row["cover_url"],
        # 本机封面与它的两份边车，形状和资产卡的同名字段一致，页面按同一套取景。
        "has_cover": contract.has_cover(row["code"]),
        **cover_state_fields(states, row["code"]),
        "cover_frame": contract.cover_frame(row["code"]),
        "cover_version": contract.cover_version(row["code"]),
        "poster_box": contract.poster_box(row["code"]),
        "release_date": row["release_date"],
        "studio": studios.get(row["studio"], row["studio"]),
        "performers": row["performers"],
        "performer_refs": performers[int(row["id"])],
        "source_name": row["source_name"],
        "read": bool(row["read_at"]),
        "ignored": bool(row["ignored_at"]),
        "wanted": normalise_code_key(row["code"]) in wanted,
        "scrape_error": row["scrape_error"],
    } for row in rows[:limit]]}


def home_has_feed(contract, connection) -> bool:
    """首页新作行是否有内容，与新作列表共用 `LISTED` 与未忽略。"""
    listed = register_listed(contract, connection, filter_tags=True)
    return bool(connection.execute(
        "SELECT EXISTS(SELECT 1 FROM feed_discovery d"
        f" WHERE d.ignored_at IS NULL AND {' AND '.join(listed)})").fetchone()[0])


def feed_row_entity_ids(contract, connection) -> set[int]:
    """资料页上会出现新作那一行的实体：判据和按人取新作的那一份同一套（`LISTED`、未忽略）。"""
    listed = register_listed(contract, connection, filter_tags=True)
    return {int(row[0]) for row in connection.execute(
        "SELECT DISTINCT de.entity_id FROM feed_discovery_entity de"
        " JOIN feed_discovery d ON d.id=de.discovery_id"
        f" WHERE d.ignored_at IS NULL AND {' AND '.join(listed)}")}


def _studio_name(connection, name: str) -> str:
    """来源给的厂牌名换成账本里那个厂牌的规范名，和资产卡上写的是同一个。

    壳上存的是来源原文（多半是日文），投影现算、不回写：壳没有真相字段，认不出或撞名
    就照原文显示。
    """
    found = entities.resolve_entity(connection, "studio", name)
    return found["canonical_name"] if found is not None else name


#: 允许的状态动作。已读与忽略彼此正交，各写各的列，都不改变去重（ADR-0042 第五条）。
ACTIONS = {"read": ("read_at", True), "unread": ("read_at", False),
           "ignore": ("ignored_at", True), "unignore": ("ignored_at", False)}

#: 「想要」与取消想要：写的是 `want_item`，不是壳上的列。忽略与想要互斥，两边都由 `wants` 收口。
WANT_ACTIONS = ("want", "unwant")


def _selected_discoveries(connection, body):
    raw = body.get('ids')
    values = raw if isinstance(raw, list) else [raw]
    if (not 0 < len(values) <= 1000 or not all(type(n) is int and 0 < n < 2**63 for n in values)
            or 'only_new' in body and type(body['only_new']) is not bool):
        raise UserValueError("api.entityBatch.selectionInvalid")
    ids = list(dict.fromkeys(values))
    selection = json.dumps(ids)
    if module := native_stream.extension():
        rows = module.feed_new_targets(connection, selection)
    else:
        rows = connection.execute("""SELECT d.id,d.code,d.discovered_at,d.ignored_at,w.id AS wanted
 FROM json_each(?1) j JOIN feed_discovery d ON d.id=j.value
 LEFT JOIN want_item w ON w.code_key=normalise_code_key(d.code)
 ORDER BY j.key""", (selection,)).fetchall()
    if len(rows) != len(ids):
        raise UserValueError('api.feeds.selectionChanged', status_code=409)
    if 'entries' in body:
        expected = {str(row['id']): _new_identity(row) for row in rows}
        if expected != body['entries']:
            raise UserValueError('api.feeds.selectionChanged', status_code=409)
    return rows


def _mark_discoveries(connection, action, ids):
    payload = json.dumps(ids)
    moment = feeds.stamp()
    if module := native_stream.extension():
        changed = module.feed_new_mark(connection, payload, action, moment)
    else:
        column, setting = ACTIONS[action]
        condition = 'IS NULL' if setting else 'IS NOT NULL'
        changed = {row[0] for row in connection.execute(
            f"UPDATE feed_discovery SET {column}=? WHERE id IN (SELECT value FROM json_each(?))"
            f" AND {column} {condition} RETURNING id", (moment if setting else None, payload))}
    return [key for key in ids if key in changed]


def _want_discoveries(connection, rows, only_new):
    if only_new:
        selected = [row['code'] for row in rows if row['wanted'] is None and row['ignored_at'] is None]
        known = feeds._library_code_keys(connection, selected)
        return wants.add_new_discoveries(connection, rows, known)
    return [row['id'] for row in rows if wants.add_feed(connection, row['id'])['created']]


def w_feed_discovery(contract, body) -> dict:
    """在同一事务核对整批身份后操作。只有确实发生的变更才参与撤销。"""
    action = str(body.get("action") or "")
    if action not in ACTIONS and action not in WANT_ACTIONS:
        raise ValueError(f"unknown feed discovery action: {action}")
    with _feed_writer(contract) as connection:
        rows = _selected_discoveries(connection, body)
        if action == 'want':
            changed = _want_discoveries(connection, rows, body.get('only_new', False))
            affected = len(changed)
        elif action == 'unwant':
            affected = wants.drop_codes(connection, (row['code'] for row in rows))
        else:
            changed = _mark_discoveries(connection, action, [row['id'] for row in rows])
            affected = len(changed)
            if action == 'ignore':
                wants.drop_codes(connection, (row['code'] for row in rows))
    contract.cache_bust()
    if action == 'want' and changed:
        web_wants.start_scrape(contract)
    return {"ok": True, "action": action, "affected": affected,
            **({"changed_ids": changed} if action in ('want', 'read') else {})}
