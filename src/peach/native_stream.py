"""仅装入产品自带的 Rust 扩展。过渡期没有构建产物的源码安装仍可启动。"""
from contextlib import closing
from dataclasses import dataclass
from functools import cache
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
from stat import S_ISREG
import sys
from types import ModuleType


def load(directory: Path):
    name = '_peach_native'
    library = name + '.dll' if os.name == 'nt' else 'lib' + name + ('.dylib' if sys.platform == 'darwin' else '.so')
    path = directory / library
    if not path.is_file():
        return None
    spec = spec_from_file_location(name, path, loader=ExtensionFileLoader(name, str(path)))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@cache
def extension():
    root = (Path(sys._MEIPASS) / 'tools' / 'native' if getattr(sys, 'frozen', False)
            else Path(__file__).resolve().parents[2] / 'target' / 'release')
    return load(root)


def file_identity(stat):
    return (stat.st_size, stat.st_mtime_ns, getattr(stat, 'st_dev', 0), getattr(stat, 'st_ino', 0))


def local_job(binary, source, stat):
    if (not isinstance(stat, os.stat_result) or not isinstance(source, Path) or not source.is_absolute()
            or str(source).startswith(('\\\\', '//')) or not 0 < stat.st_ino < 1 << 64
            or not Path(binary).is_absolute() or not Path(binary).is_file()):
        return None
    return extension()


def read_local_artifact(path: Path) -> bytes:
    """只读固定目录中已发布的普通文件，整份响应沿用原来的长度与压缩契约。"""
    known = path.lstat()
    if not S_ISREG(known.st_mode):
        raise FileNotFoundError(path.name)
    local = source(path, known, 0, path.parent)
    if local is None:
        return path.read_bytes()
    with closing(local.open(None)) as reader:
        return b''.join(iter(lambda: reader.read(1024 * 1024), b''))


@dataclass(frozen=True)
class Source:
    path: Path
    root: Path
    identity: tuple[int, int, int, int]
    asset_id: int
    module: ModuleType

    def open(self, header):
        splice = None if header is None else (
            header.prefix, header.payload_start, header.payload_end, header.suffix)
        try:
            relative = Path(*self.path.parts[len(self.root.parts):])
            return self.module.Reader(self.root, relative, self.identity, splice)
        except (OSError, ValueError, OverflowError):
            from .media import MediaUnavailable
            raise MediaUnavailable(self.asset_id) from None

    def ranges(self, value, size, limit):
        from starlette.responses import MalformedRangeHeader, RangeNotSatisfiable
        try:
            return self.module.ranges(value, size, limit, False)
        except ValueError as error:
            raise MalformedRangeHeader(str(error)) from None
        except IndexError:
            raise RangeNotSatisfiable(size) from None

    def window(self, value, size):
        try:
            ranges = self.module.ranges(value, size, 1, True)
        except IndexError:
            return None
        if not ranges:
            return 0, size - 1, False
        start, stop = ranges[0]
        return start, stop - 1, True


def source(path, known, asset_id: int, root) -> Source | None:
    """仅接受原馆藏定位器核验过的普通文件。无稳定身份的挂载仍使用原读取器。"""
    if not isinstance(path, Path) or not path.is_absolute():
        return None
    if str(path).startswith(('\\\\', '//')):
        # Windows 本地缓存可有扩展长度前缀。网络卷和设备名不在这个入口内。
        drive = path.drive.removeprefix('\\\\?\\')
        if os.name != 'nt' or len(drive) != 2 or not drive[0].isalpha() or drive[1] != ':':
            return None
    if not isinstance(known, os.stat_result) or not S_ISREG(known.st_mode):
        return None
    stamp = (known.st_size, known.st_mtime_ns, known.st_dev, known.st_ino)
    if not all(isinstance(value, int) for value in stamp) or not 0 < known.st_ino < 1 << 64:
        return None
    from .platform import within_root
    if not isinstance(root, Path) or not within_root(path, root):
        from .media import MediaUnavailable
        raise MediaUnavailable(asset_id)
    module = extension()
    if module is None:
        return None
    return Source(path, root, stamp, asset_id, module)
