"""直播放流契约。普通文件沿用 Starlette，虚拟头沿用原播放器区间语义。"""
from __future__ import annotations

import asyncio
from contextlib import closing
import os
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, streaming
from peach.mp4repair import RepairedHeader
from support.conditions import missing_prerequisite, windows_ledger_roots
from support.native_stream import link_directory, media_server, playback_module


def setUpModule():
    global native
    native = playback_module()


def identity(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino


class NativeBoundary(unittest.TestCase):
    def test_regular_and_virtual_generated_ranges_match_the_existing_parsers(self):
        from starlette.responses import FileResponse, MalformedRangeHeader, RangeNotSatisfiable
        rng = random.Random(943850)
        cases = ['bytes=-0', 'bytes=0-0', 'bytes=--3', 'bytes=0--+4', 'bytes=1--0', 'bytes=1-- 1',
                 'bytes=4-8,1-2,0-3', 'Bytes=+1-7', 'bytes=5_3-', 'bytes=3-' + '7' * 4301,
                 'bytes=2-9,xxx,22-27', 'bytes=-' + '4' * 400, ' ', 'bytes= -2', 'bytes= - 5 ']
        cases.extend('bytes=' + ''.join(rng.choices('0-5-,_+39 1', k=rng.randrange(17))) for _ in range(2048))
        for value in cases:
            size = rng.choice((1, 4, 64, 10**14))
            with self.subTest(value=value[:80], size=size):
                try:
                    expected = FileResponse._parse_range_header(value, size)
                except MalformedRangeHeader as error:
                    with self.assertRaises(ValueError) as caught:
                        native.ranges(value, size, FileResponse.max_ranges, False)
                    self.assertEqual(str(caught.exception), error.content)
                except RangeNotSatisfiable:
                    with self.assertRaises(IndexError):
                        native.ranges(value, size, FileResponse.max_ranges, False)
                else:
                    self.assertEqual(native.ranges(value, size, FileResponse.max_ranges, False), expected)
                virtual = streaming._requested_range({'headers': [(b'range', value.encode())]}, size)
                if virtual is None:
                    with self.assertRaises(IndexError):
                        native.ranges(value, size, 1, True)
                else:
                    start, end, partial = virtual
                    self.assertEqual(native.ranges(value, size, 1, True), [(start, end + 1)] if partial else [])

    def test_generated_smb_windows_match_including_empty_files_and_multiple_ranges(self):
        from peach import smb_media
        rng = random.Random(2839117)
        headers = [None, '', 'bytes=0-', 'bytes=-0', 'bytes=--9', 'bytes=0-1,5-9',
                   'bytes=3-7', 'Bytes=2-8', 'bytes= 1-3 ', 'bytes=+1-4', 'bytes=2-',
                   'bytes=04-8', 'bytes=-400', 'bytes=0-' + '0' * 4500, 'bytes=4-1']
        headers += ['bytes=' + ''.join(rng.choices('0_1-9+ 32-,', k=rng.randrange(14))) for _ in range(1024)]

        def results(module):
            with patch.object(native_stream, 'extension', return_value=module):
                for value in headers:
                    for size in (0, 3, 19, 1 << 38):
                        try:
                            yield smb_media.byte_range(value, size)
                        except ValueError:
                            yield 'refused'

        expected = list(results(None))
        bridge = SimpleNamespace(smb_range=Mock(wraps=native.smb_range))
        self.assertEqual(list(results(bridge)), expected)
        self.assertEqual(bridge.smb_range.call_count, len(expected))

    def test_pointer_responses_preserve_signed_text_and_do_not_echo_errors(self):
        from peach import strm
        valid = b'https://media.invalid/media%2Bclip?a=b%2Bc&n=1'
        cases = [valid, b'\xef\xbb\xbf#EXTM3U\r\n \r\n' + valid + b'\r\n',
                 b'# comment\x1c' + valid, b'\xff', b'', b'file:///unavailable', b'https://secret@invalid/',
                 valid + b'\n' + valid, valid + b'\0', b'# ignored', b'x' * (strm.MAX_BYTES + 1)]
        rng = random.Random(550418)
        for _ in range(80):
            end = rng.choice(('\n', '\r\n', '\r', '\x0b', '\x85', '\u2028', '\u2029')).encode()
            cases.append(end.join(rng.choices((b'', b'  # comment', b'#', valid, b'\xff'), k=rng.randrange(8))))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            first = root / 'source.strm'
            second = root / 'second.strm'
            module = SimpleNamespace(Reader=Mock(wraps=native.Reader), pointer=Mock(wraps=native.pointer))
            for index, content in enumerate(cases):
                first.write_bytes(content)
                second.write_bytes(content)
                with self.subTest(case=index):
                    with patch.object(native_stream, 'extension', return_value=None):
                        try:
                            expected = strm.read_target(first)
                            error = None
                        except ValueError as original:
                            error = original.code
                    with patch.object(native_stream, 'extension', return_value=module):
                        source = native_stream.source(second, second.stat(), 2, root)
                        if error:
                            with self.assertRaises(ValueError) as failure:
                                strm.read_target(second, source)
                            self.assertEqual(failure.exception.code, error)
                            self.assertNotIn('secret', str(failure.exception))
                        else:
                            self.assertEqual(strm.read_target(second, source), expected)
        self.assertEqual(module.Reader.call_count, len(cases))
        self.assertGreater(module.pointer.call_count, 80)

    def test_open_rejects_an_absolute_name_parent_traversal_and_links_outside_the_root(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            allowed = root / 'allowed'
            other = root / 'other'
            allowed.mkdir()
            other.mkdir()
            outside = other / 'outside.mp4'
            outside.write_bytes(b'separate library')
            link_directory(allowed / 'linked', other)
            stamp = identity(outside)
            for name in (outside, Path('..') / 'other' / outside.name, Path('linked') / outside.name):
                with self.subTest(name=name.name), self.assertRaises((ValueError, OSError)):
                    native.Reader(allowed, name, stamp, None)
            with patch.object(native_stream, 'extension', return_value=native):
                from peach.media import MediaUnavailable
                with self.assertRaises(MediaUnavailable):
                    native_stream.source(outside, outside.stat(), 1, allowed)

    def test_handle_rejects_changed_generation_and_late_reads_after_repeated_close(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / '本地视频.mp4'
            path.write_bytes(b'12345678')
            old = identity(path)
            reader = native.Reader(path.parent, path.name, old, (b'ABC', 2, 6, b'DE'))
            try:
                self.assertEqual(reader.read(5), b'ABC34')
                self.assertEqual(reader.read(8), b'56DE')
                self.assertEqual(reader.seek(2), 2)
                self.assertEqual(reader.read(25), b'C3456DE')
                self.assertEqual(reader.read(1), b'')
                with self.assertRaises((ValueError, OSError)):
                    reader.seek(10)
            finally:
                reader.close()
                reader.close()
            with self.assertRaises(ValueError):
                reader.read(1)
            replacement = path.with_name('replacement.mp4')
            replacement.write_bytes(b'87654321')
            os.utime(replacement, ns=(old[1], old[1]))
            os.replace(replacement, path)
            self.assertEqual(identity(path)[:2], old[:2])
            self.assertNotEqual(identity(path)[3], old[3])
            with self.assertRaises(OSError):
                native.Reader(path.parent, path.name, old, None)
            with self.assertRaises(OSError):
                native.Reader(path.parent, path.name, identity(path), (b'bad', 0, 9, b''))


    @windows_ledger_roots
    def test_original_player_seeks_changes_subtitles_resumes_and_closes_the_local_reader(self):
        from peach import media_imports, settings_file
        from peach.ffmpeg import FFmpegResolver

        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        Server = media_server(self, Path(scratch.name).resolve())
        ffmpeg = FFmpegResolver(Server.root).ffmpeg()
        if ffmpeg is None:
            missing_prerequisite('播放样片需要 FFmpeg')
        config = settings_file.PeachConfig(Server.data, Server.data / settings_file.SETTINGS_FILENAME,
            present=True, data_root_found=True, server=settings_file.ServerSettings(port=Server.port))
        folder = Server.root / 'Fourth'
        folder.mkdir()
        config, _ = media_imports.prepare(config, str(folder))
        settings_file.write(config)
        movie = folder / 'fourthmovie.mp4'
        subprocess.run([str(ffmpeg.path), '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                        'testsrc2=s=720x576:r=25:d=12', '-f', 'lavfi', '-i',
                        'sine=frequency=440:sample_rate=48000:duration=12', '-vf', 'setsar=16/15',
                        '-c:v', 'libx264', '-threads', '2', '-preset', 'ultrafast', '-c:a', 'aac', str(movie)],
                       cwd=Server.root, timeout=30, check=True)
        for language, line in [('en', 'Peach sample'), ('chs', '本地示例')]:
            movie.with_suffix(f'.{language}.srt').write_text(
                '1\n00:00:00,000 --> 00:00:11,900\n' + line + '\n', encoding='utf-8')
        with closing(sqlite3.connect(Server.db)) as conn:
            conn.execute("INSERT INTO asset(location,path,name,medium,duration,width,height,has_audio,size) "
                         "VALUES('local',?,?,'video',12,768,576,1,?)", (str(movie), movie.name, movie.stat().st_size))
            conn.commit()
        Server.visit('seek', released=movie)

    @windows_ledger_roots
    def test_windows_bundle_loads_only_its_own_reader_and_ships_native_notices(self):
        root = Path(__file__).resolve().parents[1]
        subprocess.run(['pwsh', '-NoProfile', '-File', 'scripts/build_native_media.ps1',
                        '-TargetDirectory', 'target'], cwd=root, check=True, timeout=600)
        release = root / 'target' / 'release'
        library = release / '_peach_native.dll'
        self.assertTrue(library.is_file())
        notices = (release / 'THIRD_PARTY_NATIVE.txt').read_text('utf-8')
        for name in ('pyo3 ', 'winapi-util ', 'pyo3-ffi ', 'Copyright', 'enough ', 'webpx ', 'libwebp-sys ',
                     'Copyright (c) 2026 Imazen', 'Google Inc.', 'Additional IP Rights Grant (Patents)'):
            self.assertIn(name, notices)
        with tempfile.TemporaryDirectory() as temp:
            frozen = Path(temp).resolve()
            tools = frozen / 'tools' / 'native'
            tools.mkdir(parents=True)
            shutil.copyfile(library, tools / library.name)
            sample = frozen / '片段.mp4'
            sample.write_bytes(b'0123456789')
            code = """
import sys
from pathlib import Path
from peach import native_stream
sys.frozen = True
root = Path(sys.argv[1])
sys._MEIPASS = root / 'absent'
assert native_stream.extension() is None
native_stream.extension.cache_clear()
sys._MEIPASS = root
source = root / '片段.mp4'
selected = native_stream.source(source, source.stat(), 7, root)
assert Path(selected.module.__file__).parent == root / 'tools' / 'native'
reader = selected.open(None)
try:
    assert reader.seek(4) == 4
    assert reader.read(3) == b'456'
finally:
    reader.close()
"""
            subprocess.run([sys.executable, '-X', 'utf8', '-c', code, temp], cwd=root, check=True, timeout=45)


async def collect(response, requested=None, *, method='GET', if_range=None):
    """把请求发到 ASGI，保留错误体、重复头和最后一个分块。"""
    sent = []
    headers = []
    for name, value in ((b'range', requested), (b'if-range', if_range)):
        if value is not None:
            headers.append((name, value.encode('latin1')))

    async def receive():
        await asyncio.Event().wait()

    async def send(message):
        sent.append(message)

    with patch('starlette.responses.token_hex', return_value='00' * 13):
        await response({'type': 'http', 'method': method, 'path': '/stream', 'headers': headers,
                        'asgi': {'spec_version': '2.4'}}, receive, send)
    first, *chunks = sent
    if first['type'] != 'http.response.start' or chunks[-1].get('more_body'):
        raise AssertionError('响应没有结束')
    if any(msg['type'] != 'http.response.body' for msg in chunks):
        raise AssertionError('响应重复发送了头')
    return first['status'], sorted(first['headers']), b''.join(chunk['body'] for chunk in chunks)


class PlaybackRanges(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.raw = bytes(range(64))
        self.source = self._save('source.mp4', self.raw)
        self.header = RepairedHeader(b'newhead', 4, 57, b'end')

    def _save(self, name, payload):
        path = self.root / name
        path.write_bytes(payload)
        os.utime(path, ns=(1_700_000_000_000_000_000,) * 2)
        return path

    async def test_regular_and_repaired_players_have_distinct_range_contracts(self):
        cases = [
            (None, 200, 200), ('bytes=0-', 206, 206), ('bytes=-100', 206, 206),
            ('Bytes=1-3', 206, 200), ('bytes=-0', 416, 200), ('bytes=8-1', 400, 416),
            ('bytes=400-', 416, 416), ('bytes=0-4,3-8', 206, 200),
            ('bytes=bad', 400, 200), ('bytes=a-3,2-7', 206, 200),
            ('other=0-5', 400, 200), ('bytes=0-2,8-11', 206, 200),
            ('bytes=' + ','.join(['1-'] * 101), 200, 200),
        ]
        for value, regular, repaired in cases:
            with self.subTest(value=value):
                res = streaming.BufferedFileResponse(self.source)
                self.assertEqual((await collect(res, value))[0], regular)
                res = streaming.SplicedMp4Response(self.source, self.header)
                self.assertEqual((await collect(res, value))[0], repaired)

    async def test_if_range_sends_the_whole_current_file_when_the_validator_changed(self):
        def fresh():
            return streaming.BufferedFileResponse(self.source, stat_result=self.source.stat())

        for name in ('etag', 'last-modified'):
            value = fresh().headers[name]
            status, _, body = await collect(fresh(), 'bytes=5-10', if_range=value)
            self.assertEqual((status, body), (206, self.raw[5:11]))
            status, _, body = await collect(fresh(), 'bytes=5-10', if_range='W/' + value)
            self.assertEqual((status, body), (200, self.raw))
        empty = self._save('empty.mp4', b'')
        for value, expected in ((None, 200), ('bytes=0-', 416), ('bytes=-4', 416)):
            status, _, body = await collect(streaming.BufferedFileResponse(empty), value)
            self.assertEqual((status, body), (expected, b''))

    def native_source(self, path):
        with patch.object(native_stream, 'extension', return_value=native):
            selected = native_stream.source(path, path.stat(), 7, self.root)
        self.assertIsNotNone(selected)
        return selected

    async def test_responses_match_over_independent_files_including_multipart_head_and_if_range(self):
        copy = self._save('副本.mp4', self.raw)
        source = self.native_source(copy)
        etag = streaming.BufferedFileResponse(self.source, stat_result=self.source.stat()).headers['etag']
        cases = [None, 'bytes=0-', 'bytes=1-1', 'bytes=3-9', 'bytes=0-1,2-3', 'bytes=0-2,61-',
                 'bytes=-8', 'bytes=-0', 'bytes=99-', 'bytes=4-1', 'bytes=nonsense', 'Bytes=+3-3',
                 'units=1-2', 'bytes=2-5,7-9,51-', 'bytes=' + ','.join(['1-'] * 101)]
        for spliced in (False, True):
            for method in ('GET', 'HEAD'):
                for value, validator in [(v, None) for v in cases] + [('bytes=4-7', v) for v in (etag, 'stale')]:
                    with self.subTest(header=value, method=method, spliced=spliced, validator=validator):
                        if spliced:
                            prior = streaming.SplicedMp4Response(self.source, self.header)
                            actual = streaming.SplicedMp4Response(copy, self.header, native_source=source)
                        else:
                            prior = streaming.BufferedFileResponse(self.source, stat_result=self.source.stat())
                            actual = streaming.BufferedFileResponse(copy, stat_result=copy.stat(), native_source=source)
                        expected = await collect(prior, value, method=method, if_range=validator)
                        result = await collect(actual, value, method=method, if_range=validator)
                        self.assertEqual(result, expected)

    async def test_a_changed_file_is_rejected_before_any_headers_and_pathsend_cannot_reopen_it(self):
        from peach.media import MediaUnavailable
        source = self.native_source(self.source)
        known = self.source.stat()
        sent = []

        async def receive():
            await asyncio.Event().wait()

        async def send(message):
            sent.append(message)

        scope = {'type': 'http', 'method': 'GET', 'headers': [], 'extensions': {'http.response.pathsend': {}}}
        regular = streaming.BufferedFileResponse(self.source, stat_result=known, native_source=source)
        await regular(scope, receive, send)
        self.assertEqual([m['type'] for m in sent], ['http.response.start', 'http.response.body'])
        self.assertEqual(sent.pop()['body'], self.raw)
        sent.clear()
        os.replace(self._save('replaced.mp4', self.raw[::-1]), self.source)
        for response in (regular, streaming.SplicedMp4Response(self.source, self.header, native_source=source)):
            with self.assertRaises(MediaUnavailable):
                await response(scope, receive, send)
            self.assertEqual(sent, [])

    async def test_cancel_during_open_releases_exactly_once_and_a_cancelled_session_stays_closed(self):
        registry = streaming.StreamSessionRegistry()
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        handles = []

        def pending(*args):
            reader = native.Reader(*args)
            handles.append(reader)
            loop.call_soon_threadsafe(started.set)
            if not release.wait(10):
                raise AssertionError('打开文件阻塞了事件循环')
            return reader

        async def receive():
            await asyncio.Event().wait()

        sent = []

        async def send(message):
            sent.append(message)

        scope = {'type': 'http', 'method': 'GET', 'headers': []}
        module = SimpleNamespace(Reader=pending, ranges=native.ranges)
        with patch.object(native_stream, 'extension', return_value=module):
            source = native_stream.source(self.source, self.source.stat(), 7, self.root)
        for spliced in (False, True):
            name = str(spliced)
            release.clear()
            started.clear()
            sent.clear()
            opts = dict(session=name, registry=registry, native_source=source)
            response = (streaming.SplicedMp4Response(self.source, self.header, **opts) if spliced else
                        streaming.CancellableFileResponse(self.source, stat_result=self.source.stat(), **opts))
            task = asyncio.create_task(response(scope, receive, send))
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                self.assertEqual(registry.cancel(name), 1)
                self.assertEqual(registry.cancel(name), 0)
            finally:
                release.set()
            await asyncio.wait_for(task, timeout=5)
            self.assertEqual(registry.active_count(name), 0)
            self.assertEqual(sent[0]['status'], 204)
            with self.assertRaises(ValueError):
                handles[-1].read(1)
            self.assertEqual((await collect(response))[0], 410)
        self.assertEqual(len(handles), 2)

    async def test_cancelling_queued_requests_never_opens_their_files(self):
        registry = streaming.StreamSessionRegistry()
        width = streaming.STREAM_THREADS
        loop = asyncio.get_running_loop()
        occupied = asyncio.Event()
        release = threading.Event()
        watching = asyncio.Queue()
        readers = []

        def pending(*args):
            reader = native.Reader(*args)
            readers.append(reader)
            if len(readers) == width:
                loop.call_soon_threadsafe(occupied.set)
            if not release.wait(20):
                raise AssertionError('取消排队请求不应等待文件系统')
            return reader

        async def receive():
            watching.put_nowait(None)
            await asyncio.Event().wait()

        statuses = []

        async def send(message):
            if message['type'] == 'http.response.start':
                statuses.append(message['status'])

        def request(index):
            opts = dict(session=str(index), registry=registry, native_source=source)
            response = (streaming.SplicedMp4Response(self.source, self.header, **opts) if index % 2 else
                        streaming.CancellableFileResponse(self.source, stat_result=self.source.stat(), **opts))
            return asyncio.create_task(response({'type': 'http', 'method': 'GET', 'headers': []}, receive, send))

        module = SimpleNamespace(Reader=pending, ranges=native.ranges)
        with patch.object(native_stream, 'extension', return_value=module):
            source = native_stream.source(self.source, self.source.stat(), 7, self.root)
        active = [request(i) for i in range(width)]
        queued = []
        try:
            await asyncio.wait_for(occupied.wait(), timeout=5)
            queued = [request(i) for i in range(width, width * 2)]
            for _ in range(width * 2):
                await asyncio.wait_for(watching.get(), timeout=5)
            for i in range(width, width * 2):
                self.assertEqual(registry.cancel(str(i)), 1)
            _, waiting = await asyncio.wait(queued, timeout=5)
        finally:
            for i in range(width):
                registry.cancel(str(i))
            release.set()
            await asyncio.gather(*active, *queued)
        self.assertEqual(len(readers), width)
        self.assertFalse(waiting)
        self.assertEqual(statuses, [204] * (width * 2))
        for reader in readers:
            with self.assertRaises(ValueError):
                reader.read(1)
        await request(width * 2)
        self.assertEqual(statuses[-1], 200)
        self.assertEqual(len(readers), width + 1)
        self.assertTrue(all(registry.active_count(str(i)) == 0 for i in range(width * 2 + 1)))

    def test_only_resolved_regular_files_with_a_reliable_identity_are_selected(self):
        with patch.object(native_stream, 'extension', return_value=native):
            self.assertIsNone(native_stream.source(self.source, None, 7, self.root))
            no_precision = os.stat_result(tuple(self.source.stat()))
            self.assertIsNone(native_stream.source(self.source, no_precision, 7, self.root))
            self.assertIsNone(native_stream.source(Path('relative.mp4'), self.source.stat(), 7, self.root))
            self.assertIsNone(native_stream.source(self.root, self.root.stat(), 7, self.root))
            self.assertIsNone(native_stream.source(object(), self.source.stat(), 7, self.root))
            self.assertIsNone(native_stream.source(self.source, SimpleNamespace(st_ino=0), 7, self.root))
        with patch.object(native_stream, 'extension', return_value=None):
            self.assertIsNone(native_stream.source(self.source, self.source.stat(), 7, self.root))
