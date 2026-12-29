"""一次扫描只选一次执行器。子进程不接触配置、账本和正式预览目录。"""
from __future__ import annotations

from contextvars import ContextVar
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import processing_traffic, task_control
from .processing_control import checkpoint, current_control
from .strm import skip_background_read
from .task_resources import media_input

_WORKER: ContextVar[Path | None] = ContextVar('peach_media_worker', default=None)


def executable() -> Path | None:
    if getattr(sys, 'frozen', False):
        root = Path(sys._MEIPASS) / 'tools' / 'native'
    else:
        root = Path(__file__).resolve().parents[2] / 'target' / 'release'
    path = root / ('peach-media.exe' if os.name == 'nt' else 'peach-media')
    return path if path.is_file() else None


def bind(worker):
    return _WORKER.set(worker)


def handles(source):
    if _WORKER.get() is None or not isinstance(source, (str, Path)) or not Path(source).is_absolute():
        return False
    from . import settings_file, smb_media
    return not skip_background_read(source) and smb_media.configured_root(source, settings_file.active()) is None


class WorkerError(RuntimeError):
    """程序或通信故障应保留待测行，不能当成每部影片都不可读。"""


class CaptureFailure(ValueError):
    def __init__(self, details):
        super().__init__('Media frame unavailable')
        self.details = details


def _invoke(tool, source, request, *, timeout, directory=None, progress=None):
    worker = _WORKER.get()
    if worker is None:
        raise RuntimeError('No media worker bound')
    media_input(source)
    message = dict(request, tool=str(tool), source=str(source), meter=processing_traffic.CURRENT.get() is not None)
    payload = json.dumps(message, ensure_ascii=False, allow_nan=False).encode()
    pending = bytearray()
    response = None

    def receive(chunk):
        nonlocal response
        pending.extend(chunk)
        while b'\n' in pending:
            raw, _, tail = pending.partition(b'\n')
            pending[:] = tail
            try:
                event = json.loads(raw)
            except (ValueError, UnicodeError) as error:
                raise WorkerError('Invalid media worker response') from error
            if 'read' in event:
                processing_traffic.media_reads(source, event['read'],
                    kind='frame' if progress else 'probe', successful=event['ok'])
            elif 'cell' in event and progress:
                checkpoint('frame')
                progress()
            elif 'missed' in event and request['op'] == 'timeline':
                from .error_reporting import subprocess_failure
                subprocess_failure('frame-capture', tool=str(tool), timeout_seconds=20, **event['missed'])
            elif 'failure' in event:
                raise CaptureFailure(event['failure'])
            elif 'unavailable' in event:
                raise ValueError('Media unavailable')
            elif request['op'] in event and response is None:
                response = event[request['op']]
            else:
                raise WorkerError('Unexpected media worker response')

    try:
        result = task_control.run([str(worker)], input=payload, cwd=directory, capture_output=True,
                                  on_stdout=receive, timeout=timeout,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except InterruptedError:
        raise
    except OSError as error:
        raise WorkerError('Could not run media worker') from error
    if result.returncode:
        raise WorkerError(f'Media worker stopped ({result.returncode})')
    if pending or response is None:
        raise WorkerError('Incomplete media worker response')
    return response


def probe(tool, source, timeout):
    result = _invoke(tool, source, {'op': 'probe'}, timeout=timeout)
    match result:
        case [duration, int(width), int(height), str() | None, fps, 0 | 1] if (
                math.isfinite(duration) and (duration > 0 or duration == -1) and width >= 0
                and height >= 0 and math.isfinite(fps) and fps >= 0):
            return tuple(result)
    raise WorkerError('Invalid media metadata')


def avatar(worker, tool, root, source, output):
    request = dict(op='avatar', root=str(root))
    with bind(worker), tempfile.TemporaryDirectory(prefix='peach-avatar-') as temporary:
        # 最多六格。每格允许抽图 30 秒，测量 20 秒。
        status = _invoke(tool, source, request, timeout=300, directory=temporary)
        if status == 'dark':
            return False
        if status is not True:
            raise WorkerError('Invalid avatar response')
        shutil.copyfile(Path(temporary) / 'avatar.jpg', output)
        return True


def poster(worker, tool, root, source, cell, output):
    request = dict(op='poster', root=str(root), cell=cell)
    with bind(worker), tempfile.TemporaryDirectory(prefix='peach-poster-') as temporary:
        if _invoke(tool, source, request, timeout=30, directory=temporary) is not True:
            raise WorkerError('Invalid poster response')
        shutil.copyfile(Path(temporary) / 'poster.jpg', output)


def _threads():
    control = current_control()
    return {'low': 1, 'standard': 2}.get(control.mode) if control else None


def timeline_page(worker, tool, source, root, duration, interval, page, decode, directory, progress):
    request = dict(op='timeline', root=str(root), duration=duration, interval=interval,
                   page=page, decode=list(decode), threads=_threads())
    with bind(worker):
        slots = _invoke(tool, source, request, timeout=100 * 20 + 60, directory=directory, progress=progress)
    if type(slots) is not int or not 0 <= slots <= 100:
        raise WorkerError('Invalid timeline page')
    return slots


def sheet(tool, source, duration, decode, output, *, timeout, progress):
    request = dict(op='sheet', duration=duration, decode=list(decode), threads=_threads())
    with tempfile.TemporaryDirectory(prefix='peach-native-') as temporary:
        if _invoke(tool, source, request, timeout=timeout, directory=temporary, progress=progress) is not True:
            raise ValueError('Invalid media sheet')
        progress()
        shutil.copyfile(Path(temporary) / 'contact.jpg', output)
