"""采集来源的本机设置、域内 Cookie 和按来源连接策略。"""
from __future__ import annotations

import http.cookiejar
import hashlib
from http.cookies import SimpleCookie, CookieError
import json
import logging
import math
import os
from pathlib import Path
import tempfile
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from urllib.parse import urlsplit, urljoin

import httpx

from .coded_text import Said, coded
from .content_words import ONEPONDO_NAME
from .follow_secrets import CredentialStore
from . import peach_proxy
from .http import HttpRequest, HttpxTransport
from .scripting import HostLimiter, USER_AGENT, host_under, hostname_of
from .fsutil import atomic_write_text
from .metadata import RelayableError
from . import native_stream
from .user_messages import UserValueError
from .western_artwork import SCENE_SOURCE, SITES as WESTERN_SCENE_SITES
from . import western_catalog, western_tpdb

LOGGER = logging.getLogger(__name__)


KEY_SOURCES = {module.SOURCE: module for module in (western_catalog, western_tpdb)}
SOURCES = {
    "stashdb": {"label": western_catalog.LABEL, "domains": ("stashdb.org",),
                "login": "https://stashdb.org/", "api_key": True},
    "theporndb": {"label": western_tpdb.LABEL, "domains": ("theporndb.net", "metadataapi.net"),
                  "login": "https://theporndb.net/", "api_key": True},
    SCENE_SOURCE: {"label": "Vixen Media Group",
                   "domains": tuple(site + ".com" for site in sorted(WESTERN_SCENE_SITES)),
                   "login": "https://www.vixen.com/"},
    "r18dev": {"label": "R18.dev", "domains": ("r18.dev",), "login": "https://r18.dev/"},
    "dmm": {"label": "DMM / FANZA", "domains": ("dmm.co.jp", "dmm.com"), "login": "https://www.dmm.co.jp/"},
    "prestige": {"label": "Prestige", "domains": ("prestige-av.com",), "login": "https://www.prestige-av.com/"},
    "mgstage": {"label": "MGStage", "domains": ("mgstage.com",), "login": "https://www.mgstage.com/"},
    "faleno": {"label": "FALENO", "domains": ("faleno.jp",), "login": "https://faleno.jp/"},
    "dahlia": {"label": "DAHLIA", "domains": ("dahlia-av.jp",), "login": "https://dahlia-av.jp/"},
    "makers": {"label": Said("labels.scrapingAccess.makers"), "domains": (), "login": ""},
    "fc2club": {"label": "FC2Club", "domains": ("fc2club.top",), "login": "https://fc2club.top/"},
    "freejavbt": {"label": "FreeJavBT", "domains": ("freejavbt.com",), "login": "https://freejavbt.com/"},
    "airav": {"label": "AIRAV", "domains": ("airav.io",), "login": "https://airav.io/"},
    "avsox": {"label": "AVSOX", "domains": ("avsox.click",), "login": "https://avsox.click/"},
    # FC2 的商品页、卖家页和图片存储（`storage*`、`contents-thumbnail*`）都在 fc2.com
    # 底下，一条域名就够。免登录可读，不收 Cookie。
    "fc2": {"label": "FC2", "domains": ("fc2.com",), "login": "https://adult.contents.fc2.com/"},
    # 女優那一栏在浏览器里只对登录用户显示，公开采集也带上用户贴的 Cookie（`session`），
    # 按登录用户看到的那一页取；游客补问这一栏眼下也回，见 `sources/fc2cmadb.py`。
    "fc2cmadb": {"label": "FC2CMADB", "domains": ("fc2cmadb.com",), "login": "https://fc2cmadb.com/",
                 "cookie": True, "session": True},
    # 需要站点会话的来源可主动配置 Cookie；验证或拒绝访问按来源冷却，不操作桌面。
    "fc2ppvdb": {"label": "FC2PPV-DB", "domains": ("fc2ppv-db.com",), "login": "https://fc2ppv-db.com/",
                 "cookie": True, "session": True, "blocked_pause": 6 * 3600},
    "javten": {"label": "JAVten", "domains": ("javten.com",), "login": "https://javten.com/",
               "cookie": True, "session": True, "blocked_pause": 6 * 3600},
    # 下架 FC2 的最后一档。作品页在 javarchive.com、封面转存在 javstore.net 上，两边算同一个
    # 来源。免登录可读，不收 Cookie，`robots.txt` 是全站放行。
    "javarchive": {"label": "JavArchive", "domains": ("javarchive.com", "javstore.net"),
                   "login": "https://javarchive.com/"},
    # 作品 JSON、剧照和样片都在 1pondo.tv 底下（含 `smovie.`）。免登录可读，不收 Cookie。
    "1pondo": {"label": ONEPONDO_NAME, "domains": ("1pondo.tv",), "login": "https://www.1pondo.tv/"},
    "instagram": {"label": "Instagram", "domains": ("instagram.com", "cdninstagram.com"), "login": "https://www.instagram.com/accounts/login/", "cookie": True},
    # 三家社区来源拒绝访问时回 403，不发 Retry-After：javdb 是出口 IP 超了配额（一封 3～7 日，
    # docs/zh-CN/dev/SCRAPING_INTERNALS.md「配额与机器人判定分开处理」），AVBase 是 Cloudflare 验证，JavBus 的 403 原因未取得。封期里接着问只会每条都
    # 再撞一次，所以整个来源停下——停多久按 `FIRST_BLOCKED_PAUSE` 翻倍，`blocked_pause` 是这个来源的上限。
    # 回 200 的验证页由解析器认成 `cloudflare_challenge`，经 `SourceTransport.hold` 进同一份记录。
    # `session`：公开采集也带上用户在采集设置里贴的 Cookie。javdb 有登录墙，JavBus 有年龄门，
    # 不带只回确认页；Cookie 由用户在浏览器里过门或登录后贴进来，Peach 不读浏览器的 Cookie 库。
    "javdb": {"label": "JavDB", "domains": ("javdb.com", "jdbstatic.com", "jdbimgs.com"), "login": "https://javdb.com/",
              "cookie": True, "session": True, "account": True, "blocked_pause": 6 * 3600},
    "javbus": {"label": "JavBus", "domains": ("javbus.com",), "login": "https://www.javbus.com/", "cookie": True,
               "session": True, "blocked_pause": 6 * 3600},
    # 磁力候选链。manko.fun 的页面数据来自同一产品使用的 healertanker API；Sukebei
    # 只读搜索结果。两者仍走统一的请求预算、来源冷却与域名白名单。
    "manko": {"label": "manko.fun", "domains": ("manko.fun", "healertanker.com"),
              "login": "https://manko.fun/", "blocked_pause": 6 * 3600},
    "sukebei": {"label": "sukebei", "domains": ("sukebei.nyaa.si",),
                "login": "https://sukebei.nyaa.si/", "blocked_pause": 6 * 3600},
    "avbase": {"label": "AVBase", "domains": ("avbase.net",), "login": "https://www.avbase.net/", "blocked_pause": 6 * 3600},
    # 女优编号与资料交叉核对（ADR-0067）。httpx 直连就回整页，不收 Cookie、不走浏览器；
    # 拒绝访问时和 AVBase 一样停一段，不反复撞。
    "avwikidb": {"label": "AVWikiDB", "domains": ("avwikidb.com",), "login": "https://avwikidb.com/",
                 "blocked_pause": 6 * 3600},
    # 女优资料、别名和事务所名册共用来源冷却，不因消费者不同而重复访问受限页面。
    "minnano-av": {"label": "みんなのAV", "domains": ("minnano-av.com",), "login": "https://www.minnano-av.com/",
                   "blocked_pause": 6 * 3600},
}
_LOCK = threading.RLock()

