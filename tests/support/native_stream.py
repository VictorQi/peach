"""原 HTTP 服务和原生播放契约使用同一份调试扩展。"""
from functools import cache
import os
from pathlib import Path
import shutil
import subprocess
import sys

from peach import native_stream
from support.conditions import missing_prerequisite

ROOT = Path(__file__).resolve().parents[2]


def cargo_environment():
    return dict(os.environ, PYO3_PYTHON=sys.executable, PYO3_BUILD_EXTENSION_MODULE='1')


def build_release():
    subprocess.run(['cargo', 'build', '--locked', '--release', '--target-dir', 'target',
                    '-p', 'peach-media', '-p', 'peach-python'],
                   cwd=ROOT, check=True, timeout=600, env=cargo_environment())


def media_server(case, folder):
    from support.browser import chrome_executable
    from support.conditions import pin_capacity_reserve
    from support.ledger import fresh_ledger
    from tests.test_web_e2e import LoopbackLibraryServer, OfflineProxy, free_port

    node, chrome = shutil.which('node'), chrome_executable()
    if not node or not chrome:
        missing_prerequisite('原页面验收需要 Node 和 Chrome')
    build_release()

    class Server(LoopbackLibraryServer):
        root = folder
        data = root / 'peach-data'
        port = free_port()

        @classmethod
        def visit(cls, action, *, run_id=None, released=None):
            import psutil
            from peach import process_job

            children = []
            try:
                cls._start_server()
                # Windows 虚拟环境的启动器可以早于持有日志的解释器退出。
                parent = psutil.Process(cls.server.pid)
                children = parent.children(recursive=True)
                env = dict(os.environ, PEACH_E2E_ORIGIN=cls.origin, PEACH_E2E_CHROME=chrome,
                           PEACH_E2E_IMPORT_ROOT=str(folder / 'Fourth'), PEACH_E2E_SCAN_ID=str(run_id or ''))
                result = process_job.run([node, 'e2e/native-media.ts', action], cwd=ROOT / 'frontend',
                                         env=env, timeout=120 if action == 'seek' else 100, capture_output=True)
                case.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace'))
                if released is not None:
                    library = ROOT / 'target' / 'release' / '_peach_native.dll'
                    servers = [p for p in [parent, *children] if p.is_running()]
                    case.assertTrue(any(Path(m.path) == library for p in servers for m in p.memory_maps()))
                    case.assertFalse(any(Path(f.path) == released for p in servers for f in p.open_files()))
                    case.assertFalse(any(p.name().lower() == 'ffmpeg.exe' for p in parent.children(recursive=True)))
            finally:
                cls._stop_server()
                cls.proxy.log = None
                if getattr(cls, 'log', None):
                    cls.log.close()
                case.assertEqual(psutil.wait_procs(children, timeout=10)[1], [])

    Server.proxy = OfflineProxy()
    case.addCleanup(Server.proxy.close)
    (Server.data / 'database').mkdir(parents=True)
    pin_capacity_reserve(Server.data)
    Server.db = fresh_ledger(Server.data / 'database')
    return Server


@cache
def playback_module():
    if not shutil.which('cargo'):
        missing_prerequisite('原生播放契约需要 Rust 工具链')
    output = ROOT / 'build' / 'native-stream-tests'
    subprocess.run(['cargo', 'build', '--locked', '-p', 'peach-python', '--target-dir', str(output)],
                   cwd=ROOT, env=cargo_environment(), check=True, timeout=600)
    native = native_stream.load(output / 'debug')
    if native is None:
        raise AssertionError('未生成播放扩展')
    return native


def link_directory(link, target):
    """在临时数据根内构造跨库的目录链接。Windows 使用无需管理员权限的本地联接。"""
    if os.name != 'nt':
        link.symlink_to(target, target_is_directory=True)
        return
    subprocess.run(['pwsh', '-NoProfile', '-Command',
                    'New-Item -ItemType Junction -Path $env:TEST_ALIAS -Target $env:TEST_TARGET '
                    '-ErrorAction Stop | Out-Null'], check=True, timeout=30,
                   env=dict(os.environ, TEST_ALIAS=str(link), TEST_TARGET=str(target)))
