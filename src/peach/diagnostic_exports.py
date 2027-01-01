"""诊断 ZIP 的后台生成、进度与取消；产物只写本机缓存目录。"""
from __future__ import annotations

import io
import os
import re
from stat import S_ISREG
import threading
from time import monotonic

from . import native_stream
from .jobs import BackgroundJob, DiskSpaceDenied, require_free_space
from .scraping_diagnostics import ExportCancelled, ZIP_LIMIT, selected_codes
from .task_stages import stage as stage_fields
from .os_errors import UserFileNotFoundError
from .user_messages import UserValueError

DOWNLOAD_SECONDS = 60 * 60


def _action(state, event, identity=None):
    status = state.get('status', 'idle')
    current = identity is not None and identity == state.get('job_id')
    if module := native_stream.extension():
        return module.diag_export(status, event, current)
    if event == 'start' and status in ('idle', 'complete', 'cancelled', 'failed'):
        return 'start'
    if current:
        if event == 'cancel' and status in ('running', 'cancelling', 'complete', 'cancelled', 'failed'):
            return 'cancel' if status == 'running' else 'keep'
        if event == 'publish' and status == 'running':
            return 'publish'
        if event == 'download' and status == 'complete':
            return 'download'
    return 'reject'


class _Pending(io.BufferedRandom):
    """独占创建并保持同一句柄，原先按路径写入的调用方仍能取到临时文件名。"""
    def __fspath__(self):
        return os.fspath(self.name)


def _regular(path):
    if any(folder.is_symlink() or folder.is_junction() for folder in (path.parent, path.parent.parent)):
        return None
    try:
        info = path.lstat()
    except OSError:
        return None
    return info if S_ISREG(info.st_mode) else None


def _discard(path, known):
    actual = _regular(path)
    if actual and native_stream.file_identity(actual) == native_stream.file_identity(known):
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            from .error_reporting import local_event
            local_event('diagnostic-export-cleanup', error=type(error).__name__)