#: 撞上拒绝访问后第一次停多久。`blocked_pause` 是**上限**，不是首停时长：那几家按出口
#: IP 计的封，实际封期常常远短于上限。2026-09-22 实测——javdb 记下的 24 小时只走了
#: 6.6 小时，用同一套 client 问首页和两条搜索全回 200，剩下的时间整个来源在盲等，那一轮
#: 778 部片的 1432 条失败全部写着「来源正在冷却」。所以先停这一档，连着再撞才翻倍到上限；
#: 通了一次就把记录清掉，下次从最短的一档重新起算。
FIRST_BLOCKED_PAUSE = 900


class SourcePaused(RelayableError, RuntimeError):
    """来源冷却期内停止请求，保留已有图像。"""


class SourceBudgetExhausted(SourcePaused):
    """本趟采集预算耗尽，不能作为单个来源的冷却跳过。"""


#: 整趟预算三项到顶时那一句的 code，键是 `SourceTransport` 的三个上限。
BUDGET_SPENT = {
    'requests': "errors.scrapingAccess.requestBudgetSpent",
    'seconds': "errors.scrapingAccess.timeBudgetSpent",
    'bytes': "errors.scrapingAccess.downloadBudgetSpent",
}


class SourceRefused(SourcePaused):
    """站方回的是拒绝这个出口的说明页（`sources.base.refusal_page`），来源已经记下冷却。

    `reason` 是 `FailureReason` 的取值（`geo_restricted`／`ip_banned`），来源检查按它报细档。
    """

    def __init__(self, code: str, params: dict, reason: str) -> None:
        super().__init__(code, params)
        self.reason = reason


#: 用户打开的页面和已确认登录墙的后台请求共用账号凭据。
_WITH_ACCOUNT: ContextVar[bool] = ContextVar("peach_scraping_with_account", default=False)
JAVDB_WEB_HOSTS = frozenset({"javdb.com", "www.javdb.com"})
_JAVDB_ACCOUNT_LIMITER = HostLimiter({"javdb.com": 12.0})


@contextmanager
def with_account():
    """这一段里的请求带上 `account` 来源的登录 Cookie。

    默认匿名。用户主动查询和后台确认登录墙后的单次后备进入这一段。
    """
    token = _WITH_ACCOUNT.set(True)
    try:
        yield
    finally:
        _WITH_ACCOUNT.reset(token)


