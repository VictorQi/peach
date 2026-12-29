"""时间轴预览：每隔固定秒数一帧，按 10×10 拼成接触印相，供悬停扫画面用。

悬停扫的九宫格取的是全片九个等分点：一部两小时的片子，格与格之间隔着十几分钟，
想看某一段里有什么，扫过去的九张都对不上。这里换成按时间取——每 10 秒或 30 秒一帧，
帧在图上的位置就是它在片子里的位置。

两个口径都固定，前端据此换算格子位置，不必为每部片子多取一份索引：一张图 10 列
10 行共 100 帧，帧宽 320。间隔由用户在设置里选，和图一起写进 `meta.json`。

只对本机磁盘上的片子预生成。网盘上的每抽一帧都要拉一次远端读取，实测 115 单文件抽
九帧约 285 MB；两万部按每 10 秒一帧算，流量按 TB 计，与流量策略冲突。
"""
from __future__ import annotations

import errno
import json
import logging
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from threading import Lock
import time
from pathlib import Path

from . import native_media
from .frame_capture import capture_with_retry, tile_frames
from .fsutil import atomic_path, cache_paths_safe
from .coded_text import Said
from .jobs import DiskSpaceDenied
from .media_io import file_stat, resolve_case_insensitive
from .migrations import readonly_uri

#: 两档密度，值就是秒数。名字进接口也进设置页，改这里就是改契约。
INTERVALS = {"precise": 10, "coarse": 30}
OFF = "off"
MODES = (OFF, *INTERVALS)

#: 一张图的格子数与帧宽。换算在前端也有一份，这三个数是两边的共同约定。
COLUMNS = 10
ROWS = 10
FRAMES_PER_SHEET = COLUMNS * ROWS
FRAME_WIDTH = 320

#: 头尾各让开一点：片头的黑场和片尾的字幕板扫过去什么都看不出来。
EDGE_MARGIN = 0.01


def _fill_gaps(directory: Path, count: int) -> int:
    """把抽失败的格子用邻近那一帧补上，返回补完后连续的帧数。

    两件事都要这么做才成立。一是 `image2` 按连续序号读，中间缺一号它就在那里停下；
    二是这套图的全部意义在于「第 n 格就是第 n 个采样点」，缺一帧让后面全体前移一格，
    图还是满的，位置却整体错开——而错开多少取决于哪几帧解不出来，事后看不出来。
    补进去的是旁边那一帧，画面重复一格，位置不动。
    """
    slots = [directory / f"s{index:03d}.jpg" for index in range(count)]
    present = [index for index, path in enumerate(slots) if path.is_file()]
    if not present:
        return 0
    for index, path in enumerate(slots):
        if path.is_file():
            continue
        nearest = min(present, key=lambda good: (abs(good - index), good))
        shutil.copyfile(slots[nearest], path)
    return count


def sheet_dir(root: Path, asset_id: int) -> Path:
    """按 id 末两位分桶。一层平铺的话，本机这三千部就是几千个文件挤在一个目录里，
    Windows 上列目录会变慢，而这个目录正好是清理产物时要逐个看的那个。"""
    return Path(root) / f"{int(asset_id) % 100:02d}" / str(int(asset_id))


def meta_path(root: Path, asset_id: int) -> Path:
    return sheet_dir(root, asset_id) / "meta.json"


def sheet_path(root: Path, asset_id: int, index: int) -> Path:
    return sheet_dir(root, asset_id) / f"{int(index):03d}.jpg"


