"""照片、样张和实体图共用一次缩放。调用方持有来源快照和待发布的临时文件。"""
import os
from pathlib import Path
import threading

from PIL import Image, ImageOps

from . import artifact_rules, native_stream
from .fsutil import atomic_path
from .smb_media import SmbResource

# 每种缓存的目标锁彼此独立。跨目录限制同时持有全尺寸像素的任务数。
DECODE_SLOTS = threading.BoundedSemaphore(2)


def cache_paths_safe(*paths: Path) -> bool:
    """应用管理的缓存目标不可由链接重定向。调用方先解析所选媒体库的根。"""
    try:
        return all(path.resolve() == path for path in paths)
    except (OSError, ValueError):
        return False


def write_thumbnail(source: Path | SmbResource, target: Path, edge: int, quality: int | None = None) -> None:
    module = native_stream.extension() if isinstance(source, Path) else None
    with source.open('rb') as file, DECODE_SLOTS:
        if module is not None:
            length = os.fstat(file.fileno()).st_size
            if length <= module.thumbnail_limit():
                data = file.read(length + 1)
                if len(data) != length:
                    raise ValueError('image changed during read')
                encoded = module.thumbnail(data, edge, quality)
                if encoded is not None:
                    target.write_bytes(encoded)
                    return
                file.seek(0)
        # 旧的源码安装、网络资源、超出内存读取预算和其它格式仍使用原有解码器。
        with Image.open(file) as opened:
            image = ImageOps.exif_transpose(opened)
            if image.mode not in {'RGB', 'L'}:
                image = image.convert('RGB')
            if quality is None:
                image.thumbnail((edge, edge * 8), Image.Resampling.LANCZOS)
                image.save(target, 'JPEG', quality=82, optimize=True)
            else:
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                image.save(target, 'WEBP', quality=quality, method=4)


class SourceChanged(ValueError):
    """缩图期间原件已经被替换，调用者应重新取源。"""


def publish_thumbnail(source: Path | SmbResource, destination: Path, edge: int,
                      quality: int | None = None, *, rule_path: Path | None = None) -> None:
    """调用方持有目标锁。旧代次不能替换缓存，也不能登记为新原件的派生图。"""
    stamp = artifact_rules.fingerprint(source)
    with atomic_path(destination) as temporary:
        write_thumbnail(source, temporary, edge, quality)
        if stamp != artifact_rules.fingerprint(source):
            raise SourceChanged
    if not artifact_rules.remember(destination, source=source, source_fingerprint=stamp, rule_path=rule_path):
        raise SourceChanged