def sends_cookie(source: str | None) -> bool:
    """这次请求带不带这个来源的 Cookie：年龄门一类会话照带；登录账号（`account`）只在 `with_account` 里带。"""
    entry = SOURCES.get(source or "", {})
    return bool(entry.get("session")) and (not entry.get("account") or _WITH_ACCOUNT.get())


#: 恢复时刻的说法：当天、次日各按凌晨（6 点前）、白天、晚上（18 点起）三档，后天一档，再远带月日。
RESUME_PHRASES = {0: ("labels.resumeAt.earlyToday", "labels.resumeAt.today", "labels.resumeAt.tonight"),
                  1: ("labels.resumeAt.earlyTomorrow", "labels.resumeAt.tomorrow", "labels.resumeAt.tomorrowNight")}


def resume_phrase(moment: float, now: float | None = None) -> dict:
    """来源恢复的本机时刻说成「今晚 21:39」「明天 09:00」，再远带月日。

    返回 `{code, params}` 嵌套的一句，后端与前端都按显示语言渲染。相对的说法以给出报错的时刻为准，
    只用于来源暂停这类很快就会被看到的提示。"""
    at = datetime.fromtimestamp(moment)
    days = (at.date() - datetime.fromtimestamp(time.time() if now is None else now).date()).days
    if days in RESUME_PHRASES:
        code = RESUME_PHRASES[days][0 if at.hour < 6 else 2 if at.hour >= 18 else 1]
    else:
        code = "labels.resumeAt.dayAfter" if days == 2 else "labels.resumeAt.date"
    return {"code": code, "params": {"clock": at.strftime("%H:%M"), "month": at.month, "day": at.day}}


def _paused(source: str | None, kind: str, until: float) -> "SourcePaused":
    """冷却、限流、拒绝三种停下的报错；登记过的来源点名并写出大约还要停多久，没登记的照旧泛称。"""
    label = SOURCES.get(source or "", {}).get("label")
    if not label:
        return SourcePaused("errors.scrapingAccess.refused" if kind == "refusedCookie" else f"errors.scrapingAccess.{kind}")
    minutes = max(1, math.ceil((until - time.time()) / 60))
    return SourcePaused(f"errors.scrapingAccess.{kind}Named", {"label": label, "minutes": minutes})


def cooldown_path(root: Path, source: str) -> Path:
    """这个来源的冷却记录。键是来源名；没有来源名的请求按主机名散列，见 `SourceTransport`。"""
    return Path(root) / ("scraping-" + source + ".cooldown.json")


#: 新记录统一使用 HTTP；读取旧记录时保留来源冷却，不因传输方式变化而再次撞站。
VIA_HTTP = "http"


def cooldown_state(root: Path, source: str) -> tuple[float, int]:
    """`(冷却到几点, 连着撞了几次)`；没有记录或记录坏了都按 `(0, 0)`。"""
    until, blocks, _via = _record(root, source)
    return until, blocks


def _record(root: Path, source: str) -> tuple[float, int, str]:
    """`(冷却到几点, 连着撞了几次, 走的哪条路)`；没有记录或记录坏了都按 `(0, 0, VIA_HTTP)`。"""
    try:
        record = json.loads(cooldown_path(root, source).read_text(encoding="utf-8"))
        return float(record["until"]), int(record.get("blocks") or 0), str(record.get("via") or VIA_HTTP)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return 0.0, 0, VIA_HTTP


def _state_for(root: Path, source: str, via: str) -> tuple[float, int]:
    """保留来源在已有传输路径上取得的冷却。"""
    until, blocks, _ = _record(root, source)
    return until, blocks


def paused_until(root: Path, source: str) -> float:
    """来源还在冷却就返回到几点，否则 0。amane 桥那几站在起子进程前按它筛。"""
    until, _ = cooldown_state(root, source)
    return until if until > time.time() else 0.0


def _cooldown(now, blocks, limit, retry=None):
    blocks = min(max(int(blocks), 0), 2**32 - 1)
    if module := native_stream.extension():
        return module.source_cooldown(now, blocks, FIRST_BLOCKED_PAUSE, limit, retry)
    if retry is not None:
        return now + max(0.0, retry), blocks
    return now + min(FIRST_BLOCKED_PAUSE * 2 ** min(blocks, 63), limit), min(2**32 - 1, blocks + 1)


def pause_source(root: Path, source: str, *, refused: bool = False,
                 retry_after: float | None = None, via: str = VIA_HTTP) -> float:
    """按现成的两档把来源停下，返回冷却到几点。

    `refused` 走 403 那一档：先停 `FIRST_BLOCKED_PAUSE`，连着再撞才翻倍，上限是
    `SOURCES[source]['blocked_pause']`，没登记上限的来源按 24 小时。否则走 429 那一档：
    停站方说的 `retry_after` 秒，没说就 15 分钟。amane 桥报的限流与封禁、自写站契约报的
    冷却细档（`SourceTransport.hold`）都从这里进，与 `SourceTransport` 读写同一份记录。
    `via` 是这次请求走的路；记录是另一条路写下的，就从第一档重新数。
    """
    _, blocks = _state_for(root, source, via)
    limit = SOURCES.get(source, {}).get("blocked_pause") or 24 * 3600
    retry = None if refused else float(retry_after if retry_after is not None else 900)
    until, blocks = _cooldown(time.time(), blocks, limit, retry)
    _pause(cooldown_path(root, source), until, blocks, via)
    return until


