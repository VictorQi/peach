"""同一组浏览器能力、轨道画像与真实关键帧在原播放器中得到同一份计划。"""
import asyncio
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from peach import mp4index, native_stream, segments, transcodes
from support.conditions import desktop_playback
from support.native_stream import playback_module, playback_sample


class PlaybackRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    def test_native_encoders_keep_device_order_codec_exclusions_and_portrait_scaling(self):
        from itertools import product
        from peach.hardware_transcode import HardwareEncoder

        encoders = (('qsv', '', True), ('qsv', '', False), ('amf', '2', False), ('amf', '', False),
                    ('nvenc', '', False), ('vaapi', '/dev/dri/renderD128', False),
                    ('d3d11va', '', False), ('videotoolbox', '', False))
        formats = ('h264', 'hevc', 'vp9', 'av1', 'prores', 'vc1', 'wmv3', '')
        with patch.object(native_stream, 'extension', return_value=None):
            for encoder, codec, height in product(encoders, formats, (0, 480, 720, 1080, 479)):
                original = HardwareEncoder(*encoder).attempts(codec, height)
                current = self.native.encoder_attempts(*encoder, codec, height)
                self.assertEqual([(a.name, a.before_input, a.output) for a in original],
                                 [(a.name, tuple(a.before_input), tuple(a.output)) for a in current],
                                 (encoder, codec, height))
        with self.assertRaises(ValueError):
            self.native.encoder_attempts('unknown', '', False, '', 0)

    def test_the_same_browser_and_tracks_choose_the_same_original_remux_and_fallback(self):
        resolver = SimpleNamespace(ffprobe=lambda: True)
        service = transcodes.TranscodeService(resolver, self.root)
        rng = random.Random(0xA26300)
        cases = []
        for _ in range(4096):
            video = rng.choice(('h264', 'h264', 'hevc', 'hevc', 'vp8', 'vp9', 'av1', 'theora', ''))
            pixel = rng.choice(('yuv420p', 'yuvj420p', 'yuv420p10le', 'yuv422p', ''))
            audio = rng.choice(('', 'aac', 'mp3', 'opus', 'flac', 'vorbis', 'ac3', 'dts', 'pcm'))
            container = rng.choice(('mp4', 'm4v', 'webm', 'ogv', 'ogg', 'mkv', 'mts', 'ts', 'avi', 'mov'))
            tag = rng.choice(('hvc1', 'hev1', 'dvh1', 'dvhe', 'avc1', ''))
            raw = rng.choice(('', 'hevc', 'hevc,hevc10', 'hevc,hevc10,hev1', 'other,hevc', 'HEVC', 'hev1'))
            profile = transcodes._MediaProfile(video, pixel, audio, 39.75, rng.randrange(4) == 0, tag)
            cases.append((self.root / f'movie.{container}', profile, raw))

        def choices(source, profile, raw):
            decode = transcodes.parse_decode(raw)
            service._profile_for = lambda *args, **kwargs: profile
            return (decode, transcodes.video_decodes(profile, decode),
                    service.requires_conversion(source, decode=decode), service.remuxes(source, decode=decode),
                    service.original_playable(source, decode=decode), service.hls_mode(source))

        with patch.object(native_stream, 'extension', return_value=None):
            reference = [choices(*case) for case in cases]
        module = Mock(wraps=self.native)
        with patch.object(native_stream, 'extension', return_value=module):
            self.assertEqual(choices(*cases[0]), reference[0])
        self.assertTrue(module.playback_profile.called)
        with patch.object(native_stream, 'extension', return_value=self.native):
            for case, expected in zip(cases, reference):
                self.assertEqual(choices(*case), expected, case)

    def test_keyframes_conversion_and_playlist_match_to_the_last_millisecond(self):
        rng = random.Random(0x15607)
        service = segments.HlsSegmentService(SimpleNamespace(), self.root)
        url = lambda i: f'/stream/hls/8/{i}.ts?session=unit%20a&transcode=1'

        def manifest(points, duration, target):
            service.segment_seconds = target
            plan = mp4index.segment_plan(points, duration, target)
            converted = service.conversion_plan(duration)
            body = segments.build_hls_playlist(plan or converted, url) if plan or converted else ''
            return plan, converted, body

        points = [0.0, 1.0, 8.333, 16.667]
        cases = [(points, 20.125, 6), ([], 6.5, 1), ([1, 2, 5], 7.00001, 4), ([0, 2], 6.5, 6),
                 ([-1, 0, 6, 12], 12.0, 6), ([], 0.0, 6)]
        for _ in range(768):
            duration = rng.randrange(1, 500_000) / 1_000
            points = sorted(rng.randrange(-50, 500_001) / 1_000 for _ in range(80))
            cases.append((points, duration, rng.randrange(3, 11)))
        module = Mock(wraps=self.native)
        with patch.object(native_stream, 'extension', return_value=module):
            manifest(*cases[0])
        self.assertTrue(module.hls_plan.called)
        self.assertTrue(module.hls_playlist.called)
        for case in cases:
            with patch.object(native_stream, 'extension', return_value=None):
                reference = manifest(*case)
            with patch.object(native_stream, 'extension', return_value=self.native):
                self.assertEqual(manifest(*case), reference, case)

    def test_untrusted_durations_and_playlist_lines_have_finite_bounds(self):
        service = segments.HlsSegmentService(SimpleNamespace(), self.root)
        for module in (None, self.native):
            with patch.object(native_stream, 'extension', return_value=module):
                for duration in [float('inf'), float('nan'), -1, 0]:
                    self.assertEqual(service.conversion_plan(duration), [])
                    self.assertEqual(mp4index.segment_plan([0, 4], duration, 6), [])
                with self.assertRaises(ValueError):
                    segments.build_hls_playlist([(0, 1)], lambda _: 'a.ts\r\n#EXT-X-ENDLIST')
                with self.assertRaises(ValueError):
                    segments.build_hls_playlist([(0, float('nan'))], lambda _: '/a.ts')
        self.assertEqual(self.native.hls_plan(None, 1e18, 6), [])


class PlanLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from peach.streaming import StreamSessionRegistry
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.media = self.root / 'clip.mp4'
        self.media.write_bytes(b'first')
        self.registry = StreamSessionRegistry()
        resolver = SimpleNamespace(ffmpeg=lambda: SimpleNamespace(path=Path('ffmpeg')))
        self.service = segments.HlsSegmentService(resolver, self.root / 'cache', max_concurrent=1)

    async def test_even_a_cache_hit_cannot_reopen_a_cancelled_session(self):
        target = self.service.cached_path(self.media, 1, 0)
        target.parent.mkdir(parents=True)
        target.write_bytes(b'previous')
        self.registry.cancel('cancelled')
        with self.assertRaises(segments.SegmentCancelled):
            await self.service.generate(self.media, 0, 6, asset_id=1, index=0,
                                        session='cancelled', registry=self.registry)
        self.assertEqual(target.read_bytes(), b'previous')
        self.assertEqual(self.service._generation_locks, {})

    async def test_a_linked_cache_cannot_publish_or_evict_another_librarys_segment(self):
        from support.native_stream import link_directory

        other = self.root / 'other'
        other.mkdir()
        cached = self.service.cached_path(self.media, 1, 0)
        cached.parent.parent.mkdir(parents=True)
        link_directory(cached.parent, other)
        protected = other / cached.name
        protected.write_bytes(b'owned by the other library')
        with self.assertRaises(segments.SegmentUnavailable):
            await self.service.generate(self.media, 0, 6, asset_id=1, index=0,
                                        session='open', registry=self.registry)
        self.service.cache_bytes = 1
        await asyncio.to_thread(self.service._evict)
        self.assertEqual(protected.read_bytes(), b'owned by the other library')
        self.assertEqual(list(other.iterdir()), [protected])
        self.assertEqual(self.registry.active_count('open'), 0)

    async def test_eviction_leaves_in_flight_and_unrelated_files_alone(self):
        target = self.service.cached_path(self.media, 1, 0)
        target.parent.mkdir(parents=True)
        target.write_bytes(b'completed')
        reserved = [target.with_name(name) for name in ('work.tmp.ts', 'work.tmp.split-1.ts', 'manual.ts')]
        for path in reserved:
            path.write_bytes(b'in progress')
        self.service.cache_bytes = 1
        await asyncio.to_thread(self.service._evict)
        self.assertFalse(target.exists())
        for path in reserved:
            self.assertEqual(path.read_bytes(), b'in progress')

    async def test_a_late_keyframe_plan_cannot_recreate_a_cancelled_playlist(self):
        from peach import routes_media
        state = SimpleNamespace(stream_sessions=self.registry, hls_session_plans=segments.SessionPlans())
        request = SimpleNamespace(app=SimpleNamespace(state=state), scope={})
        pending, resume = asyncio.Event(), asyncio.Event()
        loop = asyncio.get_running_loop()

        def delayed(*args, **kwargs):
            loop.call_soon_threadsafe(pending.set)
            asyncio.run_coroutine_threadsafe(resume.wait(), loop).result(5)
            return (SimpleNamespace(location='local'), self.media, [(0, 6)], 'copy')

        with patch.object(routes_media, '_hls_plan', side_effect=delayed):
            answer = asyncio.create_task(asyncio.to_thread(routes_media.hls_playlist, request, 1, 'late'))
            await asyncio.wait_for(pending.wait(), 5)
            self.registry.cancel('late')
            state.hls_session_plans.forget('late')
            resume.set()
            response = await asyncio.wait_for(answer, 5)
        self.assertEqual(response.status_code, 410)
        self.assertIsNone(state.hls_session_plans.get('late', 1))

    async def test_replacement_preserving_length_and_timestamps_never_reuses_another_file(self):
        import os

        first = self.media.stat()
        old = self.service.cached_path(self.media, 1, 0)
        old.parent.mkdir(parents=True)
        old.write_bytes(b'old segment')
        with patch.object(segments, 'keyframe_seconds', side_effect=[[0, 7], [0, 9]]) as index:
            self.assertEqual(self.service.plan(self.media, 10), [(0, 7), (7, 3)])
            new = self.media.with_suffix('.new')
            new.write_bytes(b'other')
            os.utime(new, ns=(first.st_atime_ns, first.st_mtime_ns))
            new.replace(self.media)
            self.assertEqual(first.st_size, self.media.stat().st_size)
            self.assertEqual(first.st_mtime_ns, self.media.stat().st_mtime_ns)
            self.assertNotEqual(self.service.cached_path(self.media, 1, 0), old)
            self.assertEqual(self.service.plan(self.media, 10), [(0, 9), (9, 1)])
            self.assertEqual(index.call_count, 2)

    async def test_replacing_the_input_while_encoding_discards_the_unfinished_segment(self):
        before = self.service.cached_path(self.media, 1, 0, transcode=True)

        async def delayed(command, session, registry):
            Path(command[-1]).write_bytes(b'old segment')
            new = self.media.with_suffix('.new')
            new.write_bytes(b'another version')
            new.replace(self.media)
            return 0, b''

        with patch.object(self.service, '_run', side_effect=delayed):
            with self.assertRaises(segments.SegmentUnavailable):
                await self.service.generate(self.media, 0, 6, asset_id=1, index=0, transcode=True,
                                            session='open', registry=self.registry)
        self.assertFalse(before.exists())
        self.assertEqual(list(self.service.work_root.rglob('*.ts')), [])
        self.assertEqual(self.service._generation_locks, {})
        self.assertEqual(self.service._gate()._value, 1)
        self.assertEqual(self.registry.active_count('open'), 0)

    async def test_concurrent_loads_share_work_but_cancelled_reuse_is_a_new_generation(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from peach.streaming import StreamSessionRegistry

        plans = segments.SessionPlans()
        started, release = Event(), Event()
        self.addCleanup(release.set)
        expected = (1, self.media, [(0, 8)], 'copy')
        replacement = (1, self.media, [(0, 6), (6, 2)], 'transcode')

        def slow():
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return expected

        with ThreadPoolExecutor(max_workers=5) as pool:
            try:
                first = pool.submit(plans.resolve, 'play', 1, '', self.registry, slow)
                self.assertTrue(await asyncio.to_thread(started.wait, 4))
                self.registry.cancel('play')
                plans.forget('play')
                fresh = StreamSessionRegistry()
                self.assertEqual(plans.resolve('play', 1, '', fresh, lambda: replacement), replacement)
                release.set()
                with self.assertRaises(segments.SegmentCancelled):
                    first.result(timeout=5)
                self.assertEqual(plans.get('play', 1), replacement)
                count = Mock(return_value=expected)
                futures = [pool.submit(plans.resolve, 'other', 1, '', fresh, count) for _ in range(12)]
                for future in futures:
                    self.assertEqual(future.result(timeout=4), expected)
                count.assert_called_once()
                self.assertIsNone(plans.get('other', 1, 'transcode'))
                self.assertEqual(plans.resolve('other', 1, 'transcode', fresh, lambda: replacement), replacement)
                self.assertEqual(plans.get('other', 1), expected)
                with self.assertRaises(OSError):
                    plans.resolve('retry', 1, '', fresh, Mock(side_effect=OSError('test error')))
                self.assertEqual(plans.resolve('retry', 1, '', fresh, lambda: replacement), replacement)
            finally:
                release.set()


class GeneratedSegments(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        import shutil
        import subprocess
        from peach.ffmpeg import FFmpegResolver
        from support.conditions import missing_prerequisite

        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            missing_prerequisite('ffmpeg/ffprobe')
        cls.native = playback_module()
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name).resolve()
        cls.movie = cls.root / '合成片源 & sample.mp4'
        cls.resolver = FFmpegResolver(cls.root / 'tools')
        # 逐字节对照使用带时间码的动态色条。testsrc2 在同一路径重复转码也会产生不同的视频字节。
        subprocess.run([str(cls.resolver.ffmpeg().path), '-v', 'error', '-nostdin',
                        '-f', 'lavfi', '-i', 'testsrc=size=960x540:rate=25,format=yuv420p',
                        '-f', 'lavfi', '-i', 'sine=frequency=700:sample_rate=48000', '-t', '14',
                        '-c:v', 'libx264', '-preset', 'ultrafast', '-threads:v', '1',
                        '-g', '50', '-bf', '2', '-sc_threshold', '0',
                        '-c:a', 'aac', str(cls.movie)], check=True, capture_output=True, timeout=45)

    def setUp(self):
        from peach.streaming import StreamSessionRegistry
        self.registry = StreamSessionRegistry()
        self.service = segments.HlsSegmentService(self.resolver, self.root / self._testMethodName[5:15], max_concurrent=1)

    async def generate(self, session, *, mode='libx264'):
        return await self.service.generate(self.movie, 6, 6, asset_id=42, index=1, session=session,
                                           registry=self.registry, transcode=mode == 'libx264',
                                           audio_transcode=mode == 'audio')

    def streams(self, path):
        import json
        import subprocess
        probe = subprocess.run([str(self.resolver.ffprobe().path), '-v', 'error', '-show_entries',
                                'stream=codec_name,width,height,start_time,duration', '-of', 'json', str(path)],
                               capture_output=True, check=True, timeout=10)
        return json.loads(probe.stdout)['streams']

    async def test_unsupported_hardware_is_reaped_before_software_fallback(self):
        from peach.hardware_transcode import HardwareEncoder

        attempts = []
        original = self.service._run

        async def run(command, *args):
            self.assertNotIsInstance(command, list)
            result = await original(command, *args)
            attempts.append(result[0])
            self.assertEqual(self.registry._processes, {})
            return result

        with patch.object(native_stream, 'extension', return_value=self.native), \
             patch.object(self.service.hardware, 'encoders', return_value=(
                 HardwareEncoder('vaapi', '/dev/dri/peach-inexistent-device'),)), \
             patch.object(self.service, '_run', side_effect=run), \
             patch.object(self.service, 'video_codec', return_value='h264'):
            result = await self.generate('fallback')
        self.assertEqual(len(attempts), 3)
        self.assertTrue(all(attempts[:2]))
        self.assertEqual(attempts[-1], 0)
        self.assertGreater(result.stat().st_size, 0)
        self.assertEqual(list(result.parent.iterdir()), [result])

    async def test_original_player_keeps_audio_video_and_absolute_time_for_each_mode(self):
        for mode, height in [('copy', 0), ('audio', 0), ('libx264', 0), ('libx264', 480)]:
            with self.subTest(mode=mode, height=height), patch.object(self.service.hardware, 'max_height',
                                                                    return_value=height):
                with patch.object(native_stream, 'extension', return_value=None):
                    target = await self.generate('original', mode=mode)
                    expected = await asyncio.to_thread(self.streams, target)
                    original = target.read_bytes()
                    target.unlink()
                with patch.object(native_stream, 'extension', return_value=self.native), \
                     patch('asyncio.create_subprocess_exec', side_effect=AssertionError('unexpected Python child')):
                    current = await self.generate('native', mode=mode)
                actual = await asyncio.to_thread(self.streams, current)
                self.assertEqual(actual, expected)
                self.assertEqual([s['codec_name'] for s in actual], ['h264', 'aac'])
                self.assertEqual(actual[0]['height'], height or 540)
                self.assertAlmostEqual(float(actual[0]['start_time']), 6, delta=0.06)
                self.assertEqual(current.read_bytes(), original)
                self.assertEqual(self.registry._processes, {})
                self.assertEqual(list(self.service.work_root.rglob('*.tmp.ts')), [])

    def make_movie(self, name, video, audio):
        import subprocess

        source = self.root / name
        subprocess.run([str(self.resolver.ffmpeg().path), '-v', 'error', '-nostdin', '-i', str(self.movie),
                        '-t', '3', '-c:v', video, '-c:a', audio, str(source)], check=True,
                       capture_output=True, timeout=20)
        return source

    def test_whole_file_and_remux_keep_probe_fields_codecs_and_fast_start(self):
        for name, video, audio in [('copy.mkv', 'copy', 'copy'), ('audio.mkv', 'copy', 'pcm_s16le'),
                                   ('encode.avi', 'mpeg4', 'pcm_s16le')]:
            with self.subTest(name=name):
                source = self.make_movie(name, video, audio)
                outputs = []
                for label, module in [('original', None), ('rust', self.native)]:
                    service = transcodes.TranscodeService(self.resolver, self.root / label / name,
                                                          prefer_hardware=False)
                    import subprocess
                    launch = subprocess.Popen if module is None else AssertionError(
                        'native playback launched a Python media subprocess')
                    with patch.object(native_stream, 'extension', return_value=module), \
                         patch.object(subprocess, 'Popen', side_effect=launch):
                        output, converted = service.browser_path(2, source, session='view', registry=self.registry)
                        self.assertTrue(converted)
                        self.assertEqual(output.name.endswith('-copy.mp4'), video == 'copy')
                        self.assertTrue(output.is_file())
                        self.assertEqual(self.registry._processes, {})
                        self.assertEqual(list(output.parent.iterdir()), [output])
                        self.assertEqual(service.browser_path(2, source, convert=False), (output, True))
                    content = output.read_bytes()
                    self.assertTrue(0 < content.index(b'moov') < content.index(b'mdat'))
                    streams = self.streams(output)
                    self.assertEqual([item['codec_name'] for item in streams], ['h264', 'aac'])
                    outputs.append((service.diagnostic_profile(source), streams, content))
                self.assertEqual(outputs[0][:2], outputs[1][:2])
                self.assertEqual(outputs[0][2], outputs[1][2])

    def test_whole_movie_replacement_and_cancel_do_not_serve_the_previous_cache(self):
        import os
        import shutil

        movie = self.make_movie('replace.mkv', 'copy', 'copy')
        first = movie.stat()
        service = transcodes.TranscodeService(self.resolver, self.root / 'full-cache', prefer_hardware=False)
        with patch.object(native_stream, 'extension', return_value=self.native):
            cached, _ = service.browser_path(3, movie, session='old', registry=self.registry)
            self.registry.cancel('old')
            with self.assertRaises(transcodes.TranscodeCancelled):
                service.browser_path(3, movie, session='old', registry=self.registry)
            new = movie.with_suffix('.new')
            shutil.copy2(movie, new)
            os.utime(new, ns=(first.st_atime_ns, first.st_mtime_ns))
            new.replace(movie)
            self.assertNotEqual(movie.stat().st_ino, first.st_ino)
            self.assertEqual(movie.stat().st_mtime_ns, first.st_mtime_ns)
            self.assertFalse(service.has_cached_remux(3, movie.stat()))
            with self.assertRaises(transcodes.TranscodeNeedsSession):
                service.browser_path(3, movie, convert=False)
            current, _ = service.browser_path(3, movie, session='new', registry=self.registry)
            self.assertNotEqual(cached, current)
            self.assertEqual(list(current.parent.iterdir()), [current])

    def test_full_cache_cannot_commit_after_cancel_or_replacement_during_encoding(self):
        for change in ('cancel', 'replace'):
            with self.subTest(change=change):
                movie = self.make_movie(change + '.avi', 'mpeg4', 'pcm_s16le')
                service = transcodes.TranscodeService(self.resolver, self.root / 'sessions' / change,
                                                      prefer_hardware=False)
                execute = service._execute

                def complete(command, *, execute=execute, change=change, movie=movie, **kwargs):
                    result = execute(command, **kwargs)
                    if kwargs.get('writes', True):
                        if change == 'replace':
                            movie.rename(movie.with_suffix('.old'))
                            movie.write_bytes(b'new')
                        else:
                            self.registry.cancel(change)
                    return result

                expected = transcodes.TranscodeCancelled if change == 'cancel' else transcodes.TranscodeUnavailable
                with patch.object(native_stream, 'extension', return_value=self.native), \
                     patch.object(service, '_execute', side_effect=complete):
                    with self.assertRaises(expected):
                        service.browser_path(4, movie, session=change, registry=self.registry)
                self.assertEqual(list(service.cache_root.glob('*.mp4')), [])
                self.assertEqual(service._locks, {})
                self.assertEqual(self.registry._processes, {})

    async def test_matroska_probe_remux_and_alignment_use_only_owned_local_tools(self):
        source = await asyncio.to_thread(self.make_movie, 'align.mkv', 'copy', 'copy')
        legacy = segments.HlsSegmentService(self.resolver, self.root / 'legacy-mkv')
        async def remux(service):
            return await service.generate(source, 0, 2, asset_id=42, index=0, session='preview',
                                          registry=self.registry)

        with patch.object(native_stream, 'extension', return_value=None):
            original = await remux(legacy)
        with patch.object(native_stream, 'extension', return_value=self.native), \
             patch('subprocess.Popen', side_effect=AssertionError('unowned probe')), \
             patch('asyncio.create_subprocess_exec', side_effect=AssertionError('unowned encoder')):
            self.assertEqual(await self.service.video_codec(source), 'h264')
            aligned = await remux(self.service)
        self.assertEqual(original.read_bytes(), aligned.read_bytes())
        self.assertEqual(self.streams(original), self.streams(aligned))
        self.assertEqual(list(aligned.parent.iterdir()), [aligned])
        self.assertEqual(self.registry._processes, {})

    async def test_two_cold_requests_validate_the_cache_in_the_same_section_that_publishes_it(self):
        from contextlib import contextmanager
        from threading import Barrier, local
        from support.native_stream import link_directory

        movie = await asyncio.to_thread(self.make_movie, 'cold.mkv', 'copy', 'copy')
        service = transcodes.TranscodeService(self.resolver, self.root / 'cold', prefer_hardware=False)
        original, target = service._lock_for, service._cache_target
        start, owner = Barrier(2), local()
        calls = []

        @contextmanager
        def locked(asset_id):
            with original(asset_id):
                owner.active = True
                try:
                    yield
                finally:
                    owner.active = False

        def inspect_cache(*args, **kwargs):
            self.assertTrue(getattr(owner, 'active', False))
            return target(*args, **kwargs)

        def read():
            start.wait(5)
            return service.browser_path(6, movie, session='concurrent', registry=self.registry)

        execute = service._execute
        def render(command, **kwargs):
            if kwargs.get('writes', True):
                calls.append(kwargs['label'])
            return execute(command, **kwargs)

        with patch.object(native_stream, 'extension', return_value=self.native), \
             patch.object(service, '_lock_for', side_effect=locked), \
             patch.object(service, '_cache_target', side_effect=inspect_cache), \
             patch.object(service, '_execute', side_effect=render):
            responses = await asyncio.gather(asyncio.to_thread(read), asyncio.to_thread(read))
        self.assertEqual(responses[0], responses[1])
        self.assertEqual(calls, ['video-copy'])
        self.assertEqual(service._locks, {})
        original_cache = self.root / 'original-cache'
        service.cache_root.rename(original_cache)
        link_directory(service.cache_root, original_cache)
        with self.assertRaises(transcodes.TranscodeUnavailable):
            await asyncio.to_thread(service.browser_path, 6, movie)
        self.assertEqual(len(list(original_cache.iterdir())), 1)

    def segment(self, output, *, start=6, length=6):
        stat = self.movie.stat()
        identity = stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino
        profile, = self.native.encoder_attempts('software', '', False, '', 0)
        return self.native.Segment(self.resolver.ffmpeg().path, self.movie, identity, output,
                                   (start, length), 'libx264', profile)

    async def test_cancelling_a_running_native_child_reaps_it_before_releasing_the_slot(self):
        import psutil

        caller = psutil.Process()
        before = {p.pid for p in caller.children()}
        with patch.object(native_stream, 'extension', return_value=self.native), \
             patch('asyncio.create_subprocess_exec', side_effect=AssertionError('unexpected Python child')):
            pending = asyncio.create_task(self.generate('closing'))
            try:
                async with asyncio.timeout(15):
                    while True:
                        children = await asyncio.to_thread(caller.children)
                        owned = [p for p in children if p.pid not in before and p.name().lower().startswith('ffmpeg')]
                        if owned:
                            break
                        if pending.done():
                            pending.result()
                            self.fail('did not observe the active child')
                        await asyncio.sleep(0)
                self.assertEqual(self.registry.cancel('closing'), 1)
                self.assertEqual(self.registry.cancel('closing'), 0)
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                self.assertFalse(any(child.is_running() for child in owned))
                self.assertEqual(self.registry._processes, {})
                self.assertEqual(self.service._generation_locks, {})
                self.assertEqual(list(self.service.work_root.rglob('*.ts')), [])
                self.assertEqual(self.service._gate()._value, 1)
                self.assertTrue((await self.generate('retry')).is_file())
            finally:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)

    async def test_before_start_and_invalid_windows_never_touch_any_existing_output(self):
        output = self.root / 'untouched.tmp.ts'
        work = self.segment(output)
        work.cancel()
        work.cancel()
        self.assertEqual(await asyncio.to_thread(work.run), (-1, b''))
        with self.assertRaises(RuntimeError):
            work.run()
        self.assertFalse(output.exists())
        for start, length in [(-1, 6), (0, 0), (float('nan'), 1), (0, float('inf'))]:
            with self.assertRaises(ValueError):
                self.segment(output, start=start, length=length)
        output.write_bytes(b'manual')
        with self.assertRaises(OSError):
            await asyncio.to_thread(self.segment(output).run)
        self.assertEqual(output.read_bytes(), b'manual')

    async def test_long_cache_directory_does_not_turn_success_into_a_missing_slice(self):
        from peach.storage_budget import capacity_path
        scratch = tempfile.TemporaryDirectory(dir=capacity_path(self.root))
        self.addCleanup(scratch.cleanup)
        self.service.work_root = self.root / Path(scratch.name).name / ('nested' * 22) / ('output' * 18)
        self.assertGreater(len(str(self.service.work_root)), 260)
        with patch.object(native_stream, 'extension', return_value=self.native):
            output = await self.generate('long')
            self.assertGreater(output.stat().st_size, 0)
            self.assertEqual(output, await self.generate('repeated'))
            self.service.cache_bytes = 1
            await asyncio.to_thread(self.service._evict)
            self.assertFalse(output.exists())
            self.assertEqual(list(output.parent.iterdir()), [])


