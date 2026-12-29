"""仅用于两份四秒 testsrc2 样片的外部 OCR 应答。生产代码不读取本模块。"""
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

from PIL import Image

from peach.image_ocr import ImageReader, OcrUnavailable


# 同一 FFmpeg 样片，按 16:15 和 1:1 分别生成九宫格后在 Windows 简体中文引擎逐格记录。
_TEXT = {
    (960, 720): ['', '', '', '亻 ： 了 01 ． 6 〕', '', '： ： GV- ． 440', '： ： GV- ． 84e', '： 了 03 ． 烈', ''],
    (960, 768): ['', '1 ： 《 · 7f', '', '', '', '', '', '1 ： 《 ： 03 · Z09', ''],
}


def recorded_tiles(paths):
    if [path.name for path in paths] != [f'{n}.png' for n in range(9)]:
        raise AssertionError('九宫格拆图不完整')
    sizes = set()
    for path in paths:
        with Image.open(path) as tile:
            tile.load()
            if tile.format != 'PNG' or tile.mode != 'RGB':
                raise AssertionError('样片送入 OCR 的画面格式有误')
            sizes.add(tile.size)
    if len(sizes) != 1 or not sizes <= _TEXT.keys():
        raise AssertionError(f'样片拆图尺寸有误 {sizes}')
    return list(_TEXT[sizes.pop()])


def first_scan(command, **options):
    """有简体中文 OCR 的 Windows 使用安装入口；仅明确缺语言包时使用已录制的外部响应。"""
    if command[1:] != ['process', 'configured'] or not Path(command[0]).is_file():
        raise AssertionError('托盘首扫未使用预期的命令行入口')
    try:
        ImageReader(Path(options['env']['PEACH_DATA_ROOT']))._windows([])
    except OcrUnavailable as error:
        if not error.engine or 'Windows OCR language unavailable: zh-Hans-CN' not in error.reason:
            raise
        print('Windows 未安装简体中文 OCR，首扫回放两份样片的逐格识别结果。', flush=True)
        command = [sys.executable, '-X', 'utf8', '-m', 'tests.support.native_ocr', *command[1:]]
    return subprocess.Popen(command, **options)


if __name__ == '__main__':
    from peach.error_reporting import cli_main

    with patch.object(ImageReader, '_read', side_effect=recorded_tiles):
        raise SystemExit(cli_main())