def _pause(cooldown: Path, until: float, blocks: int = 0, via: str = VIA_HTTP) -> None:
    with _LOCK:
        cooldown.parent.mkdir(parents=True, exist_ok=True)
        cooldown.write_text(json.dumps({"until": max(until, time.time() + 1), "blocks": blocks, "via": via}),
                            encoding="utf-8")


def source_for(url: str) -> str | None:
    return next((name for name, spec in SOURCES.items()
                 if host_under(hostname_of(url), spec["domains"])), None)


def _store(root: Path) -> CredentialStore:
    return CredentialStore(root)


def values_for(root: Path, source: str) -> dict[str, str]:
    if source not in SOURCES:
        raise UserValueError("errors.scrapingAccess.unknownSource")
    credential = _store(root).load("scraping-" + source)
    return dict(credential.values) if credential else {}


def _write_values(root: Path, source: str, values: dict[str, str]) -> None:
    path = _store(root).path_for("scraping-" + source)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(values, handle, ensure_ascii=False)
        if os.name != "nt":
            temporary.chmod(0o600)
        temporary.replace(path)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _refused(response) -> bool:
    """HTTP 客户端这一下是不是被站方拦了：429、403，或回 200 的 Cloudflare 验证页。"""
    from .sources.base import challenge_page

    return response.status in {403, 429} or challenge_page(response.body)


def cookie_jar(values: dict[str, str], source: str) -> http.cookiejar.CookieJar:
    """文本导入复用标准库；过期项、异域项和 CDN 会话项不参与请求。"""
    domain = urlsplit(SOURCES[source]["login"]).hostname or ""
    domain = domain.removeprefix("www.")
    jar = http.cookiejar.MozillaCookieJar()
    text = values.get("cookies_text", "")
    if text:
        path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False) as handle:
                path = handle.name
                handle.write(text)
            jar.load(path, ignore_discard=True, ignore_expires=False)
        except (OSError, http.cookiejar.LoadError) as exc:
            raise UserValueError("errors.scrapingAccess.cookieFileFormat") from exc
        finally:
            if path:
                Path(path).unlink(missing_ok=True)
        for cookie in list(jar):
            if not host_under(cookie.domain.lstrip(".").lower(), (domain,)):
                jar.clear(cookie.domain, cookie.path, cookie.name)
    elif values.get("cookie"):
        text = values["cookie"]
        if "\r" in text or "\n" in text:
            raise UserValueError("errors.scrapingAccess.cookieOneLine")
        parsed = SimpleCookie()
        try:
            parsed.load(text)
        except CookieError as exc:
            raise UserValueError("errors.scrapingAccess.invalidCookieHeader") from exc
        for name, item in parsed.items():
            jar.set_cookie(http.cookiejar.Cookie(
                0, name, item.value, None, False, domain, True, False,
                "/", True, True, None, True, None, None, {}, False))
    return jar


def save(root: Path, source: str, body: dict) -> dict:
    with _LOCK:
        values = values_for(root, source)
        previous_network = "direct" if values.get("network") == "direct" else "peach"
        mode = body.get("network", "direct" if values.get("network") == "direct" else "peach")
        if mode not in {"direct", "peach"}:
            raise UserValueError("errors.scrapingAccess.chooseNetwork")
        if values.get("network") == "proxy" and mode == "peach":
            inherited = peach_proxy.values(root)
            peach_proxy.client_options(root)
            peach_proxy.save(root, inherited)
        values["network"] = mode
        values.pop("proxy", None)
        _save_api_key(root, source, values, body)
        if body.get("revoke"):
            values.pop("cookie", None)
            values.pop("cookies_text", None)
        elif body.get("cookie") or body.get("cookies_text"):
            if not SOURCES[source].get("cookie"):
                raise UserValueError("errors.scrapingAccess.cookieNotAccepted")
            if body.get("cookie") and body.get("cookies_text"):
                raise UserValueError("errors.scrapingAccess.cookieOneMethod")
            supplied = {name: str(body.get(name) or "") for name in ("cookie", "cookies_text")}
            if sum(map(len, supplied.values())) > 256 * 1024:
                raise UserValueError("errors.scrapingAccess.cookieTooLarge")
            if not list(cookie_jar(supplied, source)):
                raise UserValueError("errors.scrapingAccess.noValidCookie")
            values.update(supplied)
            # 新 Cookie 多半是为了解开 403 才换的；冷却记的是旧 Cookie 撞出来的账，别让它压着新的等到期。
            cooldown_path(root, source).unlink(missing_ok=True)
        _write_values(root, source, values)
        if mode != previous_network:
            cooldown_path(root, source).unlink(missing_ok=True)
    return describe(root, source)


