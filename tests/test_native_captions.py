"""字幕文件和原播放器共享转换契约、同目录约束及语言优先级。"""
import asyncio
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from peach import native_stream, routes_subtitles, subtitles
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module, playback_sample


class CaptionText(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def test_strict_decode_matches_every_two_byte_input_and_rejects_unknown_bytes(self):
        def decoded(call, raw):
            try:
                return call(raw)
            except (UnicodeDecodeError, subtitles.SubtitleUndecodable):
                return None

        mismatches = []
        with patch.object(native_stream, 'extension', return_value=None):
            for number in range(65536):
                raw = number.to_bytes(2, 'big')
                old = decoded(subtitles.decode, raw)
                new = self.native.caption_decode(raw)
                if old != new:
                    mismatches.append((number, old, new))
        self.assertEqual((len(mismatches), mismatches[:4]), (0, []))

    def test_boms_legacy_combinations_and_truncated_sequences_follow_the_original_order(self):
        rng = random.Random(0xD3C0DE)
        inputs = [bytes.fromhex(x) for x in ('fffe0000', '0000feff', 'efbbbf', 'fffe00', '81ff8181', '81308130')]
        for codec in ('utf-8-sig', 'utf-16', 'utf-32', 'gbk', 'big5', 'shift_jis'):
            for text in ('字幕', '台詞', '半角ﾃｽﾄ', '中文测试', 'A🌠'):
                try:
                    inputs.append(text.encode(codec))
                except UnicodeEncodeError:
                    continue
        inputs.extend(rng.randbytes(rng.randrange(1, 48)) for _ in range(4096))
        with patch.object(native_stream, 'extension', return_value=None):
            for raw in inputs:
                try:
                    expected = subtitles.decode(raw)
                except subtitles.SubtitleUndecodable:
                    expected = None
                self.assertEqual(self.native.caption_decode(raw), expected, raw.hex())
        with self.assertRaises(ValueError):
            self.native.caption_decode(b'z' * ((4 << 20) + 1))

    def test_generated_timelines_keep_tags_fields_commas_sorting_and_line_breaks(self):
        rng = random.Random(0x5B71)
        bodies = ['<i>italics</i>', '<FoNT color="#fff">字幕</FONT>', '{\\b1}hello,there{\\b0}',
                  'line\\Nnext\\hword', '', '{unfinished', ' A & B ', '<u>dialogue</u>', '《第一集》']
        cases = [('srt', ''), ('srt', '1\n00:00:01,1 --> 00:00:02,2\n\n'),
                 ('ass', '[Events]\nFormat: Start,End,Text\nDialogue: 0:00:00.01,0:00:02.22,hello,world'),
                 ('ssa', '[events]\nFormat: End,Start,Text\nDialogue: 0:00:07.1,0:00:05.333,hello\\Nworld'),
                 ('vtt', 'WEBVTT\n\nNOTE keep --> metadata'), ('vtt', '\ufeff  WEBVTT\n')]
        for _ in range(1024):
            fmt = rng.choice(('srt', 'ssa', 'ass', 'vtt'))
            lines = ['[Events]', 'Format: End,Style,Start,Text'] if fmt in ('ssa', 'ass') else []
            for i in range(rng.randint(1, 7)):
                def timestamp():
                    return f'{rng.randrange(120)}:0{rng.randrange(10)}:{rng.randrange(64):02}.{rng.randrange(1000)}'
                a, b, body = timestamp(), timestamp(), rng.choice(bodies)
                if fmt in ('srt', 'vtt'):
                    lines.extend([str(i), f'{a} --> {b} line:80%', body, ''])
                else:
                    lines.append(f'Dialogue: {b},Default,{a},{body}')
            cases.append((fmt, rng.choice(('\n', '\r\n', '\r')).join(lines)))
        with patch.object(native_stream, 'extension', return_value=None):
            for fmt, text in cases:
                data = text.encode()
                expected = subtitles.to_webvtt(data, fmt)
                self.assertEqual(self.native.caption_vtt(data, fmt), expected, (fmt, text[:120]))

    def test_large_unfinished_overrides_are_bounded_and_bitmap_subtitles_stay_unplayable(self):
        data = b'00:00:01,0 --> 00:00:02,1\n' + b'{' * 65536
        self.assertEqual(self.native.caption_vtt(data, 'srt'), 'WEBVTT\n\n00:00:01.000 --> 00:00:02.100\n'
                         + '{' * 65536 + '\n')
        self.assertIsNone(self.native.caption_vtt(b'\x81 ', 'srt'))
        with self.assertRaises(ValueError):
            self.native.caption_vtt(b'sample', 'sub')


class UploadLifecycle(unittest.IsolatedAsyncioTestCase):
    async def test_upload_does_not_decode_or_parse_on_the_asgi_loop(self):
        class Request:
            async def stream(self):
                yield b'1\n00:00:00,000 --> 00:00:02,000\n'
                yield b'sample\n'

        original = routes_subtitles.subtitle_search.convert

        def convert(*args):
            with self.assertRaises(RuntimeError):
                asyncio.get_running_loop()
            return original(*args)

        with patch.object(routes_subtitles.subtitle_search, 'convert', side_effect=convert):
            result = await routes_subtitles.convert_subtitle(Request(), 'movie.srt')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.body, b'WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nsample\n')


