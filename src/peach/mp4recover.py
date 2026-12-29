"""缺 `moov` 的 MP4：借同来源一部完好的片子当参照，用 untrunc 从 `mdat` 里重建索引。

下载或录制没写完的 MP4 只有 `ftyp` 和 `mdat`，每一帧在哪、多大、什么时刻都记在
`moov` 里，它缺了就没有播放器打得开。码流本身还在，untrunc 拿参照片的编码参数把
`mdat` 逐帧切开，再写出一份带索引的新文件。

参照必须和坏片出自同一台编码器、同一套参数，否则切出来的帧解不开。所以候选按目录
与文件名远近排：同目录里名字挨着的最先试（同一批下载、同一天发布），实测命中率最高。
修出来的文件整片解码一遍才算数，解码报错多于几行、音画时长对不上的一律不收。

修好的文件换到原路径，坏原件改名成同目录的隐藏文件留着。和 `ctts` 那类只存边车不同：
缺索引的片子在哪都打不开，时长、缩略图也都生成不了，只修 Peach 里的播放不够。
"""
from __future__ import annotations

import os
import math
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from . import native_stream
from .mp4repair import RepairUnavailable, _top_level
from .ffmpeg import bundled_tools_root
from .task_control import run as run_task_process
from .user_messages import UserOSError

UNTRUNC_ENV = "PEACH_UNTRUNC"
#: 一部坏片最多试几个参照。每试一个都要把坏片完整读一遍，网盘上是实打实的流量。
REFERENCE_LIMIT = 4
#: 整片解码允许的报错行数。截断处最后一帧常常不完整，实测修好的片子恰好报 1 行。
DECODE_ERROR_LIMIT = 3
#: 音频与视频时长差出这个比例，就是参照的采样率或帧率对不上，切出来的时间轴是错的。
DURATION_DRIFT = 0.05
#: 恢复出的数据到这个比例就不必再换参照了。
GOOD_ENOUGH = 0.99
RUN_TIMEOUT_SECONDS = 4 * 3600
ORIGINAL_SUFFIX = ".peach-original"
#: 暂存修好的文件时每写这么多报一次进度；网盘上写一块可能要几秒。
STAGE_CHUNK = 8 << 20


@dataclass(frozen=True)
class Recovery:
    path: Path
    reference: Path
    duration: float
    #: 修好的片子里的媒体数据占坏片 `mdat` 的比例；片尾接了一段参数不同的内容时会明显小于 1。
    coverage: float


def untrunc_path(tools_root: Path) -> Path | None:
    """依次查环境变量、随包工具、Peach 数据目录托管目录与 PATH。"""
    configured = os.environ.get(UNTRUNC_ENV)
    if configured and Path(configured).expanduser().is_file():
        return Path(configured).expanduser().resolve()
    name = f"untrunc{'.exe' if os.name == 'nt' else ''}"
    if getattr(sys, 'frozen', False):
        bundled = bundled_tools_root() / 'untrunc' / name
        if bundled.is_file():
            return bundled.resolve()
    managed = Path(tools_root) / "untrunc" / name
    if managed.is_file():
        return managed.resolve()
    found = shutil.which("untrunc")
    return Path(found).resolve() if found else None


def _payload_size(path: Path) -> int:
    with open(path, "rb") as handle:
        return payload_size(_top_level(handle))


def missing_index(source: Path) -> bool:
    """顶层有 `mdat` 却没有 `moov`。只读每个顶层盒子的头，不碰码流。"""
    with open(source, "rb") as handle:
        return index_missing(_top_level(handle))


def index_missing(boxes) -> bool:
    """`missing_index` 的判据，按已经读出的顶层盒子判。"""
    kinds = {kind for kind, *_ in boxes}
    return b"mdat" in kinds and b"moov" not in kinds


def payload_size(boxes) -> int:
    """顶层 `mdat` 的内容字节数。"""
    return sum(end - body for kind, _start, body, end in boxes if kind == b"mdat")


