"""时间轴：两个实现独立读合成副本，原路由校验帧序、权限和逐帧取图。"""
from io import BytesIO
from pathlib import Path
import random
import struct
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from peach import bif, native_stream, timeline_sources as sources
from support.conditions import windows_ledger_roots
from support.native_stream import link_directory, playback_module, playback_sample


def jpeg(color):
    output = BytesIO()
    Image.new('RGB', (48, 32), color).save(output, 'JPEG')
    return output.getvalue()


def bif_bytes(times, pictures, scale, padding=b''):
    offset = 64 + (len(times) + 1) * 8 + len(padding)
    header = b'\x89BIF\r\n\x1a\n' + struct.pack('<III', 0, len(times), scale) + bytes(44)
    entries = bytearray()
    for timestamp, picture in zip(times, pictures, strict=True):
        entries.extend(struct.pack('<II', timestamp, offset))
        offset += len(picture)
    return header + entries + struct.pack('<II', 0xFFFFFFFF, offset) + padding + b''.join(pictures)


class NativeTimeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / 'movie'
        self.root.mkdir()
        self.movie = self.root / 'sample.mp4'

    def test_seeded_bif_indexes_compare_reserved_bytes_lengths_times_and_terminal(self):
        rng = random.Random(0xB1F)
        reference = self.base / 'reference.bif'
        candidate = self.root / 'sample.bif'
        for step in range(384):
            count = rng.randrange(16)
            times = sorted(rng.sample(range(0, 999_999), count))
            data = bytearray(bif_bytes(times, [rng.randbytes(rng.randrange(1, 32)) for _ in times],
                                       rng.choice([0, 1, 1000, 2500, 0xFFFFFFFF]), b'padding'))
            if step % 3 == 1:
                data[rng.randrange(len(data))] ^= 1 << rng.randrange(8)
            if step % 3 == 2:
                del data[rng.randrange(len(data)):]
            reference.write_bytes(data)
            candidate.write_bytes(data)
            index = bif.read_index(reference)
            expected = None if index is None else [(f.timestamp, f.offset, f.length) for f in index.frames]
            self.assertEqual(self.native.bif_index(self.root, Path(candidate.name)), expected, step)

    def test_bif_reads_a_single_verified_frame_and_rejects_replaced_or_bad_images(self):
        path = self.root / 'sample-hd.bif'
        images = [jpeg(color) for color in ['red', 'blue', 'pink']]
        path.write_bytes(bif_bytes([0, 5, 17], images, 500))
        with patch.object(native_stream, 'extension', return_value=self.native), \
                patch.object(bif, 'read_index', side_effect=AssertionError('legacy index')), \
                patch.object(bif, 'read_frame', side_effect=AssertionError('legacy frame')):
            movie = sources.discover(self.movie, 13)
            self.assertEqual(movie.metadata()['cues'], [[0, 2.5], [2.5, 8.5], [8.5, 13]])
            self.assertEqual(sources.frame_bytes(movie, 1), images[1])
            path.write_bytes(bif_bytes([0, 5, 17], images, 1000))
            self.assertIsNone(sources.frame_bytes(movie, 1))
            path.write_bytes(bif_bytes([0], [b'\xff\xd8invalid\xff\xd9'], 1000))
            self.assertIsNone(sources.frame_bytes(sources.discover(self.movie, 5), 0))
        path.unlink()

    def test_generated_tiles_preserve_clipped_last_intervals_and_reject_oversized_layouts(self):
        rng = random.Random(0x715E)
        for _ in range(512):
            start = rng.random() * 50
            columns, rows = rng.randrange(1, 11), rng.randrange(1, 11)
            duration = rng.random() * 9 + 1
            end = start + rng.random() * duration * columns * rows
            args = (start, end, duration, columns, rows, 160, 90)
            frames = []
            with patch.object(native_stream, 'extension', return_value=None):
                sources._grid(frames, self.movie, *args)
            self.assertEqual(self.native.preview_grid(*args), [(f.start, f.end, f.box) for f in frames])
        for args in [(1, 1, 1, 2, 2), (0, 1, 0, 2, 2), (0, 1, 1, 201, 100), (0, float('inf'), 1, 1, 1)]:
            with self.assertRaises(ValueError):
                self.native.preview_grid(*args, 320, 180)

    def test_webvtt_matches_original_cues_and_keeps_each_pixel_crop_inside_its_movie(self):
        index = self.root / 'sample.vtt'
        image = self.root / 'sample sheet.png'
        bitmap = Image.new('RGB', (640, 180), 'red')
        bitmap.paste('blue', (320, 0, 640, 180))
        bitmap.save(image)
        data = ('\ufeffWEBVTT sample\r\n\r\nNOTE ignore\r\n\r\n1\r\n00:00.000 --> 00:04.500 align:center\r\n'
                'sample%20sheet.png#xywh=0,0,320,180\r\n\r\n00:04.500 --> 00:12.000\r\n'
                'sample%20sheet.png#xywh=pixel:320,0,320,180\r\n')
        index.write_bytes(data.encode())
        with patch.object(native_stream, 'extension', return_value=None):
            reference = sources.discover(self.movie, 12)
            old = sources.frame_bytes(reference, 1)
        with patch.object(native_stream, 'extension', return_value=self.native), \
                patch.object(sources, '_seconds', side_effect=AssertionError('legacy timestamp')), \
                patch.object(sources.Image, 'open', side_effect=AssertionError('legacy image')):
            timeline = sources.discover(self.movie, 12)
            self.assertEqual(timeline, reference)
            second = sources.frame_bytes(timeline, 1)
            self.assertIsNone(sources.frame_bytes(timeline, 2))
        with Image.open(BytesIO(old)) as prior, Image.open(BytesIO(second)) as new:
            self.assertEqual(new.size, prior.size)
            self.assertEqual(new.getpixel((160, 90)), prior.getpixel((160, 90)))
        image.unlink()
        self.assertIsNone(sources.frame_bytes(timeline, 1))

    def test_an_index_cannot_follow_a_local_directory_link_into_a_different_library(self):
        elsewhere = self.base / 'private'
        elsewhere.mkdir()
        (elsewhere / 'frame.jpg').write_bytes(jpeg('red'))
        link_directory(self.root / 'other', elsewhere)
        index = self.root / 'sample.vtt'
        for module in (None, self.native):
            with patch.object(native_stream, 'extension', return_value=module):
                index.write_text('WEBVTT\n\n00:00.000 --> 00:03.000\nother/frame.jpg\n', encoding='utf-8')
                self.assertIsNone(sources.discover(self.movie, 3))

    def test_reconfigured_media_root_and_linked_movie_directory_cannot_reuse_cached_preview(self):
        from contextlib import closing
        import sqlite3
        from types import SimpleNamespace
        from peach import web_timeline_thumbnails as web

        other = self.base / 'private'
        other.mkdir()
        (other / 'sample.vtt').write_text('WEBVTT\n\n00:00.000 --> 00:03.000\nimage.jpg\n', encoding='utf-8')
        (other / 'image.jpg').write_bytes(jpeg('red'))
        link_directory(self.root / 'alias', other)
        database = self.base / 'ledger.db'
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE asset(id INTEGER PRIMARY KEY,path TEXT,duration REAL,medium TEXT,disposal TEXT)')
            for index, folder in enumerate((other, self.root / 'alias'), 1):
                db.execute("INSERT INTO asset VALUES(?,?,10,'video',NULL)", (index, str(folder / 'sample.mp4')))
        filesystem = SimpleNamespace(allowed_roots=(other,))
        contract = SimpleNamespace(read_connection=lambda: closing(sqlite3.connect(database)), timeline_filesystem=filesystem,
                                   timeline_root=self.base / 'generated')
        with patch.object(native_stream, 'extension', return_value=self.native):
            self.assertEqual(web.q_timeline(contract, {'id': '1'})['source'], 'webvtt')
            filesystem.allowed_roots = (self.root,)
            self.assertEqual(web.q_timeline(contract, {'id': '1'}), {})
            self.assertEqual(web.q_timeline(contract, {'id': '2'}), {})

    def test_linked_cache_bucket_cannot_export_metadata_or_endcard_pictures(self):
        import json
        from types import SimpleNamespace
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from peach import routes_media, timeline_sheets

        other = self.base / 'private'
        other.mkdir()
        (other / 'meta.json').write_text(json.dumps({'frames': 10, 'sheets': 1}), encoding='utf-8')
        (other / '000.jpg').write_bytes(jpeg('red'))
        Image.new('RGB', (8, 8), 'blue').save(other / 'evidence.png')
        root = self.base / 'timeline'
        bucket = timeline_sheets.sheet_dir(root, 1)
        bucket.parent.mkdir(parents=True)
        link_directory(bucket, other)
        endcard = self.base / 'endcard-evidence'
        endcard.mkdir()
        link_directory(endcard / '1', other)
        app = FastAPI()
        app.state.settings = SimpleNamespace(candidate_root=self.base)
        app.state.web_contract = SimpleNamespace(timeline_root=root)
        app.include_router(routes_media.router)
        app.dependency_overrides[routes_media.require_auth] = lambda: {}
        with TestClient(app) as client:
            for method in (client.get, client.head):
                for url in ('/timeline?id=1&s=0&source=peach', '/endcard-frame?id=1&name=evidence.png'):
                    self.assertEqual(method(url).status_code, 404)
        self.assertIsNone(timeline_sheets.read_meta(root, 1))
        self.assertTrue((other / '000.jpg').is_file())