def frame_count(duration: float, interval: int) -> int:
    """这部片子按这个间隔有多少帧。至少两帧才谈得上扫。"""
    if not duration or duration <= 0 or interval <= 0:
        return 0
    return max(0, min(FRAMES_PER_SHEET * 999, int(duration // interval)))


def read_meta(root: Path, asset_id: int) -> dict | None:
    """已经生成过什么。读不出来当作没有：坏掉的 meta 重生成一次就好，
    比让整条链在一个残缺的 JSON 上崩掉划算。"""
    path = meta_path(root, asset_id)
    if not cache_paths_safe(path.absolute()):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("frames") else None


def is_current(root: Path, asset_id: int, interval: int) -> bool:
    """这部片子已经按这个间隔做好了，且每一张图都还在。

    只看 meta 不看图的话，用户手工清过产物目录之后，任务会把它们全部当成做好的跳过，
    页面上则是一片取不到的图。
    """
    meta = read_meta(root, asset_id)
    if not meta or meta.get('invalidated_by') or int(meta.get("interval") or 0) != int(interval):
        return False
    return all(sheet_path(root, asset_id, index).is_file()
               for index in range(int(meta.get("sheets") or 0)))


def build(ffmpeg: str, source: str, duration: float, root: Path, asset_id: int,
          interval: int, *, active=lambda: True, keep_current: bool = False, source_root=None) -> dict:
    """给一部片子生成整套时间轴图，返回写进 `meta.json` 的那份。

    抽帧时检查暂停、磁盘额度和取消。整套生成后才替换已有图集，取消或失败保留上次成果。
    """
    with _build_lock:
        if not active():
            return {}
        if keep_current:
            meta = read_meta(root, asset_id)
            if meta and meta.get("interval") and is_current(root, asset_id, meta["interval"]):
                return meta
        return _build(ffmpeg, source, duration, root, asset_id, interval, active=active, source_root=source_root)


_build_lock = Lock()


def _recover(directory: Path) -> Path:
    """上次恰好停在移走旧目录之后，下次生成前先把它换回来。"""
    previous = directory.with_name(f'.{directory.name}.previous')
    if not cache_paths_safe(directory.absolute(), previous.absolute()):
        raise OSError("invalid timeline directory")
    if previous.exists():
        if directory.exists():
            shutil.rmtree(previous)
        else:
            previous.replace(directory)
    return previous


def _build(ffmpeg, source, duration, root, asset_id, interval, *, active, source_root):
    total = frame_count(duration, interval)
    if total < 2:
        return {}
    directory = sheet_dir(root, asset_id)
    previous = _recover(directory)
    directory.parent.mkdir(parents=True, exist_ok=True)
    local = Path(source) if Path(source).is_absolute() else None
    stamp = _stamp(local)
    with tempfile.TemporaryDirectory(prefix=".timeline-", dir=directory.parent) as temp:
        staged = Path(temp)
        try:
            meta = _render(ffmpeg, source, duration, staged, asset_id, interval, total, active, source_root)
        except _Stopped:
            return {}
        if not meta or not active() or stamp != _stamp(local):
            return {}
        if not cache_paths_safe(directory.absolute(), previous.absolute()):
            raise OSError("invalid timeline directory")
        if directory.exists():
            directory.replace(previous)
        try:
            sheet_dir(staged, asset_id).replace(directory)
        except OSError:
            if previous.exists():
                previous.replace(directory)
            raise
        if previous.exists():
            shutil.rmtree(previous)
        return meta


def _stamp(path):
    if path is None:
        return None
    stat = file_stat(path)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class _Stopped(Exception):
    """只中止这一套暂存图，任务本身的取消和磁盘限额由上层处理。"""


def _render(ffmpeg, source, duration, root, asset_id, interval, total, active, source_root):
    def checkpoint():
        if not active():
            raise _Stopped

    worker = native_media.executable() if Path(source).is_absolute() and Path(ffmpeg).is_absolute() else None
    if worker is not None:
        from .hardware_transcode import frame_decode_options
        decode = frame_decode_options(ffmpeg, source)
        source_root = source_root or Path(source).parent
    made = produced = 0
    for index in range((total + FRAMES_PER_SHEET - 1) // FRAMES_PER_SHEET):
        checkpoint()
        with tempfile.TemporaryDirectory(prefix="timeline_") as temporary:
            if worker is not None:
                captured = native_media.timeline_page(worker, ffmpeg, source, source_root, duration,
                                                      interval, index, decode, temporary, checkpoint)
            else:
                captured = _legacy_page(ffmpeg, source, duration, interval, total, index, Path(temporary), checkpoint)
            if captured < 2:
                if produced:
                    break
                return {}
            checkpoint()
            with atomic_path(sheet_path(root, asset_id, index)) as destination:
                shutil.copyfile(Path(temporary) / 'contact.jpg', destination)
            made += captured
            produced += 1
    meta = {"interval": int(interval), "frames": made, "sheets": produced,
            "columns": COLUMNS, "rows": ROWS, "frame_width": FRAME_WIDTH,
            "made_at": time.time()}
    with atomic_path(meta_path(root, asset_id)) as destination:
        destination.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


def _legacy_page(ffmpeg, source, duration, interval, total, index, temporary, checkpoint):
    first = index * FRAMES_PER_SHEET
    slots = 0
    for offset in range(min(FRAMES_PER_SHEET, total - first)):
        checkpoint()
        timestamp = (first + offset) * interval + duration * EDGE_MARGIN
        if timestamp >= duration:
            break
        slots = offset + 1
        capture_with_retry(ffmpeg, source, timestamp, temporary / f"s{offset:03d}.jpg",
                           width=FRAME_WIDTH, timeout=20)
    captured = _fill_gaps(temporary, slots)
    if captured < 2:
        return 0
    rows = (captured + COLUMNS - 1) // COLUMNS
    if not tile_frames(ffmpeg, str(temporary / "s%03d.jpg"), COLUMNS, rows, temporary / 'contact.jpg'):
        raise _Stopped
    return captured


#: 本机磁盘上的片子才预生成。这个清单是判据也是文案依据，改它就是改功能范围。
LOCAL_LOCATIONS = ("local",)

#: 用户按停时写进 `stopped` 的那句话。调用方按它区分「人停的」和「机器停的」：
#: 前者不是故障，后者要把原因摆到页面上。
STOPPED_BY_USER = Said("labels.timelineSheets.stoppedByUser")


def pending(db_path: Path | str, interval: int, *, limit: int = 0) -> list[tuple]:
    """待办队列：本机磁盘上、时长够两帧的视频，最近看过的排前面。

    排序不是装饰。这条链随时可能被磁盘闸门或用户按停，跑到哪算哪，所以先做的必须是
    最可能被悬停扫到的那些。
    """
    placeholders = ",".join("?" for _ in LOCAL_LOCATIONS)
    # 回收站里的不做：那一批等着被删，为它们各抽一百帧是白花的时间和磁盘。
    sql = ("SELECT id, path, duration FROM asset WHERE medium='video' "
           f"AND location IN ({placeholders}) AND duration >= ? "
           "AND disposal IS NULL "
           "ORDER BY (last_played IS NULL), last_played DESC, id")
    parameters: tuple = (*LOCAL_LOCATIONS, float(interval) * 2)
    if limit:
        sql += " LIMIT ?"
        parameters += (int(limit),)
    connection = sqlite3.connect(readonly_uri(db_path), uri=True)
    try:
        return connection.execute(sql, parameters).fetchall()
    finally:
        connection.close()


def _local_source(path, filesystem):
    """按当前媒体根核对账本路径。挂载翻译和大小写匹配仍走带期限的读取进程。"""
    from .timeline_sources import authorized_root
    try:
        source = Path(resolve_case_insensitive(path))
        if stat.S_ISREG(file_stat(source).st_mode):
            root = authorized_root(source, filesystem)
            if root is not None:
                return source, root
    except OSError:
        return None
    return None


def generate_library(db_path: Path | str, root: Path, interval: int, *, ffmpeg: str,
                     report=lambda **fields: None, active=lambda: True,
                     guard=None, limit: int = 0, resume_state=None, checkpoint=lambda **fields: None, filesystem=None) -> dict:
    """按队列逐部生成，返回这一趟的计数。

    失败不中断：一部片子解不出来（源坏了、时长记错、编码器不认）是它自己的事，
    队列后面还有几千部。磁盘触线是另一回事——那说明整台机器写不下了，立刻停手并
    把原因带出去，不能继续跑成「完成」。
    """
    tasks = pending(db_path, interval, limit=limit)
    state = {"total": len(tasks), "done": 0, "made": 0, "skipped": 0,
             "failed": 0, "stopped": ""}
    completed = set((resume_state or {}).get('completed_assets') or [])
    for key in ('done', 'made', 'skipped', 'failed'):
        state[key] = (resume_state or {}).get(key, 0)
    def save(asset_id):
        completed.add(asset_id)
        checkpoint(completed_assets=sorted(completed), **state)
    report(**state)
    for asset_id, path, duration in tasks:
        if asset_id in completed and is_current(root, asset_id, interval):
            continue
        from .strm import skip_background_read
        if skip_background_read(path):
            state['done'] += 1
            state['skipped'] += 1
            report(**state)
            continue
        if not active():
            state["stopped"] = STOPPED_BY_USER
            break
        if guard is not None:
            try:
                guard.check()
            except DiskSpaceDenied as exc:
                state["stopped"] = Said(exc.code, exc.params)
                break
        state["done"] += 1
        if is_current(root, asset_id, interval):
            state["skipped"] += 1
            save(asset_id)
            report(**state)
            continue
        located = _local_source(path, filesystem)
        if located is None:
            state["failed"] += 1
            report(**state)
            continue
        from .timeline_sources import discover
        source, source_root = located
        if discover(source, float(duration or 0)) is not None:
            state['skipped'] += 1
            save(asset_id)
            report(**state)
            continue
        def frame_active():
            if not active():
                return False
            if guard is not None:
                guard.check()
            return True
        try:
            made = build(ffmpeg, str(source), float(duration or 0), root, int(asset_id),
                         interval, active=frame_active, source_root=source_root)
        except DiskSpaceDenied as exc:
            state['done'] -= 1
            state['stopped'] = Said(exc.code, exc.params)
            report(**state)
            break
        except InterruptedError:
            raise
        except (native_media.WorkerError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
                raise
            logging.getLogger(__name__).warning("Timeline generation failed for asset %s (%s)",
                                               asset_id, type(exc).__name__)
            made = {}
        if not made and not active():
            state["done"] -= 1
            state["stopped"] = STOPPED_BY_USER
            break
        if made:
            state["made"] += 1
            save(asset_id)
        else:
            state["failed"] += 1
        report(**state)
    return state


def discard(root: Path, asset_id: int) -> None:
    """删掉一部片子的整套图。关掉采集时按它清退，产物不留在盘上。"""
    directory = sheet_dir(root, asset_id)
    if cache_paths_safe(directory.absolute()):
        shutil.rmtree(directory, ignore_errors=True)