def scraping_settings_revision(root: Path, source: str) -> tuple[int, int, int] | None:
    """打开登录窗时记录本机凭据文件版本，保存或撤销时原子替换会更新版本。"""
    return _store(root).revision("scraping-" + source)


def save_captured_scraping_session(root: Path, source: str, cookies_text: str,
                                   revision: tuple[int, int, int] | None) -> bool:
    with _LOCK:
        if scraping_settings_revision(root, source) != revision:
            return False
        save(root, source, {"cookies_text": cookies_text})
    return True


def _save_api_key(root, source, values, body):
    if body.get("revoke"):
        if values.pop("api_key", None):
            cooldown_path(root, source).unlink(missing_ok=True)
        return
    key = body.get("api_key")
    if key is None or key == "":
        return
    if not SOURCES[source].get("api_key") or not isinstance(key, str):
        raise UserValueError("errors.westernCatalog.invalidKey")
    key = key.strip()
    if not 1 <= len(key) <= 512 or any(not 33 <= ord(char) <= 126 for char in key):
        raise UserValueError("errors.westernCatalog.invalidKey")
    values["api_key"] = key
    cooldown_path(root, source).unlink(missing_ok=True)


def describe(root: Path, source: str) -> dict:
    values = values_for(root, source)
    until = paused_until(root, source)
    if module := native_stream.extension():
        flags = module.source_public(source, values.get("network") == "direct",
                                     bool(values.get("cookie") or values.get("cookies_text")),
                                     until, bool(values.get("api_key")) if source in KEY_SOURCES else None)
        return {"source": source, **coded("label", SOURCES[source]["label"]),
                "login": SOURCES[source]["login"], "accepts_cookie": bool(SOURCES[source].get("cookie")), **flags}
    key_status = {"accepts_api_key": True, "api_key_saved": bool(values.get("api_key"))} if source in KEY_SOURCES else {}
    return {"source": source, **coded("label", SOURCES[source]["label"]),
            "login": SOURCES[source]["login"], "accepts_cookie": bool(SOURCES[source].get("cookie")),
            "browser_login": source == "fc2cmadb",
            "network": "direct" if values.get("network") == "direct" else "peach",
            "cookie_saved": bool(values.get("cookie") or values.get("cookies_text")),
            **key_status,
            "cooldown_until": until or None}


def source_checks(root: Path, source: str) -> dict:
    """逐站最近一次连接与解析结果；不包含请求地址、正文或凭据。"""
    if source not in SOURCES:
        return {}
    try:
        path = Path(root) / f"source-check-{source}.json"
        if path.stat().st_size > 16384:
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            return {}
        result = {}
        for stage in ("connection", "metadata"):
            record = value.get(stage)
            if not isinstance(record, dict):
                continue
            clean = {"ok": record.get("ok") is True,
                     "kind": record.get("kind") if record.get("kind") in ("ok", "auth", "unavailable", "not_found") else "unavailable",
                     "reason": record.get("reason") if isinstance(record.get("reason"), str) and len(record["reason"]) <= 64 else "unexpected",
                     "status": record.get("status") if type(record.get("status")) is int and 100 <= record["status"] <= 599 else 0}
            for key in ("checked_at", "last_success_at", "elapsed_s"):
                raw = record.get(key)
                if isinstance(raw, bool) or raw is None:
                    continue
                try:
                    if isinstance(raw, str) and key != "elapsed_s":
                        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                        number = moment.replace(tzinfo=timezone.utc).timestamp() if moment.tzinfo is None else moment.timestamp()
                    else:
                        number = float(raw)
                    if math.isfinite(number) and number >= 0:
                        clean[key] = number
                except (ValueError, TypeError, OverflowError, OSError):
                    pass
            if "checked_at" in clean:
                result[stage] = clean
        return result
    except (OSError, ValueError):
        return {}


def record_source_check(root: Path, source: str, stage: str, record: dict) -> None:
    """保存脱敏状态，保留连接检查与元数据解析的独立时间戳。"""
    if source not in SOURCES or stage not in {"connection", "metadata"}:
        return
    allowed = {"ok", "kind", "reason", "status", "elapsed_s", "checked_at"}
    with _LOCK:
        state = source_checks(root, source)
        clean = {key: value for key, value in record.items() if key in allowed}
        if stage == "metadata":
            clean["last_success_at"] = record.get("checked_at") if record.get("ok") else state.get(stage, {}).get("last_success_at")
        state[stage] = clean
        try:
            atomic_write_text(Path(root) / f"source-check-{source}.json",
                              json.dumps(state, ensure_ascii=False), mode=0o600)
        except OSError:
            LOGGER.warning("Diagnostics record for source %s was not saved", source)


#: 后台采集浏览器的模式（ADR-0065 的窗口回退与无窗口两种），存在凭据根下，跟 profile 同一台机器。
BROWSER_MODE_FILE = "scraping-browser.json"
#: `window`：窗口留在屏幕外，自动过不了的验证等人从任务栏点开再点；`headless`：不创建窗口，过不了就冷却。
BROWSER_MODES = ("window", "headless")


