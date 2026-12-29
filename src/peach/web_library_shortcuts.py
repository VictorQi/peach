"""收藏与命名筛选；偏好保存在当前 profile，同一事务内按动作修改。"""
from __future__ import annotations

import json
import time
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import interface_text, native_stream
from .catalog_rules import solo_performer_clause
from .library_favorites import KEY, favorite_entry, favorite_entries, favorite_entities
from .profiles import DEFAULT_PROFILE_ID, begin_profile_edit, read_settings
from .user_messages import UserValueError
from .web_catalog import VISIBLE_CATALOG_ASSET, entity_ref, q_items

QUERY_KEYS = frozenset({"loc", "creator", "studio", "owner", "tag", "tag_match", "len",
                        "dur_min", "dur_max", "orient", "region", "year", "sort", "dir", "q", "jav", "thumb", "state",
                        "browse", "folder", "folder_recursive"})
FILTER_STATES = {"/": "", "/unseen": "fresh", "/watch-later": "later", "/flagged": "flagged"}


def _snapshot(c, settings):
    stored = settings.get(KEY)
    stored = stored if isinstance(stored, dict) else {}
    favorites = favorite_entries(c, settings)
    raw_filters = stored.get("filters", [])
    if not isinstance(raw_filters, list):
        raw_filters = []
    if module := native_stream.extension():
        return {"favorites": favorites, "filters": module.shortcut_filters(raw_filters, clean_href)}
    filters = []
    for item in raw_filters[:100]:
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) for key in ("id", "name", "href")):
            continue
        try:
            href = clean_href(item["href"])
        except ValueError:
            continue
        filters.append({"id": item["id"][:80], "name": item["name"][:80], "href": href})
    return {"favorites": favorites, "filters": filters}


def clean_href(raw):
    if not isinstance(raw, str) or len(raw) > 4096:
        raise UserValueError("api.libraryShortcuts.invalidFilterHref")
    parsed = urlsplit(raw)
    if parsed.scheme or parsed.netloc or parsed.fragment or parsed.path not in FILTER_STATES:
        raise UserValueError("api.libraryShortcuts.collectionFiltersOnly")
    pairs = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=40)
    if any(key not in QUERY_KEYS or len(value) > 1000 for key, value in pairs):
        raise UserValueError("api.libraryShortcuts.unsupportedFilterCondition")
    query = urlencode(dict(pairs))
    return parsed.path + ("?" + query if query else "")


def q_library_shortcuts(contract, _args=None):
    with contract.catalog_snapshot() as c:
        data = _snapshot(c, read_settings(c))
        _attach_art(contract, c, data["favorites"])
        return data


def q_filter_queue(contract, args):
    with contract.catalog_snapshot():
        return _filter_queue(contract, args)


def _filter_queue(contract, args):
    from .web_playlists import MAX_PLAYLIST_ITEMS

    with contract.read_connection() as connection:
        filters = _snapshot(connection, read_settings(connection))["filters"]
    saved = next((row for row in filters if row["id"] == args.get("id")), None)
    if saved is None:
        raise UserValueError("api.libraryShortcuts.filterMissing")
    url = urlsplit(saved["href"])
    query = dict(parse_qsl(url.query, keep_blank_values=True))
    if state := FILTER_STATES[url.path]:
        query["state"] = state
    result = q_items(contract, {**query, "limit": MAX_PLAYLIST_ITEMS, "count": "0"}, playback_queue=True)
    return {"name": saved["name"], "items": result["items"], "has_more": result["has_more"]}


def _attach_art(contract, connection, rows):
    """收藏复用实体图、厂牌标识与可取得的代表作头像。"""
    rows = [row for row in rows if 'entity_id' in row]
    if not rows:
        return
    ids = [row["entity_id"] for row in rows]
    if module := native_stream.extension():
        chosen = module.favorite_art(connection, ids, VISIBLE_CATALOG_ASSET,
                                     solo_performer_clause('a.id', 'ae.entity_id'))
        representatives = {row[0]: (row[1], row[2]) for row in chosen}
    else:
        marks = ','.join('?' for _ in ids)
        representatives = {row[0]: (row[1], row[2]) for row in connection.execute(
            "SELECT entity_id,id,snapshot_path FROM (SELECT ae.entity_id,a.id,a.snapshot_path,"
            "ROW_NUMBER() OVER (PARTITION BY ae.entity_id ORDER BY a.size DESC,a.id) rank "
            "FROM asset_entity ae JOIN asset a ON a.id=ae.asset_id JOIN entity e ON e.id=ae.entity_id "
            f"WHERE ae.entity_id IN ({marks}) AND {VISIBLE_CATALOG_ASSET} "
            "AND a.snapshot_path IS NOT NULL AND (e.kind<>'performer' OR (" +
            solo_performer_clause('a.id', 'ae.entity_id') + ")) ) WHERE rank=1", ids)}
    for row in rows:
        _favorite_art(contract, row, representatives.get(row['entity_id']))


