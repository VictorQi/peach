"""Profile 级持久播放列表的读写契约。"""
from __future__ import annotations

from itertools import islice
from typing import Protocol

from . import native_stream
from .personal_records import VANISHED
from .web_activity import DEFAULT_PROFILE_ID
from .web_catalog import con_entities, entity_ref
from .media_sources import cost_for
from .user_messages import UserValueError


MAX_PLAYLIST_ITEMS = 200
#: 卡片上摆几张脸、封面翻几张。两个都是卡片的容量，不是数据上限。
PLAYLIST_FACES = 3
PLAYLIST_PREVIEWS = 5
#: 一张卡只按前这么多个视频统计署名。列表最多 200 个，全查一遍只为排三张头像。
PLAYLIST_FACE_SCAN = 40


class PlaylistContract(Protocol):
    def cache_bust(self) -> None: ...
    def read_connection(self): ...
    def catalog_snapshot(self): ...
    def has_snapshot(self, value) -> bool: ...
    def write_transaction(self): ...


def _name(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("name must be a string")
    name = value.strip()
    if not name:
        raise UserValueError("api.playlists.nameRequired")
    if len(name) > 80:
        raise UserValueError("api.playlists.nameTooLong")
    return name


def _ids(value: object, *, allow_empty: bool = True) -> list[int]:
    if not isinstance(value, list):
        raise TypeError("asset_ids must be a list")
    ids = list(dict.fromkeys(int(item) for item in value))
    if not allow_empty and not ids:
        raise UserValueError("api.playlists.itemsRequired")
    if len(ids) > MAX_PLAYLIST_ITEMS:
        raise UserValueError("api.playlists.tooManyItems", {"limit": MAX_PLAYLIST_ITEMS})
    return ids


def _playlist(connection, playlist_id: int):
    row = connection.execute(
        "SELECT id,profile_id,name,source_kind,source_seed_asset_id,current_asset_id,"
        "created_at,updated_at FROM playlist WHERE id=? AND profile_id=?",
        (playlist_id, DEFAULT_PROFILE_ID),
    ).fetchone()
    if row is None:
        raise KeyError("playlist not found")
    return row


def _existing_video_ids(connection, ids: list[int]) -> list[int]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    found = {
        int(row[0]) for row in connection.execute(
            f"SELECT id FROM asset WHERE id IN ({marks}) AND medium='video' "
            "AND disposal IS NULL",
            ids,
        )
    }
    missing = [asset_id for asset_id in ids if asset_id not in found]
    if missing:
        raise UserValueError("api.playlists.unavailableVideo", {"assetId": missing[0]})
    return ids


def _ordered_ids(connection, playlist_id: int) -> list[int]:
    return [int(row[0]) for row in connection.execute(
        "SELECT asset_id FROM playlist_item WHERE playlist_id=? ORDER BY position",
        (playlist_id,),
    )]


def _replace_order(connection, playlist_id: int, ids: list[int]) -> None:
    # UNIQUE(playlist_id,position) 使直接原位交换会短暂撞位；先整体移到临时高位区间，
    # 再按最终顺序写回，事务外永远看不到中间状态。
    connection.execute(
        "UPDATE playlist_item SET position=position+1000000 WHERE playlist_id=?",
        (playlist_id,),
    )
    connection.executemany(
        "UPDATE playlist_item SET position=? WHERE playlist_id=? AND asset_id=?",
        [(position, playlist_id, asset_id) for position, asset_id in enumerate(ids)],
    )


def _playlist_cards(connection):
    if module := native_stream.extension():
        raw, members = module.playlist_cards(connection, DEFAULT_PROFILE_ID)
        return [dict(row) for row in raw], members
    rows = [dict(row) for row in connection.execute(
        "SELECT id,name,source_kind,source_seed_asset_id,current_asset_id,created_at,updated_at "
        "FROM playlist WHERE profile_id=? ORDER BY updated_at DESC,id DESC", (DEFAULT_PROFILE_ID,))]
    members = {}
    for key, asset, snapshot, disposal in connection.execute(
        "SELECT pi.playlist_id,pi.asset_id,a.snapshot_path,a.disposal "
        "FROM playlist p JOIN playlist_item pi ON p.id=pi.playlist_id JOIN asset a ON a.id=pi.asset_id "
        "WHERE p.profile_id=? ORDER BY pi.playlist_id,pi.position", (DEFAULT_PROFILE_ID,),
    ):
        members.setdefault(key, []).append((asset, snapshot, disposal))
    return rows, members


def _selection(live, current):
    """继续位置、封面和轮播只引用本列表内的可播项，读取不改书签。"""
    if module := native_stream.extension():
        return module.playlist_selection(live, current)
    preview = current if current in live else next(iter(live), None)
    ordered = sorted(live, key=lambda aid: aid != preview)
    return (preview if current is not None else None), preview, ordered


def _playlist_faces(contract: PlaylistContract, members):
    """列表里出镜最多的几位，卡片拿它当署名。

    首页 feed 的卡片署名的是这一个视频的人；一张播放列表卡署名的是整份列表，所以
    按出现次数排，同次数按先出现的排——同一份列表两次打开不该换一批脸。
    """
    scanned = {key: [item[0] for item in items[:PLAYLIST_FACE_SCAN]] for key, items in members.items()}
    ids = sorted({asset_id for batch in scanned.values() for asset_id in batch})
    if not ids:
        return {playlist_id: [] for playlist_id in members}
    marks = ",".join("?" * len(ids))
    owners: dict[int, list[tuple[str, int, str]]] = {}
    for asset_id, entity_id, kind, name in con_entities(contract, ids, marks):
        if kind in ("performer", "creator"):
            owners.setdefault(int(asset_id), []).append((kind, int(entity_id), name))
    if module := native_stream.extension():
        ranked = module.playlist_faces(scanned, owners, PLAYLIST_FACES)
    else:
        ranked = {}
        for key, batch in scanned.items():
            seen = {}
            for asset_id in batch:
                for person in owners.get(asset_id, ()):
                    seen[person] = seen.get(person, 0) + 1
            ranked[key] = sorted(seen, key=seen.get, reverse=True)[:PLAYLIST_FACES]
    return {key: [dict(entity_ref(contract, kind, entity, name), kind=kind) for kind, entity, name in people]
            for key, people in ranked.items()}


def q_playlists(contract: PlaylistContract, _args=None):
    with contract.catalog_snapshot() as connection:
        rows, members = _playlist_cards(connection)
        faces = _playlist_faces(contract, members)
    for row in rows:
        items = members.get(row["id"], [])
        snapshots = {aid: path for aid, path, disposal in items if disposal != VANISHED}
        current, preview, ordered = _selection(list(snapshots), row["current_asset_id"])
        thumbs = (aid for aid in ordered if contract.has_snapshot(snapshots[aid]))
        row.update(item_count=len(items), current_asset_id=current, preview_asset_id=preview,
                   preview_ids=list(islice(thumbs, PLAYLIST_PREVIEWS)), faces=faces.get(row["id"], []))
    return {"items": rows}


def q_playlist(contract: PlaylistContract, args):
    playlist_id = int(args["id"])
    with contract.catalog_snapshot() as connection:
        if module := native_stream.extension():
            result = module.playlist_detail(connection, playlist_id, DEFAULT_PROFILE_ID)
            if result is None:
                raise KeyError("playlist not found")
            header, rows = result
            playlist = dict(header)
            items = [dict(row) for row in rows]
        else:
            playlist = dict(_playlist(connection, playlist_id))
            items = [dict(row) for row in connection.execute(
                "SELECT a.id,a.location,a.path,a.name,a.creator,a.studio,a.code,a.size,a.duration,"
                "a.width,a.height,a.ctx_orient,a.snapshot_path,a.play_count,a.leave_ratio,"
                "a.feedback,a.disposal,a.o_count,pi.position "
                "FROM playlist_item pi JOIN asset a ON a.id=pi.asset_id "
                "WHERE pi.playlist_id=? ORDER BY pi.position",
                (playlist_id,),
            )]
    for item in items:
        item["cost"] = cost_for(item['location'], item.pop('path', None))
        item["has_thumb"] = contract.has_snapshot(item.pop("snapshot_path", None))
    playlist["items"] = items
    playlist["item_count"] = len(items)
    # 已消失的条目照旧列出、页面上标出来，但不当续播位置：文件不在盘上，打开也播不了。
    live = [item["id"] for item in items if item["disposal"] != VANISHED]
    playlist["current_asset_id"] = _selection(live, playlist["current_asset_id"])[0]
    return playlist


def w_playlist(contract: PlaylistContract, body):
    action = str(body.get("action") or "")
    contract.cache_bust()
    with contract.write_transaction() as connection:
        now = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
        if action == "create":
            name = _name(body.get("name"))
            ids = _existing_video_ids(connection, _ids(body.get("asset_ids", [])))
            source_kind = "mix" if body.get("source_kind") == "mix" else "manual"
            seed_id = int(body["source_seed_asset_id"]) if body.get("source_seed_asset_id") else None
            if seed_id is not None and seed_id not in ids:
                raise UserValueError("api.playlists.mixSeedMissing")
            cursor = connection.execute(
                f"INSERT INTO playlist(profile_id,name,source_kind,source_seed_asset_id,"
                f"current_asset_id,created_at,updated_at) VALUES(?,?,?,?,?,{now},{now})",
                (DEFAULT_PROFILE_ID, name, source_kind, seed_id, ids[0] if ids else None),
            )
            playlist_id = int(cursor.lastrowid)
            connection.executemany(
                f"INSERT INTO playlist_item(playlist_id,asset_id,position,added_at) "
                f"VALUES(?,?,?,{now})",
                [(playlist_id, asset_id, position) for position, asset_id in enumerate(ids)],
            )
        else:
            playlist_id = int(body["id"])
            row = _playlist(connection, playlist_id)
            if action == "rename":
                connection.execute(
                    f"UPDATE playlist SET name=?,updated_at={now} WHERE id=?",
                    (_name(body.get("name")), playlist_id),
                )
            elif action == "delete":
                # 运行时 sqlite 连接不依赖 PRAGMA foreign_keys；子表必须显式清理。
                connection.execute("DELETE FROM playlist_item WHERE playlist_id=?", (playlist_id,))
                connection.execute("DELETE FROM playlist WHERE id=?", (playlist_id,))
                return {"ok": True, "deleted": playlist_id}
            elif action == "add":
                additions = _existing_video_ids(
                    connection, _ids(body.get("asset_ids"), allow_empty=False),
                )
                current = _ordered_ids(connection, playlist_id)
                additions = [asset_id for asset_id in additions if asset_id not in current]
                connection.executemany(
                    f"INSERT INTO playlist_item(playlist_id,asset_id,position,added_at) "
                    f"VALUES(?,?,?,{now})",
                    [(playlist_id, asset_id, len(current) + offset)
                     for offset, asset_id in enumerate(additions)],
                )
                if row["current_asset_id"] is None and additions:
                    connection.execute(
                        "UPDATE playlist SET current_asset_id=? WHERE id=?",
                        (additions[0], playlist_id),
                    )
                connection.execute(f"UPDATE playlist SET updated_at={now} WHERE id=?", (playlist_id,))
            elif action == "remove":
                asset_id = int(body["asset_id"])
                connection.execute(
                    "DELETE FROM playlist_item WHERE playlist_id=? AND asset_id=?",
                    (playlist_id, asset_id),
                )
                remaining = _ordered_ids(connection, playlist_id)
                _replace_order(connection, playlist_id, remaining)
                current_id = row["current_asset_id"]
                if current_id == asset_id:
                    current_id = remaining[0] if remaining else None
                connection.execute(
                    f"UPDATE playlist SET current_asset_id=?,updated_at={now} WHERE id=?",
                    (current_id, playlist_id),
                )
            elif action == "reorder":
                ids = _ids(body.get("asset_ids"))
                current = _ordered_ids(connection, playlist_id)
                if len(ids) != len(current) or set(ids) != set(current):
                    raise UserValueError("api.playlists.reorderIncomplete")
                _replace_order(connection, playlist_id, ids)
                connection.execute(f"UPDATE playlist SET updated_at={now} WHERE id=?", (playlist_id,))
            elif action == "progress":
                asset_id = int(body["asset_id"])
                if asset_id not in _ordered_ids(connection, playlist_id):
                    raise UserValueError("api.playlists.progressOutsidePlaylist")
                connection.execute(
                    f"UPDATE playlist SET current_asset_id=?,updated_at={now} WHERE id=?",
                    (asset_id, playlist_id),
                )
            else:
                raise ValueError("unknown playlist action")
    return {"ok": True, "playlist": q_playlist(contract, {"id": playlist_id})}
