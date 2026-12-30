"""用户自配 Torznab 索引器：有界请求、候选筛选与质量排序。

XML 模型由 torznab 解析；请求、凭据与番号判据由 Peach 管理。只用 torznab 的解析器：它自带的
requests 请求层没有响应大小上限，异常里还可能带上含 apikey 的完整 URL。搜索只返回候选，
下载由用户逐条提交现有云下载入口。配置以一份本机凭据文件原子保存。

OneJAV 一类索引器只给种子文件、不给磁力与 infohash：这类条目经索引器自己的下载代理
取回种子，按 bencode2 解码后对 info 字典求 SHA-1，换成磁力候选。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from collections import Counter, OrderedDict
from copy import deepcopy
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError, fromstring

import bencode2
import httpx
from .endpoint_labels import endpoint_label
from .task_retry import transient_delay
from torznab.exceptions import TorznabAPIError
from torznab.parser import parse_capabilities, parse_torznab

from .catalog_rules import (
    DIGIT_LABEL_PATTERN, UNCENSORED_EDITIONS, is_repost_site_label, jav_edition_badges, same_release_code,
)
from .coded_text import Said, coded, parallel
from .catalog_vocabulary import CHINESE_SUBTITLES, RESOURCE_CHINESE_SUBTITLES
from . import native_stream
from .downloads import normalise_info_hash, parse_magnet
from .release_codes import release_code_from_filename, supplied_product
from .jav_editions import bonus_pattern
from .follow_secrets import CredentialError, CredentialStore
from .feeds import scan_code
from .user_messages import UserValueError, nested_message

CREDENTIAL = "resource-indexers"
MAX_INDEXERS = 4
MAX_BYTES = 2 * 1024 * 1024
MAX_RESULTS = 5
MAX_ITEMS = 100
#: 每个索引器每轮最多取几份种子：只取番号、体积、做种都已对上的条目。
MAX_TORRENTS = 6
MAX_TORRENT_BYTES = 8 * 1024 * 1024


def endpoint(value: object) -> str:
    """API 地址不携带查询参数或凭据；允许用户部署在回环和局域网。"""
    text = str(value or "").strip()
    try:
        url = urlsplit(text)
        port = url.port
    except ValueError:
        raise UserValueError("errors.resourceSearch.invalidEndpoint") from None
    if (len(text) > 2048 or url.scheme not in ("http", "https") or not url.hostname
            or url.username is not None or url.password is not None or url.query or url.fragment
            or any(char.isspace() for char in text) or port == 0):
        raise UserValueError("errors.resourceSearch.endpointFormat")
    return text


def _index_version(revision):
    return hashlib.sha256(repr(revision).encode()).hexdigest()


def _index_fields(row):
    if not isinstance(row, dict):
        raise UserValueError("errors.resourceSearch.indexerNotObject")
    if not isinstance(row.get('key'), str):
        raise UserValueError("errors.resourceSearch.invalidIndexerKey")
    if not isinstance(row.get("name", ""), str):
        raise UserValueError("errors.resourceSearch.invalidIndexerName")
    if not isinstance(row.get("api_key", ""), str):
        raise UserValueError("errors.resourceSearch.invalidApiKey")
    if not isinstance(row.get('url'), str) or any(
            type(row.get(key, False)) is not bool for key in ('enabled', 'clear_api_key')):
        raise UserValueError("errors.resourceSearch.invalidIndexerOptions")
    value = row.get("api_key", "").strip()
    if len(value) > 512 or any(char.isspace() for char in value):
        raise UserValueError("errors.resourceSearch.invalidApiKey")
    return row['key'], row.get('name', '').strip(), endpoint(row["url"]), value


def _retained(fields):
    if module := native_stream.extension():
        try:
            return module.indexer_retain(fields)
        except ValueError as error:
            if str(error) == 'name':
                raise UserValueError("errors.resourceSearch.invalidIndexerName") from error
            raise UserValueError("errors.resourceSearch.invalidIndexerKey") from error
    seen, keep = set(), []
    for key, length, same, clear, filled in fields:
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,48}', key) or key in seen:
            raise UserValueError("errors.resourceSearch.invalidIndexerKey")
        if length > 80:
            raise UserValueError("errors.resourceSearch.invalidIndexerName")
        seen.add(key)
        keep.append(same and not clear and not filled)
    return keep


def _updated_indexers(rows, previous):
    if not isinstance(rows, list) or len(rows) > MAX_INDEXERS:
        raise UserValueError("errors.resourceSearch.tooManyIndexers", {"max": MAX_INDEXERS})
    parsed = [_index_fields(row) for row in rows]
    retained = _retained([
        (key, len(name), previous.get(key, {}).get('url') == url, row.get('clear_api_key', False), bool(value))
        for row, (key, name, url, value) in zip(rows, parsed, strict=True)])
    saved = []
    names = [name for _, name, _, _ in parsed]
    for row, (key, name, url, value), reuse in zip(rows, parsed, retained, strict=True):
        if not name:
            name = endpoint_label(url, [*names, *(item["name"] for item in saved)])
        if reuse:
            value = previous[key].get("api_key", "")
        saved.append(dict(key=key, name=name, url=url, api_key=value, enabled=row.get("enabled", False)))
    return saved


class Indexers:
    def __init__(self, credentials: CredentialStore):
        self.credentials = credentials

    def load(self) -> list[dict]:
        try:
            credential = self.credentials.load(CREDENTIAL)
            rows = json.loads(credential.values.get("indexers", "[]")) if credential else []
            if not isinstance(rows, list) or len(rows) > MAX_INDEXERS:
                raise ValueError
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("key"), str):
                    raise ValueError
                if not isinstance(row.get("name"), str) or type(row.get("enabled")) is not bool:
                    raise ValueError
                if not isinstance(row.get("api_key", ""), str):
                    raise ValueError
                endpoint(row.get("url"))
            _retained([(row['key'], len(row['name']), False, False, False) for row in rows])
            return rows
        except (CredentialError, ValueError, TypeError):
            raise UserValueError("errors.resourceSearch.unreadableConfig") from None

    def public(self) -> dict:
        revision = self.credentials.revision(CREDENTIAL)
        rows = self.load()
        if revision != self.credentials.revision(CREDENTIAL):
            raise UserValueError("errors.resourceSearch.indexersChanged", status_code=409)
        return {"indexers": [
            {name: row[name] for name in ("key", "name", "url", "enabled")}
            | {"api_key_set": bool(row.get("api_key"))}
            for row in rows], "max_indexers": MAX_INDEXERS, "revision": _index_version(revision)}

    def save(self, body: dict) -> dict:
        revision = self.credentials.revision(CREDENTIAL)
        if not isinstance(body, dict):
            raise UserValueError('errors.resourceSearch.invalidIndexerOptions')
        if 'revision' in body and body['revision'] != _index_version(revision):
            raise UserValueError('errors.resourceSearch.indexersChanged', status_code=409)
        current = self.load()
        if body.get("action") == "remove_api_key":
            target = next((item for item in current if item["key"] == body.get("key")), None)
            if target is None:
                raise UserValueError("errors.resourceSearch.invalidIndexerKey")
            target["api_key"] = ""
            return self._write(current, revision)
        saved = _updated_indexers(body.get("indexers"), {row['key']: row for row in current})
        return self._write(saved, revision)

    def _write(self, rows, revision):
        if not self.credentials.save_if_unchanged(CREDENTIAL, {"indexers": json.dumps(rows, ensure_ascii=False)}, revision):
            raise UserValueError("errors.resourceSearch.indexersChanged", status_code=409)
        return self.public()


@dataclass(frozen=True)
class Filters:
    min_size: int = 0
    max_size: int = 1024 ** 4
    goal: str = "quality"
    include_bonus: bool = False

    def __post_init__(self):
        if not 0 <= self.min_size <= self.max_size <= 1024 ** 4:
            raise UserValueError("errors.resourceSearch.invalidSizeRange")
        if self.goal not in ("quality", "chinese", "uncensored"):
            raise UserValueError("errors.resourceSearch.invalidGoal")


def qualities(title: str, tags: list[str], code: str) -> dict:
    text = " ".join([title, *tags])
    resolution = next((value for pattern, value in (
        (r"(?i)(?<!\w)(?:4k|2160p|uhd)(?!\w)", 2160),
        (r"(?i)(?<!\w)(?:1080[pi]|fhd)(?!\w)", 1080),
        (r"(?i)(?<!\w)720p(?!\w)", 720)) if re.search(pattern, text)), 0)
    codec = next((value for pattern, value in (
        (r"(?i)\b(?:h[ ._-]?265|x265|hevc)\b", "HEVC"),
        (r"(?i)\b(?:h[ ._-]?264|x264|avc)\b", "AVC"),
        (r"(?i)\bav1\b", "AV1")) if re.search(pattern, text)), "")
    editions = jav_edition_badges(title, code, tags)
    # 来源给的中字属性（JavDB 磁链的 `cnsub`）是 id，不在标签判据里，单独认。
    chinese = CHINESE_SUBTITLES in editions or RESOURCE_CHINESE_SUBTITLES in tags
    return {"resolution": resolution, "codec": codec, "chinese": chinese,
            "uncensored": any(label in UNCENSORED_EDITIONS for label in editions),
            "edition_badges": editions}


_RESOURCE_PRODUCT = re.compile(
    r"(?<![A-Z0-9])(?:FC2[-_]?(?:PPV[-_]?)?[0-9]{5,}|[0-9]{6}[-_][0-9]{2,4}|MKB?D-S[0-9]{2,4}|"
    rf"(?:H_)?[0-9]{{0,4}}(?:{DIGIT_LABEL_PATTERN}|[A-Z]{{2,8}})[-_]?[0-9]{{2,5}}[A-Z]{{0,2}})(?![A-Z0-9])",
    re.I | re.ASCII)
_RESOURCE_MARK = re.compile(r"(?:CD|DISC|DISK|DVD|VOL|PART|PT|HD|FHD|UHD|SD|VR|HEVC|AVC|DTS|WEB|DL|FPS|AAC|PCM|XVID|GB|MB)[-_]?[0-9]{2,5}[A-Z]{0,2}", re.I | re.ASCII)


def _resource_titles(text):
    if module := native_stream.extension():
        return module.resource_titles(text)
    text = re.sub(r'(?<![A-Z0-9])FC2[-_ ]*(?:PPV[-_ ]*)?(\d{5,})(?![A-Z0-9])',
                  r'FC2-PPV-\1', text, flags=re.I | re.ASCII)
    text = re.sub(r'(\d{2,5}[A-Z]{0,2})(?:CD|DISC|DISK|PART|PT)\d{1,2}(?![A-Z0-9])', r'\1', text, flags=re.I | re.ASCII)
    return list(dict.fromkeys(word.upper() for word in _RESOURCE_PRODUCT.findall(text)
                              if not _RESOURCE_MARK.fullmatch(word)))


def _verified_page(source, url, code):
    if source != 'JavBus':
        return False
    try:
        origin = urlsplit(url)
        return (origin.scheme == 'https' and origin.hostname in {'javbus.com', 'www.javbus.com'}
                and same_release_code(origin.path.strip('/'), code))
    except ValueError:
        return False


def _matches_product(raw, code, page, bonus):
    if same_release_code(raw, code) or (bonus and bonus.fullmatch(raw)):
        return True
    if page:
        # JavBus 作品页上已核对过的论坛前缀和 J 尾标不代表新商品。
        mark = re.fullmatch(r'(?:546)?([A-Z]{2,8}[-_]?\d{2,5})J?', raw)
        if mark and (raw.startswith('546') or raw.endswith('J')) and same_release_code(mark[1], code):
            return True
    return False


def resource_identity(title, code, *, source='', url='', bonus=None):
    """显式番号必须全部一致。无番号的标题需要已核对的来源页才能自动选中。"""
    if len(title) > 500:
        return False
    page = _verified_page(source, url, code)
    if page:
        title = title.replace('@SIS001@', ' ')
    products = [raw for raw in _resource_titles(title) if not is_repost_site_label(raw)]
    if products:
        return all(_matches_product(raw, code, page, bonus) for raw in products)
    found = scan_code(title, product=True) or release_code_from_filename(title)
    if found:
        return same_release_code(found, code) or bool(bonus and bonus.fullmatch(found))
    return True if page else None


def query_code(value: object) -> str:
    """资源检索只传完整番号，文件名解析留在本地。"""
    code = supplied_product(value)
    if not code:
        raise UserValueError('errors.resourceSearch.invalidCode')
    return code


def matches_resource_code(title: str, code: str) -> bool:
    return resource_identity(title, code) is True


def resource_compatible(item, code, *, automatic=False, bonus=None, parsed=None):
    """合并或复用缓存前复核可见作品号、链接内名称及磁链身份。"""
    options = {'source': item.get('source'), 'url': str(item.get('source_url') or ''), 'bonus': bonus}
    verdict = resource_identity(str(item.get('name') or ''), code, **options)
    if verdict is False or (automatic and verdict is None):
        return False
    if item.get('protocol', 'magnet') != 'magnet':
        return True
    try:
        parsed = parsed or parse_magnet(str(item.get('uri') or ''))
        if item.get('info_hash') and parsed.info_hash != normalise_info_hash(item['info_hash']):
            return False
        reference = str(item.get('id') or '')
        if reference.startswith('magnet:') and parsed.info_hash != normalise_info_hash(reference[7:]):
            return False
    except ValueError:
        return False
    return not parsed.name or resource_identity(parsed.name, code, **options) is not False


def _entry_hash(item, fetch, code, bonus):
    hashes = set()
    for raw in (item.magnet_url, item.link, item.guid, item.infohash):
        if not raw:
            continue
        try:
            parsed = parse_magnet(raw)
            if parsed.name and resource_identity(parsed.name, code, bonus=bonus) is False:
                return None
            hashes.add(parsed.info_hash)
        except ValueError:
            if str(raw).strip().lower().startswith('magnet:') or raw == item.infohash:
                return None
    if len(hashes) == 1:
        return hashes.pop()
    if not hashes and fetch and item.link:
        return fetch(item.link)
    return None


def torrent_info_hash(data: bytes) -> str:
    """种子文件的 v1 infohash：info 字典编码后的 SHA-1。

    bencode2 拒收键乱序的字典，所以重新编码的字节就是原文，不会算出另一个哈希。
    """
    meta = bencode2.bdecode(data)
    info = meta.get(b"info") if isinstance(meta, dict) else None
    if not isinstance(info, dict):
        raise ValueError("torrent file has no info dictionary")
    return hashlib.sha1(bencode2.bencode(info)).hexdigest()


# 来源报告的数量还要由浏览器精确显示。异常条目不能影响同页其他作品。
MAX_SAFE_COUNT = 2**53 - 1

#: 条目被筛掉的原因。搜索结果为空时据此分开「索引器里没有」和「有，但都不合格」。
REJECT_REASONS = {"code": "labels.resourceSearch.reject.code", "size": "labels.resourceSearch.reject.size",
                  "seeders": "labels.resourceSearch.reject.seeders", "hash": "labels.resourceSearch.reject.hash"}


def candidate(item, indexer: dict, code: str, filters: Filters,
              fetch: Callable[[str], str | None] | None = None,
              rejected: Counter | None = None) -> dict | None:
    """`fetch` 把索引器给的种子下载地址换成 infohash；条目自带磁力或 infohash 时不调用。

    筛掉的条目按 `REJECT_REASONS` 的键计入 `rejected`。
    """
    def reject(reason: str) -> None:
        if rejected is not None:
            rejected[reason] += 1

    title = str(item.title or "")
    bonus = bonus_pattern(code) if filters.include_bonus else None
    if resource_identity(title, code, bonus=bonus) is not True:
        return reject("code")
    if item.size is None or not filters.min_size <= item.size <= filters.max_size:
        return reject("size")
    if type(item.seeders) is not int or not 0 < item.seeders <= MAX_SAFE_COUNT:
        return reject("seeders")
    info_hash = _entry_hash(item, fetch, code, bonus)
    if info_hash is None:
        return reject("hash")
    # 候选只携带规范 hash，索引器返回的 tracker 与 URL 可能含私有 passkey。
    quality = qualities(title, item.tags, code)
    return {"id": info_hash, "info_hash": info_hash,
            "uri": f"magnet:?xt=urn:btih:{info_hash}", "name": title,
            "size": item.size, "seeders": item.seeders,
            "peers": item.peers if type(item.peers) is int and 0 <= item.peers <= MAX_SAFE_COUNT else None,
            "date": str(item.pub_date or "")[:100], "source": indexer["name"],
            "origins": [indexer["name"]], **quality}


def _xml(client: httpx.Client, indexer: dict, params: dict, deadline: float) -> str:
    params = {**params, "apikey": indexer.get("api_key", "")}
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("indexer query timed out")
    with client.stream("GET", indexer["url"], params=params, timeout=min(10, remaining)) as response:
        if response.status_code != 200:
            raise httpx.HTTPStatusError(f"indexer returned HTTP {response.status_code}", request=response.request, response=response)
        content = bytearray()
        for chunk in response.iter_bytes(chunk_size=16384):
            if time.monotonic() > deadline:
                raise TimeoutError("indexer query timed out")
            content.extend(chunk)
            if len(content) > MAX_BYTES:
                raise UserValueError("errors.resourceSearch.responseTooLarge")
    text = bytes(content).decode("utf-8")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise UserValueError("errors.resourceSearch.xmlEntities")
    if fromstring(text).tag not in ("caps", "rss", "error"):
        raise UserValueError("errors.resourceSearch.notTorznab")
    return text


def _torrent_hash(client: httpx.Client, indexer: dict, link: str, deadline: float) -> str | None:
    """经索引器自己的下载代理取种子换 infohash；取不到只丢这一条，不算索引器失败。

    只请求与 API 地址同源的链接：Prowlarr、Jackett 的下载代理都在自己那台机器上，
    别处的地址不替索引器去访问。代理改回磁力的重定向直接取 Location。
    """
    api, target = urlsplit(indexer["url"]), urlsplit(link)
    try:
        same_origin = (api.scheme, api.hostname, api.port) == (target.scheme, target.hostname, target.port)
    except ValueError:
        return None
    remaining = deadline - time.monotonic()
    if not same_origin or remaining <= 0:
        return None
    try:
        with client.stream("GET", link, timeout=min(10, remaining)) as response:
            if response.is_redirect:
                return parse_magnet(response.headers.get("location", "")).info_hash
            if response.status_code != 200:
                return None
            content = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                content.extend(chunk)
                if len(content) > MAX_TORRENT_BYTES or time.monotonic() > deadline:
                    return None
        return torrent_info_hash(bytes(content))
    except (httpx.HTTPError, ValueError):
        return None


def request_failure(error: Exception, *, status: int = 0) -> Said | None:
    """用明确的连接错误或 HTTP 状态说明失败，不显示可能带令牌的请求地址。"""
    if isinstance(error, (httpx.TimeoutException, TimeoutError)):
        return Said('labels.resourceSearch.requestTimedOut')
    if isinstance(error, httpx.TransportError):
        return Said('labels.resourceSearch.connectionFailed')
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
    if status:
        code = {401: 'unauthorized', 403: 'accessDenied', 429: 'rateLimited'}.get(status)
        return Said(f'labels.resourceSearch.{code}') if code else Said('labels.resourceSearch.httpFailure', status=status)
    return None


def _index_candidates(rows, goal):
    def preferred(row):
        return bool(row[goal]) if goal in ('chinese', 'uncensored') else False
    if module := native_stream.extension():
        scores = [(row['info_hash'], row['source'], row['resolution'], row['seeders'], row['size'], preferred(row))
                  for row in rows]
        return [{**rows[index], "origins": origins, "seeders": count}
                for index, count, origins in module.indexer_candidates(scores)]
    found = {}
    for row in rows:
        prior = found.get(row['info_hash'])
        if prior is None:
            found[row['info_hash']] = dict(row)
            continue
        prior["origins"] = sorted(set(prior["origins"] + row["origins"]))
        prior["seeders"] = max(prior["seeders"], row["seeders"])
    return sorted(found.values(), key=lambda row: (
        not preferred(row), -row['resolution'], -row['seeders'], row['size'], row['info_hash']))


class Search:
    """一轮最多四个来源，每源两次查询、至多六份种子；同一进程串行并缓存一分钟。"""
    def __init__(self, *, transport=None, clock=time.monotonic):
        self.transport = transport
        self.clock = clock
        self.lock = threading.Lock()
        self.cache: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()

    def run(self, indexers: list[dict], code: str, filters: Filters, blocked=(), *,
            priority: Callable[[dict], int] | None = None, retry: bool = False) -> dict:
        code = query_code(code)
        active = [row for row in indexers if row.get("enabled") is True]
        if len(active) > MAX_INDEXERS:
            raise UserValueError("errors.resourceSearch.indexerLimitExceeded")
        if not active:
            return {"ok": True, "state": "unavailable", "items": [], "warnings": [],
                    **coded("error", Said("labels.resourceSearch.noIndexer"))}
        if not self.lock.acquire(blocking=False):
            return {"ok": False, "state": "busy", "items": [], "warnings": [],
                    **coded("error", Said("labels.resourceSearch.busy")), "retry_after": 0.0}
        try:
            settings = hashlib.sha256(json.dumps(active, sort_keys=True).encode()).digest()
            key = (settings, code, filters)
            cached = self.cache.get(key)
            if not retry and cached and self.clock() - cached[0] < 60:
                result = cached[1]
            else:
                result = self._search(active, code, filters)
                self.cache[key] = (self.clock(), result)
                self.cache.move_to_end(key)
                while len(self.cache) > 128:
                    self.cache.popitem(last=False)
            excluded = set(blocked)
            items = [row for row in result["items"] if row["info_hash"] not in excluded]
            if priority is not None:
                items = [deepcopy(row) for row in items]
                items.sort(key=priority)
            return deepcopy({**result, "items": items[:MAX_RESULTS]})
        finally:
            self.lock.release()

    def _search(self, indexers: list[dict], code: str, filters: Filters) -> dict:
        found = []
        retry_delays = []
        warnings = []
        failures = []
        retry_sources = []
        rejected: Counter = Counter()
        successful = 0
        deadline = time.monotonic() + 45
        module = native_stream.extension()
        query = module.indexer_query(code) if module else code.removeprefix('FC2-PPV-')
        with httpx.Client(transport=self.transport, follow_redirects=False, trust_env=False) as client:
            for indexer in indexers:
                try:
                    caps = parse_capabilities(_xml(client, indexer, {"t": "caps"}, deadline))
                    search = caps.searching.search if caps.searching else None
                    if not search or not search.available or "q" not in search.supported_params:
                        raise UserValueError("errors.resourceSearch.noCodeSearch")
                    limit = min(MAX_ITEMS, max(1, caps.limits.max or MAX_ITEMS)) if caps.limits else MAX_ITEMS
                    items = parse_torznab(_xml(client, indexer, {
                        "t": "search", "q": query, "cat": "6000", "limit": str(limit)}, deadline))
                    successful += 1
                    budget = [MAX_TORRENTS]

                    def fetch(link: str, indexer=indexer, budget=budget) -> str | None:
                        if budget[0] <= 0:
                            return None
                        budget[0] -= 1
                        return _torrent_hash(client, indexer, link, deadline)
                    for item in items[:MAX_ITEMS]:
                        row = candidate(item, indexer, code, filters, fetch, rejected)
                        if row is None:
                            continue
                        found.append(row)
                except (httpx.HTTPError, TimeoutError, UnicodeError, ParseError, TorznabAPIError) as error:
                    reason = request_failure(error) or Said(
                        'labels.resourceSearch.indexerRejected' if isinstance(error, TorznabAPIError)
                        else 'labels.resourceSearch.invalidResponse' if isinstance(error, (UnicodeError, ParseError))
                        else 'labels.resourceSearch.requestFailed')
                    failures.append(Said('labels.resourceSearch.indexerError', indexer=indexer['name'], error=reason))
                    retry_sources.append(f"indexer:{indexer['key']}")
                    if (delay := transient_delay(error)) is not None:
                        retry_delays.append(delay)
                except ValueError as error:
                    failures.append(Said("labels.resourceSearch.indexerError", indexer=indexer['name'],
                                         error=nested_message(error) if isinstance(error, UserValueError)
                                         else Said('labels.resourceSearch.invalidResponse')))
                    retry_sources.append(f"indexer:{indexer['key']}")
        warnings.extend(failures)

        if not found and rejected:
            # 一条都没留下时说清是哪种「没有」：索引器里有、只是没过筛选，换体积区间或换来源还有救。
            counts = [Said("labels.resourceSearch.rejectedCount", reason=Said(code), count=rejected[key])
                      for key, code in REJECT_REASONS.items() if rejected[key]]
            warnings.append(Said("labels.resourceSearch.allRejected", total=sum(rejected.values()), counts=counts))
        return {"ok": successful > 0, "state": "ready" if successful else "error",
                "retry_after": max(retry_delays) if retry_delays else None,
                "items": _index_candidates(found, filters.goal), "warnings": warnings, **parallel("warning", warnings),
                "warning_sources": retry_sources + [""] * (len(warnings) - len(retry_sources)),
                "retry_sources": retry_sources,
                "rejected": dict(rejected), "failures": failures,
                **coded("error", "" if successful else Said("labels.resourceSearch.allFailed"))}