def browser_mode(root: Path) -> str:
    """这台机器后台采集浏览器用哪种模式；没设过、读不出来都按 `window`。"""
    try:
        value = json.loads((Path(root) / BROWSER_MODE_FILE).read_text(encoding="utf-8")).get("mode")
    except (OSError, ValueError, AttributeError):
        return BROWSER_MODES[0]
    return value if value in BROWSER_MODES else BROWSER_MODES[0]


def save_browser_mode(root: Path, mode: str) -> str:
    """改后台采集浏览器的模式；正在跑的浏览器在下一条请求时按新模式重开。"""
    if mode not in BROWSER_MODES:
        raise UserValueError("errors.scrapingAccess.browserModeInvalid", {"choices": "/".join(BROWSER_MODES)})
    Path(root).mkdir(parents=True, exist_ok=True)
    atomic_write_text(Path(root) / BROWSER_MODE_FILE, json.dumps({"mode": mode}), mode=0o600)
    return mode


def client_for(root: Path, source: str, *, session: bool = False, **kwargs) -> httpx.Client:
    values = values_for(root, source)
    network = {"trust_env": False} if values.get("network") == "direct" else peach_proxy.client_options(root)
    options = {**network, "follow_redirects": True,
               "headers": {"User-Agent": USER_AGENT}}
    if session:
        options["cookies"] = cookie_jar(values, source)
    options.update(kwargs)
    return httpx.Client(**options)


def _javdb_web_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in JAVDB_WEB_HOSTS


def _javdb_login_required(response, requested_url: str) -> bool:
    from .metadata import auth_wall, reason_blames_credentials

    url = response.url or requested_url
    return _javdb_web_url(url) and reason_blames_credentials(
        auth_wall(status_code=response.status, final_url=url, body=response.body))


def _rate_limit_until(retry_after: str, now: float) -> float:
    """Retry-After 支持秒数和 HTTP 日期，缺失时按 15 分钟冷却。"""
    try:
        return _cooldown(now, 0, 0, max(0, int(retry_after)))[0]
    except (ValueError, OverflowError):
        try:
            return parsedate_to_datetime(retry_after).timestamp()
        except (ValueError, TypeError, OverflowError):
            return now + 900


def _redirect_headers(request, status, https, allowed, cross_origin):
    if module := native_stream.extension():
        try:
            strip, get = module.source_redirect(https, allowed, cross_origin, status, list(request.headers))
        except ValueError as error:
            raise UserValueError(str(error)) from error
        return {k: v for i, (k, v) in enumerate(request.headers.items()) if i not in strip}, get
    if not https:
        raise UserValueError("errors.scrapingAccess.redirectNotHttps")
    if not allowed:
        raise UserValueError("errors.scrapingAccess.redirectOutsideSource")
    private = {"cookie", "authorization", "host", "apikey", "proxy-authorization"}
    return {k: v for k, v in request.headers.items() if not cross_origin or k.lower() not in private}, status == 303


