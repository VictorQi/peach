"""在扫描和来源之间保留账本编号，单独选择站点认可的商品写法。"""
from __future__ import annotations

import re

from . import catalog_rules as rules, native_stream

_PREFIXED = re.compile(r'[0-9]{3}[A-Z]{2,8}-[0-9]{2,5}', re.ASCII)


def release_code_from_filename(name, *, patterns=()):
    """完整的标准号交给 Rust。用户规则、特殊厂牌和片名中的候选沿用编目规则。"""
    text = str(name or '').strip()
    if not patterns and len(text) <= 4096 and '-' in text and (module := native_stream.extension()):
        stem = rules._ASSET_EXTENSION.sub('', rules._filename_code_input(text))
        if not rules._QUALITY_HEAD.match(stem) and (raw := module.release_filename(stem)):
            canonical = rules.normalise_code_key(raw)
            if rules.is_jav_code(canonical):
                return canonical
    return rules.release_code_from_filename(name, patterns=patterns)


_DOWNLOAD_TOKEN = re.compile(
    r'(?<![A-Z0-9])((?:[0-9]{3})?[A-Z]{2,8})[-_]([0-9]{2,5})([A-Z]{0,2})(?![A-Z0-9])', re.I | re.ASCII)


def _download_marker(label):
    return label.lstrip('0123456789').upper() in {
        'CD', 'DVD', 'VOL', 'DISC', 'DISK', 'HD', 'FHD', 'UHD', 'SD', 'MP', 'MKV', 'AVI', 'WEB', 'REMUX', 'BLURAY',
    }


def _download_candidates(tokens):
    for label, digits, suffix in tokens:
        if _download_marker(label):
            continue
        code = rules.release_code_from_text(f'{label}-{digits}')
        if code:
            yield code, suffix.upper(), rules.LABEL_SUFFIXES.get(label.upper()) == suffix.upper()


def download_filename(name):
    """文件名里的版次与站点给出的商品号分开判定。保留三位前缀与登记厂牌的尾字母。"""
    base = release_code_from_filename(name)
    if not isinstance(name, str) or len(name) > 4096:
        return base
    stem = rules._ASSET_EXTENSION.sub('', rules._filename_code_input(name))
    tokens = _DOWNLOAD_TOKEN.findall(stem)
    if not any(suffix for _, _, suffix in tokens):
        return base
    whole = _DOWNLOAD_TOKEN.fullmatch(stem)
    if whole and _download_marker(whole[1]):
        return None
    if not base:
        # 短序号加尾字母可能不符合普通文件名的形状。只重试清理后恰好是一个完整编号的文件。
        if not whole or not rules._ASSET_EXTENSION.search(name):
            return None
        label, digits, _ = tokens[0]
        base = rules.release_code_from_text(f'{label}-{digits}')
        if not base:
            return None
    candidates = []
    for code, suffix, registered in _download_candidates(tokens):
        if registered:
            if base == code:
                base += suffix
            code += suffix
            suffix = ''
        candidates.append((code, suffix))
    if module := native_stream.extension():
        return module.download_filename(base, candidates)
    found = set()
    for code, suffix in candidates:
        full = code + suffix if code[:3].isdigit() else code
        if base in (code, full):
            found.add(full)
        elif len(candidates) > 1:
            return None
    return next(iter(found), base) if len(found) <= 1 else None


def supplied_product(value: object) -> str | None:
    """站点明确给出的商品号单独判定，不拼接标题或猜测文件名。"""
    raw = value.strip() if isinstance(value, str) else ''
    if not re.fullmatch(r'[A-Za-z0-9_-]{2,80}', raw):
        return None
    if raw.upper().startswith('FC2'):
        product = re.fullmatch(r'FC2[-_]?(?:PPV[-_]?)?([0-9]{5,})', raw, re.I)
        if not product:
            return None
        return 'FC2-PPV-' + product[1]
    code = rules.normalise_code_key(raw)
    if not rules.is_jav_code(code) or not rules.same_release_code(rules.release_code_from_product(code), code):
        return None
    return code


def content_matches(code, content_id, publisher):
    """DMM 和 r18.dev 的商品号必须独立对得上。另有发行编号时两者都要核对。"""
    if not isinstance(content_id, str) or not re.fullmatch(r'[A-Za-z0-9_]{1,80}', content_id):
        return False
    if publisher not in (None, ''):
        if not isinstance(publisher, str):
            return False
        # SOD 的特典版附带正片，按来源既有规则归到通常版。
        if content_id.lower().endswith('v') and publisher.upper().endswith('-V'):
            publisher = publisher[:-2]
        if not rules.same_release_code(code, publisher):
            return False
    key = str(code or '').strip().upper()
    if module := native_stream.extension():
        accepted = module.release_content(key, content_id)
        if accepted is not None:
            return accepted
    else:
        shape = re.fullmatch(r'([0-9]{3})?([A-Z]{2,8})-?([0-9]{1,5})([A-Z]{0,2})', key)
        if shape:
            prefix, letters, digits, suffix = shape.groups()
            issuer = prefix or r'(?:h_[0-9]+|[0-9]+)?'
            serial = rules.code_serial_pattern(letters, digits)
            ending = suffix or 'v?'
            return bool(re.fullmatch(issuer + letters + serial + ending, content_id, re.ASCII | re.I))
    from .metadata import identifies_code
    return identifies_code(code, {'content_id': content_id})


def avbase_alias(code):
    """短号仅作同一站点的搜索词，不参与账本、封面或目录归并。"""
    if module := native_stream.extension():
        return module.release_alias(code)
    return code[3:] if _PREFIXED.fullmatch(code) else None


def avbase_product_code(code, filename):
    """文件名里的五位分卷商品号可能比账本规范号多一个零。手工改号后不再沿用。"""
    if not code or not filename or not code[:3].isdigit() or len(filename) > 4096:
        return code
    if '/' in filename or '\\' in filename:
        return code
    match = _PREFIXED.match(filename.upper())
    if not match or (match.end() < len(filename) and filename[match.end()] not in '-_. '):
        return code
    raw = match.group()
    if raw == code or len(raw) <= len(code) or rules.normalise_code_key(raw) != code:
        return code
    if release_code_from_filename(filename) != code:
        return code
    if module := native_stream.extension():
        return module.release_product(code, raw)
    return raw
