"""一次预览和确认，保存可选遥测的授权与回执。"""
from __future__ import annotations

import logging

from filelock import Timeout

from . import library_sharing, native_stream, product_usage
from .user_messages import UserValueError

_LOG = logging.getLogger(__name__)


def snapshot(library, seed):
    return {"library": library_sharing.snapshot(library.config), "metadata": seed.snapshot(),
            "product_usage": product_usage.snapshot(library.config)}


def _changes(current, enabled):
    usage = current['product_usage']
    research = current['library']
    stale = research.get('consent_state') == 'needs-consent'
    if module := native_stream.extension():
        return module.sharing_changes(enabled, (usage['enabled'], usage['available']),
                                      (research['enabled'], stale), current['metadata']['enabled'])
    if enabled and not usage['available']:
        return None
    return [key for key in ('product_usage', 'library', 'metadata')
            if current[key]['enabled'] != enabled or key == 'library' and not enabled and stale]


def save(library, seed, body):
    enabled = body.get("enabled")
    if type(enabled) is not bool or (enabled and body.get("consent") is not True):
        raise UserValueError("errors.seedSharing.invalidChoice")
    failed = []
    # 两份预览要在任何写入前一起校验，期间不能被其他预览或设置请求替换。
    with library._lock, seed._mutex:
        services = (("library", library), ("metadata", seed))
        for key, service in services:
            preview = body.get(key)
            draft = {"enabled": enabled, "consent": body.get("consent")}
            if isinstance(preview, dict):
                draft.update(preview_token=preview.get("token"), schema=preview.get("schema"))
            service.validate_choice(draft)

        current = snapshot(library, seed)
        changes = _changes(current, enabled)
        if changes is None:
            return {**current, "failed": ["product_usage"]}
        # 即使关闭时本来就没有写入，先前的两份预览也不能再授权。
        library._preview = seed._preview = None
        if "product_usage" in changes:
            try:
                product_usage.save(library.config, enabled)
            except (OSError, Timeout):
                _LOG.exception("Could not save the product usage choice")
                failed.append("product_usage")
        for key, service in services:
            if key not in changes:
                continue
            try:
                service._save_valid_choice(enabled)
            except (OSError, Timeout):
                _LOG.exception("Could not save community sharing choice for %s", key)
                failed.append(key)
        return {**snapshot(library, seed), "failed": failed}