def pick_references(broken: str, candidates: list[str], limit: int = REFERENCE_LIMIT) -> list[str]:
    """候选参照按远近排：同目录优先，其次按文件名排序后离坏片有多远。

    路径是账本口径（Windows 形态）。坏片自己不在候选里。
    """
    target = PureWindowsPath(broken)
    module = native_stream.extension()
    if module is not None and limit >= 0:
        paths = [PureWindowsPath(raw) for raw in candidates]
        keys = [(str(path).casefold(), path.parent == target.parent) for path in paths]
        indexes = module.repair_references(str(target).casefold(), keys, limit)
        return [candidates[i] for i in indexes]
    ordered = sorted({*candidates, broken}, key=lambda raw: str(PureWindowsPath(raw)).casefold())
    rank = {raw: index for index, raw in enumerate(ordered)}
    others = [raw for raw in candidates if raw != broken]
    others.sort(key=lambda raw: (PureWindowsPath(raw).parent != target.parent,
                                 abs(rank[raw] - rank[broken])))
    return others[:limit]


def _run(command: list[str], timeout: float) -> subprocess.CompletedProcess:
    return run_task_process(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)


def _stream_durations(ffprobe: Path, path: Path) -> dict[str, float]:
    completed = _run([str(ffprobe), "-v", "error", "-show_entries", "stream=codec_type,duration",
                      "-of", "csv=p=0", str(path)], 120)
    if completed.returncode:
        return {}
    durations: dict[str, float] = {}
    for line in completed.stdout.decode("utf-8", "replace").splitlines():
        kind, _, value = line.strip().partition(",")
        try:
            durations.setdefault(kind, float(value))
        except ValueError:
            continue
    return durations


def _decode_errors(ffmpeg: Path, path: Path) -> int:
    from .processing_control import ffmpeg_options
    completed = _run([str(ffmpeg), "-v", "error", *(ffmpeg_options() or ['-threads', '0']),
                      "-i", str(path), "-f", "null", "-"],
                     RUN_TIMEOUT_SECONDS)
    if completed.returncode:
        return DECODE_ERROR_LIMIT + 1
    lines = completed.stderr.decode("utf-8", "replace").splitlines()
    return sum(1 for line in lines if "error while decoding" in line or "corrupt" in line)


def acceptable(durations: dict[str, float], errors: int) -> bool:
    """修出来的片子能不能收：有视频、解码几乎不报错、音画时长对得上。"""
    video = durations.get("video", 0.0)
    module = native_stream.extension()
    if module is not None:
        return module.repair_acceptable(video, durations.get("audio"), errors, DECODE_ERROR_LIMIT, DURATION_DRIFT)
    if not math.isfinite(video) or video < 1 or not 0 <= errors <= DECODE_ERROR_LIMIT:
        return False
    audio = durations.get("audio")
    return audio is None or math.isfinite(audio) and audio >= 0 and abs(audio - video) <= DURATION_DRIFT * video