class DiagnosticExports:
    def __init__(self, config, *, runs=None):
        self.config = config
        self.root = config.directory('generated') / 'diagnostic-exports'
        self.job = BackgroundJob('PeachDiagnosticExport', task_key='diagnostic-export', runs=runs)
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.closed = False

    def _published(self, *, discard=False):
        # 任务摘要只持久化标量。路径、文件身份和有效期均不进入账本或 HTTP 响应。
        state = self.job.snapshot() or {'status': 'idle'}
        artifact = state.pop('_artifact', None)
        if not artifact:
            return state, None
        known, deadline = artifact
        identity = state['job_id']
        path = self.root / f'{identity}.zip'
        if discard or self.closed or monotonic() >= deadline or state['status'] != 'complete':
            _discard(path, known)
        else:
            current = _regular(path)
            if current and native_stream.file_identity(current) == native_stream.file_identity(known):
                state['download_url'] = f'/api/diagnostics/exports/{identity}/download'
                return state, known
        return {'status': 'idle'}, None

    def snapshot(self):
        with self.lock:
            return self._published()[0]

    def start(self, kind, codes='', *, report=None, browser=None):
        if kind not in ('support', 'scraping'):
            raise UserValueError('errors.diagnosticExports.chooseKind')
        selected_codes(codes)
        with self.lock:
            if self.closed or _action(self.job.snapshot() or {}, 'start') != 'start':
                raise UserValueError('errors.diagnosticExports.alreadyRunning')
            self._published(discard=True)
            self.cancelled = cancelled = threading.Event()

            def work(identity):
                def progress(**values):
                    if cancelled.is_set():
                        raise ExportCancelled()
                    self.job.update(identity, **values)

                def write(destination):
                    if kind == 'scraping':
                        from .scraping_diagnostics import bundle_to
                        bundle_to(self.config, destination, codes=codes, progress=progress, cancelled=cancelled.is_set)
                    else:
                        from .support_bundle import bundle_to
                        progress(**stage_fields('diagnostics.readSystem'), done=0, total=0)
                        try:
                            facts = report() if callable(report) else report
                        except Exception:
                            facts = None
                        bundle_to(destination, config=self.config, report=facts, browser=browser,
                                  progress=progress, cancelled=cancelled.is_set)

                try:
                    self._produce(identity, cancelled, write)
                except ExportCancelled:
                    self.job.update(identity, status='cancelled', **stage_fields('diagnostics.cancelled'), error='')
                except DiskSpaceDenied as error:
                    raise DiskSpaceDenied(error.code, {**error.params, 'path': '<path>'}) from None
                except OSError as error:
                    raise UserValueError('errors.diagnosticExports.fileNotReady') from error

            self.job.start(work, restart=True, initial={'kind': kind, **stage_fields('diagnostics.prepare'),
                                                        'done': 0, 'total': 0, 'files': 0, 'rows': 0})
            return self._published()[0]

    def _produce(self, identity, cancelled, write):
        if cancelled.is_set():
            raise ExportCancelled()
        if any(folder.is_symlink() or folder.is_junction() for folder in (self.root, self.root.parent)):
            raise UserValueError('errors.diagnosticExports.fileNotReady')
        self.root.mkdir(parents=True, exist_ok=True)
        require_free_space(self.root, ZIP_LIMIT / 1024**3)
        pending = self.root / f'{identity}.part'
        final = self.root / f'{identity}.zip'
        created = None
        try:
            with _Pending(io.FileIO(pending, 'x+')) as output:
                created = os.fstat(output.fileno())
                write(output)
            with self.job.editing(identity) as state:
                if cancelled.is_set() or _action(state or {}, 'publish', identity) != 'publish':
                    raise ExportCancelled()
                known = _regular(pending)
                if (not known or not os.path.samestat(created, known) or not 0 < known.st_size <= ZIP_LIMIT
                        or os.path.lexists(final)):
                    raise UserValueError('errors.diagnosticExports.fileNotReady')
                pending.rename(final)
                state.update(status='complete', **stage_fields('diagnostics.done'), bytes=known.st_size,
                             _artifact=(known, monotonic() + DOWNLOAD_SECONDS))
        finally:
            if created and (current := _regular(pending)) and os.path.samestat(created, current):
                _discard(pending, current)

    def _signal(self, state):
        self.cancelled.set()
        if run_id := state.get('run_id'):
            # 非恢复型导出可能停在任务中心的暂停点，按本轮标识唤醒，不清空已完成的回执。
            from . import task_control
            task_control.shutdown(self.job.runs.database.db_path, run_id)

    def cancel(self, identity):
        with self.lock:
            with self.job.editing(identity) as state:
                action = _action(state or {}, 'cancel', identity)
                if action == 'reject':
                    raise UserValueError('errors.diagnosticExports.jobChanged')
                if action == 'cancel':
                    self._signal(state)
                    state.update(status='cancelling', **stage_fields('diagnostics.cancelling'))
            return self._published()[0]

    def stop(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            state = self.job.snapshot() or {}
            if state.get('status') == 'running':
                self._signal(state)
            thread = self.job.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(2)
        with self.lock:
            self._published(discard=True)

    def download(self, identity, *, with_stat=False):
        if not re.fullmatch(r'[a-f0-9]{32}', identity):
            raise UserFileNotFoundError('errors.diagnosticExports.jobNotFound')
        with self.lock:
            state, known = self._published()
            if _action(state, 'download', identity) != 'download' or not known:
                raise UserFileNotFoundError('errors.diagnosticExports.fileNotReady')
            path = self.root / f'{identity}.zip'
            name = 'peach-scraping.zip' if state['kind'] == 'scraping' else 'peach-support.zip'
            return (path, name, known) if with_stat else (path, name)


class ArchiveReader:
    """先打开并核实文件身份，再发响应头。整份与分段请求共用一次打开。"""
    def __init__(self, path, known):
        self.path = path
        self.known = known
        self.source = native_stream.source(path, known, 0, path.parent)

    def open(self, _header):
        from fastapi import HTTPException
        from .media import MediaUnavailable
        from .user_messages import message_fields
        try:
            if self.source is not None:
                return self.source.open(None)
            handle = self.path.open('rb')
            try:
                if native_stream.file_identity(os.fstat(handle.fileno())) != native_stream.file_identity(self.known):
                    raise FileNotFoundError()
                return handle
            except BaseException:
                handle.close()
                raise
        except (OSError, MediaUnavailable):
            raise HTTPException(404, message_fields('errors.diagnosticExports.fileNotReady')) from None

    def ranges(self, value, size, limit):
        if self.source is not None:
            return self.source.ranges(value, size, limit)
        from starlette.responses import FileResponse
        return FileResponse._parse_range_header(value, size)


_MANAGER_LOCK = threading.Lock()


def stop(state):
    with _MANAGER_LOCK:
        exports = getattr(state, 'diagnostic_exports', None)
    if exports is not None:
        exports.stop()


def manager(request):
    from . import settings_file
    with _MANAGER_LOCK:
        state = request.app.state
        if not hasattr(state, 'diagnostic_exports'):
            state.diagnostic_exports = DiagnosticExports(settings_file.load_config(),
                                                         runs=state.web_contract.task_runs)
        return state.diagnostic_exports