class OriginalHlsPlayer(unittest.TestCase):
    @desktop_playback
    def test_original_player_closes_during_probe_and_plays_again_in_a_new_session(self):
        from support.native_release import catalog_server, install_held_probe
        from tests.test_web_e2e import offline_attempts

        server, movie = playback_sample(self)
        with catalog_server({}, installer=install_held_probe) as paths:
            server.visit('cancel-plan', released=movie)
        self.assertFalse(paths)
        self.assertEqual((server.root / 'probe-registered').read_text('utf-8'), '_NativeProcess')
        log = (server.root / 'serve.log').read_text('utf8')
        self.assertFalse(offline_attempts(log, server.proxy))
        self.assertNotIn('TranscodeCancelled', log)
        self.assertNotIn('500 Internal Server Error', log)

    @desktop_playback
    def test_incompatible_movie_transcodes_seeks_and_resumes_then_releases_the_session(self):
        server, movie = playback_sample(self, transcode=True)
        server.visit('hls', released=movie)
        self.assertFalse(list(server.data.rglob('*.tmp.ts')))

    @desktop_playback
    def test_fully_buffered_segments_end_at_twelve_seconds_with_whole_aac_frames(self):
        # 每段 6 秒。64 kHz 恰好是 375 个 AAC 帧，48 kHz 则有四分之一帧的尾数。
        server, movie = playback_sample(self, transcode=True, sample_rate=64000)
        server.visit('hls-buffered', released=movie)
        self.assertFalse(list(server.data.rglob('*.tmp.ts')))