def recover(source: Path, references: list[Path], *, untrunc: Path, ffmpeg: Path, ffprobe: Path,
            work: Path, total: int | None = None) -> Recovery:
    """逐个参照试，收恢复得最多的那一份。一份都收不了就抛 `RepairUnavailable`。

    `total` 是坏片 `mdat` 的字节数，调用方已经读过顶层盒子时给出，不再打开坏片。
    """
    work.mkdir(parents=True, exist_ok=True)
    total = _payload_size(source) if total is None else total
    best: Recovery | None = None
    for index, reference in enumerate(references):
        output = work / f"recovered-{index}.mp4"
        output.unlink(missing_ok=True)
        try:
            # `-s` 跳过认不出的数据段接着往下切，不在第一处对不上的地方就收手。
            _run([str(untrunc), "-n", "-s", "-dst", str(output), str(reference), str(source)],
                 RUN_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            output.unlink(missing_ok=True)
            continue
        if not output.is_file():
            continue
        durations = _stream_durations(ffprobe, output)
        if not acceptable(durations, _decode_errors(ffmpeg, output)):
            output.unlink()
            continue
        found = Recovery(output, reference, durations["video"],
                         _payload_size(output) / total if total else 0.0)
        if best is None or found.coverage > best.coverage:
            if best is not None:
                best.path.unlink(missing_ok=True)
            best = found
        else:
            output.unlink()
        if best.coverage >= GOOD_ENOUGH:
            break
    if best is None:
        raise RepairUnavailable("errors.mp4recover.noDecodableReference")
    return best


def replace_original(source: Path, repaired: Path) -> Path:
    """修好的文件换到原路径，坏原件改名成同目录的隐藏文件；返回留档的路径。

    先把新文件完整写成同目录的临时名（`stage_replacement`），再做两次同目录改名
    （`swap_in`）：网盘上改名是服务端操作，中途失败时原件还在原路径或留档名上，不会
    两头落空。批量修复把两步分别交给带期限的子进程。
    """
    kept = swap_in(source, stage_replacement(source, repaired))
    repaired.unlink(missing_ok=True)
    return Path(kept)


def _kept(source: Path) -> Path:
    kept = source.with_name(f".{source.name}{ORIGINAL_SUFFIX}")
    if os.path.lexists(kept):
        raise RepairUnavailable("errors.mp4recover.backupExists", {"name": kept.name})
    return kept


def _staged(source: Path) -> Path:
    return source.with_name(f".{source.name}.peach-repair.tmp")


def identity(info):
    return [getattr(info, 'st_dev', 0), getattr(info, 'st_ino', 0), info.st_size, info.st_mtime_ns,
            getattr(info, 'st_birthtime_ns', 0)]


def matches(info, expected, previous=None):
    actual = identity(info)
    if actual == expected:
        return True
    # Windows can retain the old name's creation time after a same-directory replacement.
    return (os.name == "nt" and previous is not None and bool(actual[1])
            and actual[:4] == expected[:4] and actual[4] == previous[4])


def _check_copy(path, expected, previous=None):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or path.is_symlink()
            or expected is not None and not matches(info, expected, previous)):
        raise UserOSError("errors.mp4recover.stagedSizeMismatch")
    return info


def stage_replacement(source, repaired, progress=None) -> str:
    """独占创建同目录暂存文件，中途失败只清理本次创建的副本。"""
    source, repaired = Path(source), Path(repaired)
    _kept(source)
    staged = _staged(source)
    with open(repaired, 'rb') as reader:
        writer = open(staged, 'xb')
        try:
            with writer:
                while chunk := reader.read(STAGE_CHUNK):
                    writer.write(chunk)
                    if progress is not None:
                        progress(writer.tell())
                writer.flush()
                os.fsync(writer.fileno())
            if staged.stat().st_size != os.fstat(reader.fileno()).st_size:
                raise UserOSError("errors.mp4recover.stagedSizeMismatch")
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
    return str(staged)


def discard_staged(source, expected=None) -> None:
    path = _staged(Path(source))
    try:
        info = _check_copy(path, expected)
    except FileNotFoundError:
        return
    if info.st_nlink <= 1:
        path.unlink(missing_ok=True)


def restore_original(source, expected, replacement):
    """账本提交失败或换名中断。只恢复本次留档，外部换片时保留两份供复核。"""
    source = Path(source)
    kept = source.with_name(f".{source.name}{ORIGINAL_SUFFIX}")
    if not os.path.lexists(kept):
        return
    _check_copy(kept, expected)
    if os.path.lexists(source):
        _check_copy(source, replacement, expected)
    os.replace(kept, source)


def swap_in(source, staged, expected=None, replacement=None) -> str:
    """只接受原片旁由本次修复暂存的普通文件，出错时保留原件。"""
    source, staged = Path(source), Path(staged)
    if staged != _staged(source) or _check_copy(staged, replacement).st_nlink > 1:
        raise UserOSError("errors.mp4recover.stagedSizeMismatch")
    try:
        kept = _kept(source)
        _check_copy(source, expected)
        os.replace(source, kept)
    except BaseException:
        discard_staged(source, replacement)
        raise
    try:
        _check_copy(kept, expected)
        os.replace(staged, source)
    except BaseException:
        if not os.path.lexists(source):
            os.replace(kept, source)
        discard_staged(source, replacement)
        raise
    return str(kept)