def _favorite_art(contract, row, representative):
    ref = entity_ref(contract, row['kind'], row['entity_id'], row['name'])
    row['image_url'], row['image_label'] = '', row['name']
    if row['kind'] == 'studio' and contract.has_logo(row['name']):
        row['image_url'] = '/logo?' + urlencode({'studio': row['name'], 'variant': 'icon', 'v': contract.logo_version(row['name'])})
    elif ref['has_image']:
        row['image_url'] = '/entity-image?' + urlencode({'kind': row['kind'], 'id': row['entity_id'], 'thumb': 1, 'v': ref.get('image_version', '')})
    elif row['kind'] not in {'studio', 'agency'} and representative and contract.has_avatar(*representative):
        row['image_url'] = f'/avatar?id={representative[0]}'
        params = {'name': row['name']}
        row['image_label'] = interface_text.text('server:labels.webLibraryShortcuts.representativeImage', params)
        row['image_label_code'], row['image_label_params'] = 'labels.webLibraryShortcuts.representativeImage', params
    elif ref.get('source_avatar_url'):
        row['image_url'] = ref['source_avatar_url']
        row['image_fallbacks'] = ref.get('source_avatar_fallbacks', [])


def favorite_ids(connection):
    return {row["entity_id"] for row in favorite_entities(connection)}


def _reorder_filters(rows, ids):
    by_id = {row["id"]: row for row in rows}
    if (not isinstance(ids, list) or any(not isinstance(key, str) for key in ids)
            or len(ids) != len(by_id) or set(ids) != set(by_id)):
        raise UserValueError("api.libraryShortcuts.filtersChanged")
    return [by_id[key] for key in ids]


def _shortcut_edit(module, rows, action, key="", item=None, order=None):
    if module:
        return module.change_shortcuts(rows, action, key, item, order)
    if action == "reorder_filters":
        return _reorder_filters(rows, order)
    if action == "delete_filter":
        return [row for row in rows if row["id"] != key]
    if action == "favorite":
        rows = [row for row in rows if row["key"] != key]
        if item is not None and len(rows) >= 1000:
            raise UserValueError("api.libraryShortcuts.favoritesLimit")
    return [*rows, item] if item is not None else rows


def w_library_shortcuts(contract, body):
    action = body.get("action")
    with contract.write_transaction() as c:
        begin_profile_edit(c)
        module = native_stream.extension()
        settings = read_settings(c)
        data = _snapshot(c, settings)
        if action == "favorite":
            item = favorite_entry(c, body)
            if item is None or not isinstance(body.get("on"), bool):
                raise UserValueError("api.libraryShortcuts.invalidFavorite")
            if item.get('scope') == 'online' and body['on']:
                from .web_follow import online_tag_inventory
                tag = next((row for row in online_tag_inventory(c) if row['id'] == item['tag_id']), None)
                if tag is None:
                    raise UserValueError("api.libraryShortcuts.onlineTagMissing")
                item['name'] = tag['k']
            data["favorites"] = _shortcut_edit(module, data["favorites"], action, item["key"],
                                                  item if body["on"] else None)
        elif action == "save_filter":
            name = body.get("name")
            if not isinstance(name, str) or not 0 < len(name.strip()) <= 80:
                raise UserValueError("api.libraryShortcuts.filterNameLength")
            if len(data["filters"]) >= 100:
                raise UserValueError("api.libraryShortcuts.filtersLimit")
            item = {"id": uuid.uuid4().hex, "name": name.strip(), "href": clean_href(body.get("href"))}
            data["filters"] = _shortcut_edit(module, data["filters"], action, item=item)
        elif action == "delete_filter":
            if isinstance(body.get("id"), str):
                data["filters"] = _shortcut_edit(module, data["filters"], action, body["id"])
        elif action == "reorder_filters":
            ids = body.get("ids")
            if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                raise UserValueError("api.libraryShortcuts.filtersChanged")
            data["filters"] = _shortcut_edit(module, data["filters"], action, order=ids)
        else:
            raise UserValueError("api.libraryShortcuts.unsupportedAction")
        settings[KEY] = data
        encoded = json.dumps(settings, ensure_ascii=False)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        if module:
            updated = module.write_shortcuts(c, DEFAULT_PROFILE_ID, encoded, stamp)
        else:
            updated = c.execute("UPDATE profile SET settings_json=?,updated_at=? WHERE id=?",
                                (encoded, stamp, DEFAULT_PROFILE_ID)).rowcount
        if not updated:
            raise UserValueError("api.libraryShortcuts.profileMissing")
    return {"ok": True, **q_library_shortcuts(contract)}