class SourceTransport:
    """公开采集按来源复用连接池；登录会话由特定来源消费者显式建立。"""

    def __init__(self, secrets_root: Path, *, max_requests: int = 0,
                 max_bytes: int = 0, max_seconds: float = 0, allow_browser: bool = False,
                 redirect_hosts: frozenset[str] | None = None, javdb_account_fallback: bool = False):
        self.root = secrets_root
        self.redirect_hosts = redirect_hosts
        self.javdb_account_fallback = javdb_account_fallback
        self._javdb_cookie_key: bytes | None = None
        self._javdb_cookie_rejected = False
        self.transports: dict[str | None, HttpxTransport] = {}
        self.max_requests, self.max_bytes = max_requests, max_bytes
        from .processing_control import deadline_after
        self.deadline = deadline_after(max_seconds) if max_seconds else 0
        self.requests = self.bytes = 0

    def __call__(self, request: HttpRequest, timeout: float, max_bytes: int):
        from .task_control import operation
        with operation():
            response = self._controlled_request(request, timeout, max_bytes)
            if (not self._javdb_fallback_request(request) or sends_cookie("javdb")
                    or not _javdb_login_required(response, request.url)):
                return response
            return self._javdb_retry(request, timeout, max_bytes, response)

    def _javdb_fallback_request(self, request: HttpRequest) -> bool:
        return self.javdb_account_fallback and request.method == "GET" and _javdb_web_url(request.url)

    def _javdb_retry(self, request, timeout, max_bytes, anonymous):
        values = values_for(self.root, "javdb")
        cookie = values.get("cookie") or values.get("cookies_text")
        if not cookie:
            return anonymous
        key = hashlib.sha256(cookie.encode()).digest()
        if key != self._javdb_cookie_key:
            previous = self.transports.pop("javdb:account", None)
            if isinstance(previous, HttpxTransport):
                previous.close()
            self._javdb_cookie_key = key
            self._javdb_cookie_rejected = False
        if self._javdb_cookie_rejected:
            return anonymous
        _JAVDB_ACCOUNT_LIMITER.wait(request.url)
        # 订阅的缓存验证器来自上次响应，进入账号会话时重新读取正文。
        headers = {name: value for name, value in request.headers.items()
                   if name.lower() not in {"if-none-match", "if-modified-since"}}
        with with_account():
            result = self._controlled_request(HttpRequest("GET", request.url, headers), timeout, max_bytes)
        self._javdb_cookie_rejected = _javdb_login_required(result, request.url)
        return result

    def _controlled_request(self, request: HttpRequest, timeout: float, max_bytes: int):
        for _ in range(6):
            from .processing_control import checkpoint
            checkpoint('network')
            from .processing_traffic import CURRENT, download_route
            if CURRENT.get() is None:
                response = self._request(request, timeout, max_bytes)
            else:
                source = source_for(request.url)
                direct = bool(source and values_for(self.root, source).get('network') == 'direct')
                options = {'trust_env': False} if direct else peach_proxy.client_options(self.root)
                with download_route(bool(options.get('proxy') or options.get('trust_env', True))):
                    response = self._request(request, timeout, max_bytes)
            if response.status not in {301, 302, 303, 307, 308} or not response.headers.get("location"):
                return response
            target = urljoin(request.url, response.headers["location"])
            target_url = urlsplit(target)
            cross_origin = target_url.netloc != urlsplit(request.url).netloc
            allowed = self.redirect_hosts is None or target_url.hostname in self.redirect_hosts
            headers, get = _redirect_headers(request, response.status, target_url.scheme == "https",
                                             allowed and target_url.username is None, cross_origin)
            if self._javdb_fallback_request(request) and sends_cookie("javdb") and not _javdb_web_url(target):
                raise UserValueError("errors.scrapingAccess.redirectOutsideSource")
            module = KEY_SOURCES.get(source_for(request.url))
            if module is not None:
                keyed = any(k.lower() in {"apikey", "authorization"} for k in request.headers)
                if (keyed and cross_origin) or not module.allowed_image_url(target):
                    raise UserValueError("errors.westernCatalog.redirect", {"source": module.LABEL})
            request = HttpRequest("GET" if get else request.method, target, headers, None if get else request.body)
        raise UserValueError("errors.scrapingAccess.tooManyRedirects")

    def exhausted(self) -> str:
        """本趟预算到顶时返回那一句说明的 code（`BUDGET_SPENT` 的值），没到顶返回空串。

        到顶之后这个传输再也发不出请求，调用方据此整趟停下，不必逐项去撞同一句话。"""
        if module := native_stream.extension():
            left = self.deadline - time.monotonic() if self.deadline else None
            kind = module.source_budget((self.requests, self.bytes), (self.max_requests, self.max_bytes), left)
            return BUDGET_SPENT[kind] if kind else ''
        if self.max_requests and self.requests >= self.max_requests:
            return BUDGET_SPENT['requests']
        if self.deadline and self.deadline <= time.monotonic():
            return BUDGET_SPENT['seconds']
        if self.max_bytes and self.bytes >= self.max_bytes:
            return BUDGET_SPENT['bytes']
        return ''

    def _request(self, request: HttpRequest, timeout: float, max_bytes: int):
        """闸门到顶的三句话都写「本趟」和「再跑一次接着采」：这三条按任务重新计数，
        读的人要据以决定的是「现在重跑一遍」，不是去查哪里还有配额。"""
        source = source_for(request.url)
        if source == "javbus":
            # 中文作品解析与连接检查共用语言偏好，封面请求也遵循来源策略。
            headers = {key: value for key, value in request.headers.items() if key.lower() != "accept-language"}
            request = HttpRequest(request.method, request.url,
                                  {**headers, "Accept-Language": "zh-CN,zh;q=0.9"}, request.body)
        spent = self.exhausted()
        if spent:
            raise SourceBudgetExhausted(spent)
        if self.deadline:
            timeout = min(timeout, self.deadline - time.monotonic())
            if timeout <= 0:
                raise SourceBudgetExhausted(BUDGET_SPENT['seconds'])
        if self.max_bytes:
            max_bytes = min(max_bytes, self.max_bytes - self.bytes - 1)
        key = source or hashlib.sha256(hostname_of(request.url).encode()).hexdigest()
        cooldown = cooldown_path(self.root, key)
        # 冷却属于来源，保留升级前已经记录的停止时间。
        via = VIA_HTTP
        until, blocks = _state_for(self.root, key, via)
        if until > time.time():
            raise _paused(source, "coolingDown", until)
        transport_key = "javdb:account" if self._javdb_fallback_request(request) and sends_cookie("javdb") else source
        if transport_key not in self.transports:
            self.transports[transport_key] = self._transport_for(source)
        self.requests += 1
        try:
            response = self.transports[transport_key](request, timeout, max_bytes)
        except httpx.TimeoutException:
            raise
        except httpx.HTTPError:
            raise httpx.TransportError(Said("labels.scrapingAccess.unreachable")) from None
        self.bytes += len(response.body)
        self._record_response(source, request, response, cooldown, blocks, via)
        return response

    def _record_response(self, source, request, response, cooldown, blocks, via):
        if response.status == 429:
            until = _rate_limit_until(response.headers.get("retry-after", ""), time.time())
            _pause(cooldown, until, blocks, via)
            raise _paused(source, "rateLimited", until)
        self._refuse(source, request.url, response, cooldown, blocks, via)
        blocked_pause = SOURCES.get(source or "", {}).get("blocked_pause")
        if response.status == 403 and blocked_pause and not (
                self._javdb_fallback_request(request) and _javdb_login_required(response, request.url)):
            until, blocks = _cooldown(time.time(), blocks, blocked_pause)
            _pause(cooldown, until, blocks, via)
            # 裸 403 分不清原因：请求太频繁、出口被拦，或贴过的 Cookie（`cf_clearance`）过期都会这样回。
            # 只在这次真带了 Cookie 时把它列为可能之一，没带就不让人去贴；要登录、要过验证各有自己的报错。
            values = values_for(self.root, source)
            sent = sends_cookie(source) and bool(values.get("cookie") or values.get("cookies_text"))
            raise _paused(source, "refusedCookie" if sent else "refused", until)
        if source and response.status < 400 and _refused(response):
            from .sources.base import FailureReason
            pause_source(self.root, source, refused=True)
            raise SourceRefused("errors.scrapingAccess.verificationRequired", {}, FailureReason.CLOUDFLARE_CHALLENGE.value)
        if blocked_pause and response.status >= 500:
            until = pause_source(self.root, source, retry_after=300)
            raise _paused(source, "coolingDown", until)
        if blocks and response.status < 400:
            # 这一趟通了，封已经解除：清掉记录，下次撞上从最短的一档重新起算。
            cooldown.unlink(missing_ok=True)

    @staticmethod
    def _refuse(source: str | None, url: str, response, cooldown: Path, blocks: int, via: str) -> None:
        """回的是拒绝这个出口的说明页（地区限制、出口封禁）就记冷却并抛 `SourceRefused`。

        状态码多半是 200，交给调用方只会被读成「这一页解不出东西」或「站上没有」。两种都是换一部片
        问结果不变，整站停下。地区限制要换出口才会变，用户改完代理不该再等一整天，所以固定停
        `FIRST_BLOCKED_PAUSE`、不往上翻倍；封禁和 403 一样按次翻倍到 `blocked_pause`。
        """
        from .sources.base import FailureReason, account_suspension, refusal_page

        label = SOURCES.get(source or "", {}).get("label") or hostname_of(url)
        suspended, resume = account_suspension(response.body)
        if suspended:
            # 停的是登录账号，换出口没用：按页面写的恢复时刻停（读不出就停 6 小时），不往封禁那档翻倍。
            now = time.time()
            until = min(max(resume or now + 6 * 3600, now + FIRST_BLOCKED_PAUSE), now + 7 * 86400)
            _pause(cooldown, until, blocks, via)
            raise SourceRefused("errors.scrapingAccess.accountSuspended",
                                {"label": label, "time": resume_phrase(until, now)},
                                FailureReason.ACCOUNT_SUSPENDED.value)
        reason = refusal_page(response.body)
        if reason is None:
            return
        if reason is FailureReason.GEO_RESTRICTED:
            _pause(cooldown, time.time() + FIRST_BLOCKED_PAUSE, blocks, via)
            raise SourceRefused("errors.scrapingAccess.geoRestricted",
                                {"label": label, "minutes": FIRST_BLOCKED_PAUSE // 60}, reason.value)
        limit = SOURCES.get(source or "", {}).get("blocked_pause") or 24 * 3600
        until, blocks = _cooldown(time.time(), blocks, limit)
        _pause(cooldown, until, blocks, via)
        raise SourceRefused("errors.scrapingAccess.ipBanned", {"label": label}, reason.value)

    def hold(self, source: str, action: str) -> None:
        """契约报的冷却细档（`SourceFailure.cooldown_action`）写回这个来源的冷却记录。

        `blocked` 按 403 那一档翻倍，`rate_limited` 按 429 那一档；别的值与不在 `SOURCES` 里的来源不记。
        回 200 的验证页（AVBase、JAVten、FC2PPV-DB 的 httpx 那条路）在传输层看不出来，由解析器认出后经
        `SiteSource.holding` 走到这里，与 403 进的是同一份记录。
        """
        if action not in {"blocked", "rate_limited"} or source not in SOURCES:
            return
        pause_source(self.root, source, refused=action == "blocked", via=VIA_HTTP)

    def _transport_for(self, source: str | None):
        if source:
            client = client_for(self.root, source, session=sends_cookie(source), follow_redirects=False)
        else:
            client = httpx.Client(**peach_proxy.client_options(self.root), follow_redirects=False,
                                  headers={"User-Agent": USER_AGENT})
        # 登录检查与自动账号重试需要在发出下一跳前核对主机。
        check_redirect = self.redirect_hosts is not None or (
            source == "javdb" and self.javdb_account_fallback and sends_cookie(source))
        return HttpxTransport(client, owns_client=True, follow_redirects=not check_redirect)

    def renew(self):
        self.close()

    def close(self):
        # 关闭本轮拥有的 HTTP 连接池。
        for transport in self.transports.values():
            if isinstance(transport, HttpxTransport):
                transport.close()
        self.transports.clear()