class GeneratedSheets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import shutil
        import subprocess
        from peach.ffmpeg import FFmpegResolver
        from support.conditions import missing_prerequisite
        from support.native_stream import build_release

        if not shutil.which('cargo') or not shutil.which('ffmpeg'):
            missing_prerequisite('Rust and FFmpeg')
        build_release()
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        folder = Path(scratch.name).resolve()
        cls.ffmpeg = str(FFmpegResolver(folder).ffmpeg().path)
        cls.sample = folder / 'sample.mp4'
        subprocess.run([cls.ffmpeg, '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                        'testsrc2=s=480x320:r=25:d=12', '-vf', 'setsar=16/15', '-c:v', 'libx264',
                        '-threads', '2', '-preset', 'ultrafast', str(cls.sample)], timeout=30, check=True)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.movie = self.root / 'movie.mp4'
        self.movie.write_bytes(self.sample.read_bytes())

    def test_native_pages_equal_the_original_software_sheet_and_leave_no_capture_files(self):
        from peach import native_media, timeline_sheets as sheets

        with patch.object(native_media, 'executable', return_value=None), \
                patch('peach.hardware_transcode.frame_decode_options', return_value=()):
            before = sheets.build(self.ffmpeg, str(self.movie), 12., self.root, 1, 3)
        with patch.object(sheets, 'capture_with_retry', side_effect=AssertionError('legacy extraction')), \
                patch.object(sheets, 'tile_frames', side_effect=AssertionError('legacy page')), \
                patch('peach.hardware_transcode.frame_decode_options', return_value=()):
            after = sheets.build(self.ffmpeg, str(self.movie), 12., self.root, 2, 3)
        self.assertEqual(before['frames'], 4)
        for key in ('interval', 'frames', 'sheets', 'columns', 'rows', 'frame_width'):
            self.assertEqual(after[key], before[key])
        self.assertEqual(sheets.sheet_path(self.root, 2, 0).read_bytes(),
                         sheets.sheet_path(self.root, 1, 0).read_bytes())
        self.assertEqual(sorted(f.name for f in sheets.sheet_dir(self.root, 2).iterdir()), ['000.jpg', 'meta.json'])

    def test_stopping_a_rebuild_keeps_the_previously_published_index_and_releases_the_source(self):
        from peach import timeline_sheets as sheets
        folder = sheets.sheet_dir(self.root, 1)
        folder.mkdir(parents=True)
        meta = sheets.meta_path(self.root, 1)
        meta.write_bytes(b'{"frames":2,"interval":6,"sheets":1}')
        image = sheets.sheet_path(self.root, 1, 0)
        image.write_bytes(jpeg('green'))
        before = {p.name: p.read_bytes() for p in folder.iterdir()}
        calls = 0

        def active():
            nonlocal calls
            calls += 1
            return calls < 4

        self.assertEqual(sheets.build(self.ffmpeg, str(self.movie), 12., self.root, 1, 2, active=active), {})
        self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
        self.assertEqual(list(folder.parent.iterdir()), [folder])
        self.assertTrue(sheets.is_current(self.root, 1, 6))
        self.assertTrue(sheets.build(self.ffmpeg, str(self.movie), 12., self.root, 1, 2))
        self.assertTrue(sheets.is_current(self.root, 1, 2))
        self.movie.rename(self.movie.with_name('after.mp4'))