class CaptionTracks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    def test_directory_pairing_preserves_explicit_names_compound_suffixes_versions_and_code_fallback(self):
        rng = random.Random(0x5A17)
        tokens = ['en', 'ja', '日文', 'zh-CN', 'zh-hAnt', '繁中', 'sdh', 'CH', '4K', 'forced', 'jp', 'part', '']
        videos = ['A.ZH.mp4', 'A.mkv', 'A.mp4', 'B.MP4', 'ABC-123 other.mkv', 'STRASSE.webm', 'name.4k.mov']
        names = ['ABC-123.en.srt', 'Straße.chs.srt', 'A.zh-CN.ssa', 'B.chs.forced.sdh.srt', 'ABCD.sub']
        for _ in range(650):
            base = rng.choice(['A', 'B', 'ABC-123', 'name', 'Straße', 'English', '不匹配', '.hidden', 'a.b'])
            tail = ''.join(rng.choice('.-_ ') + rng.choice(tokens) for _ in range(rng.randrange(5)))
            names.append(base + tail + rng.choice(['.sub', '.ass', '.ssa', '.srt', '.VTT']))
        stats = {name: (35, 's0') for name in names}
        with patch.object(native_stream, 'extension', return_value=None):
            expected = subtitles.directory_sidecars(self.root, stats, videos)
            singles = [(subtitles.language_of(n), subtitles.pair(n, videos)) for n in names[:24]]
        with patch.object(native_stream, 'extension', return_value=self.native), \
             patch.object(subtitles, '_split_tail', side_effect=AssertionError('legacy matcher')):
            actual = subtitles.directory_sidecars(self.root, stats, videos)
            self.assertEqual([(subtitles.language_of(n), subtitles.pair(n, videos)) for n in names[:24]], singles)
        self.assertEqual(actual, expected)
        self.assertEqual(self.native.preferred_chinese(['ja', 'zh-Hant', 'zh', 'zh-CN', 'zh-Hans']), 3)
        self.assertEqual(self.native.preferred_chinese(['en', 'zh-TW', 'zh-HK']), 1)
        self.assertIsNone(self.native.preferred_chinese(['EN', 'jpn']))

    def test_read_once_rejects_traversal_growth_and_directory_links_to_a_different_root(self):
        from support.native_stream import link_directory
        root = self.root / 'media'
        root.mkdir()
        other = self.root / 'other'
        other.mkdir()
        clip = other / 'clip.srt'
        clip.write_bytes(b'other track')
        link_directory(root / 'junction', other)
        for relative in (clip, Path('..') / 'other' / clip.name, Path('junction') / clip.name):
            with self.assertRaises(OSError):
                self.native.caption_read(root, relative)
        sample = root / 'clip.en.srt'
        sample.write_bytes(b'manual')
        for relative in (Path('..') / 'other' / 'movie.mp4', Path('junction') / 'movie.mp4'):
            with self.assertRaises(OSError):
                self.native.caption_list(root, relative, {'.srt'})
        (root / 'ignore.txt').touch()
        self.assertEqual(self.native.caption_list(root, Path('clip.mp4'), {'.srt'}), ['clip.en.srt'])
        self.assertEqual(self.native.caption_read(root, Path(sample.name)), b'manual')
        sample.write_bytes(b's' * (4 << 20))
        self.assertEqual(len(self.native.caption_read(root, Path(sample.name))), 4 << 20)
        with sample.open('ab') as stream:
            stream.write(b's')
        self.assertIsNone(self.native.caption_read(root, Path(sample.name)))
        sample.unlink()
        self.assertEqual(clip.read_bytes(), b'other track')

    def test_discovery_cannot_list_another_library_through_the_movie_directory(self):
        from types import SimpleNamespace
        from peach import web_subtitle_tracks
        from support.native_stream import link_directory

        root, other = self.root / 'allowed', self.root / 'elsewhere'
        root.mkdir()
        other.mkdir()
        alias = root / 'library'
        link_directory(alias, other)
        (other / 'movie.mp4').write_bytes(b'movie')
        (other / 'movie.en.srt').write_bytes(b'private')
        asset = SimpleNamespace(path=str(alias / 'movie.mp4'))
        fs = SimpleNamespace(allowed_roots=(root,))
        state = SimpleNamespace(media_engine=SimpleNamespace(filesystem=fs))
        for module in (self.native, None):
            with patch.object(native_stream, 'extension', return_value=module):
                self.assertEqual(web_subtitle_tracks._sidecar_rows(state, asset, []), [])
                row = {'path': str(alias / 'movie.en.srt')}
                data, note = web_subtitle_tracks._subtitle_bytes(state, asset, row)
                self.assertIsNone(data)
                self.assertIn(note, ('outsideFolder', 'notFound'))

    def test_concurrent_positions_do_not_open_a_locked_manifest_to_canonicalize_leaf_names(self):
        from concurrent.futures import ThreadPoolExecutor
        from peach.subtitle_memory import SubtitleMemory

        store = SubtitleMemory(self.root, 'item:7')
        resolve = Path.resolve

        def occupied(path, *args, **kwargs):
            if path.name in ('subtitles.json', 'subtitles.json.lock'):
                raise PermissionError('reader holds this file')
            return resolve(path, *args, **kwargs)

        with patch.object(Path, 'resolve', occupied), ThreadPoolExecutor(max_workers=4) as queue:
            list(queue.map(store.patch, [{'position': {'seconds': n, 'updated_at': n}} for n in range(1, 17)]))
        self.assertEqual(store.read()['position'], {'seconds': 16, 'updated_at': 16})

    def test_a_saved_manifest_and_tracks_never_follow_a_different_video_directory(self):
        from peach.subtitle_memory import SubtitleMemory
        from support.native_stream import link_directory

        first = SubtitleMemory(self.root, 'item:1')
        second = SubtitleMemory(self.root, 'item:2')
        original = first.update('file:demo', {'key': 'file:demo', 'name': 'demo.srt', 'text': 'WEBVTT\n\n'})
        link_directory(second.root, first.root)
        before = {p.name: p.read_bytes() for p in first.root.iterdir()}
        with self.assertRaises(ValueError):
            second.read()
        with self.assertRaises(ValueError):
            second.update(None)
        self.assertIsNone(second.track_path(original['tracks'][0]['file']))
        self.assertEqual(before, {p.name: p.read_bytes() for p in first.root.iterdir()})


class OriginalCaptionPlayer(unittest.TestCase):
    @windows_ledger_roots
    def test_import_shift_close_and_restore_in_original_player(self):
        server, movie = playback_sample(self)
        server.visit('captions', released=movie)
        manifest, = server.data.rglob('subtitles.json')
        saved = json.loads(manifest.read_text(encoding='utf-8'))
        track, = saved['tracks']
        self.assertEqual(track['name'], 'Demo.ass')
        self.assertEqual(saved['selected'], track['key'])
        self.assertEqual(saved['subtitle_offsets'], {track['key']: 500})
        self.assertAlmostEqual(saved['position']['seconds'], 6, delta=0.5)
        self.assertEqual((manifest.parent / track['file']).read_bytes(),
                         'WEBVTT\n\n00:00:00.000 --> 00:00:11.990\n新字幕,第二句\n'.encode())