class OriginalTimelinePlayer(unittest.TestCase):
    @windows_ledger_roots
    def test_hover_then_move_off_before_the_frame_arrives_and_scrub_in_both_directions(self):
        server, movie = playback_sample(self)
        image = movie.with_name('preview.png')
        sprite = Image.new('RGB', (640, 180), 'red')
        sprite.paste('blue', (320, 0, 640, 180))
        sprite.save(image)
        movie.with_suffix('.thumbnails.vtt').write_text(
            'WEBVTT\n\n00:00.000 --> 00:05.500\npreview.png#xywh=0,0,320,180\n\n'
            '00:05.500 --> 00:12.000\npreview.png#xywh=320,0,320,180\n', encoding='utf-8')
        server.visit('timeline', released=movie)
        image.unlink()

class TimelineBoundaries(unittest.TestCase):
    def test_cold_requests_share_one_frame_and_a_clear_invalidates_late_publication(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from peach.web_timeline_thumbnails import _TimedCache

        clock = _TimedCache(maxsize=8, ttl=60)
        ready, release = Event(), Event()
        calls = []

        def read():
            calls.append('read')
            ready.set()
            self.assertTrue(release.wait(10))
            return b'old'

        with ThreadPoolExecutor(max_workers=4) as queue:
            pending = queue.submit(clock.get, ('movie', 1), read)
            self.assertTrue(ready.wait(5))
            try:
                # 缓存被清空后，同一键的新请求仍能独立执行，旧完成信号不能改写它。
                clock.clear()
                self.assertEqual(clock.get(('movie', 1), lambda: b'new'), b'new')
            finally:
                release.set()
            self.assertEqual(pending.result(10), b'old')
            self.assertEqual(clock.get(('movie', 1), read), b'new')
            self.assertEqual(calls, ['read'])

    def test_concurrent_viewers_do_not_restart_identical_frame_reads(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event, get_ident
        from peach.web_timeline_thumbnails import _TimedCache

        clock = _TimedCache(maxsize=8, ttl=60)
        release, all_readers = Event(), Event()
        entered = set()
        calls = []

        class Key:
            def __hash__(self):
                entered.add(get_ident())
                if len(entered) == 8:
                    all_readers.set()
                return 2
        key = Key()

        def read():
            calls.append(1)
            self.assertTrue(release.wait(10))
            return b'shared'

        with ThreadPoolExecutor(max_workers=8) as queue:
            futures = [queue.submit(clock.get, key, read) for _ in range(8)]
            try:
                self.assertTrue(all_readers.wait(5))
            finally:
                release.set()
            self.assertEqual([f.result(10) for f in futures], [b'shared'] * 8)
            self.assertEqual(calls, [1])

    def test_a_failed_worker_does_not_abort_later_movies_or_commit_the_failed_one(self):
        from peach import timeline_sheets as sheets, native_media
        from types import SimpleNamespace

        tasks = [(n, f'{n}.mp4', 120) for n in (1, 2)]
        saved = []
        with tempfile.TemporaryDirectory() as root, \
                patch.object(sheets, 'pending', return_value=tasks), \
                patch.object(sheets, 'resolve_case_insensitive', side_effect=lambda path: path), \
                patch.object(sheets, 'file_stat', return_value=SimpleNamespace(st_mode=0o100600)), \
                patch.object(sources, 'discover', return_value=None), \
                patch.object(sheets, 'build', side_effect=[native_media.WorkerError('failed'), {'frames': 12}]):
            result = sheets.generate_library('db', Path(root), 10, ffmpeg='ffmpeg',
                                             checkpoint=lambda **data: saved.append(data['completed_assets']))
        self.assertEqual((result['done'], result['made'], result['failed']), (2, 1, 1))
        self.assertEqual(saved, [[2]])
