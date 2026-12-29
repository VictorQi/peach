"""在两个独立目录比较相册、封面和样张的派生图。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
from pathlib import Path
import random
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from peach import artifact_rules, native_stream, previews
from support.conditions import missing_prerequisite, windows_ledger_roots
from support.native_stream import build_release, media_server, playback_module


def setUpModule():
    global native
    native = playback_module()


def pattern(size, mode='RGB'):
    image = Image.new('RGBA', size, (210, 35, 40, 0))
    w, h = size
    image.paste((26, 192, 62, 50), (w // 2, 0, w, h // 2))
    image.paste((40, 36, 226, 100), (0, h // 2, w // 2, h))
    image.paste((240, 219, 37, 255), (w // 2, h // 2, w, h))
    return image.convert(mode)


def characteristics(path):
    with Image.open(path) as image:
        w, h = image.size
        rgb = image.convert('RGB')
        samples = [rgb.getpixel((w * x // 4, h * y // 4)) for y in (1, 3) for x in (1, 3)]
        colors = [max(range(3), key=lambda i: sample[i]) for sample in samples]
        return image.format, image.size, colors


class NativePictures(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()

    @windows_ledger_roots
    def test_the_catalog_card_and_photo_wall_open_their_own_originals(self):
        from peach import entities, jav_poster_crop, media_imports, settings_file
        from peach.ffmpeg import FFmpegResolver

        server = media_server(self, self.root)
        config = settings_file.PeachConfig(server.data, server.data / settings_file.SETTINGS_FILENAME,
            present=True, data_root_found=True, server=settings_file.ServerSettings(port=server.port))
        folder = self.root / 'Fourth'
        folder.mkdir()
        config, _ = media_imports.prepare(config, str(folder))
        settings_file.write(config)
        movie = folder / 'SYN-281.mp4'
        ffmpeg = FFmpegResolver(self.root).ffmpeg()
        if ffmpeg is None:
            missing_prerequisite('合成卡片需要 FFmpeg')
        subprocess.run([str(ffmpeg.path), '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                        'testsrc2=s=320x180:r=25:d=3', '-c:v', 'libx264', '-threads', '2', str(movie)],
                       cwd=self.root, timeout=30, check=True)
        generated = config.directory('generated')
        covers = generated / 'covers'
        covers.mkdir(parents=True, exist_ok=True)
        cover = covers / 'SYN-281.jpg'
        pattern((2200, 1485)).save(cover, quality=95)
        originals = []
        with closing(sqlite3.connect(server.db)) as conn:
            conn.execute("INSERT INTO asset(id,location,path,name,medium,size,code,duration,width,height) "
                         "VALUES(1,'local',?,?,'video',?,'SYN-281',3,320,180)",
                         (str(movie), movie.name, movie.stat().st_size))
            for key, size in [(9, (960, 1440)), (10, (1280, 720))]:
                original = folder / f'photo-{key:02}.png'
                pattern(size, 'RGBA').save(original)
                originals.append(original)
                conn.execute("INSERT INTO asset(id,location,path,name,medium,size,width,height) "
                             "VALUES(?,'local',?,?,'image',?,?,?)",
                             (key, str(original), original.name, original.stat().st_size, *size))
            for key in (1, 9, 10):
                self.assertIsNotNone(entities.upsert_asset_entity(
                    conn, kind='performer', name='Studio Sample', asset_id=key, role='performer',
                    source='legacy:asset'))
            conn.commit()
        contents = [file.read_bytes() for file in (cover, *originals)]
        server.visit('pictures', released=originals[0])
        self.assertEqual([file.read_bytes() for file in (cover, *originals)], contents)
        restored = jav_poster_crop.read_sidecar(cover)
        self.assertEqual(restored['px'], [2200, 1485])
        self.assertFalse(jav_poster_crop.is_manual(restored))
        for key, original in zip((9, 10), originals):
            self.assertTrue(artifact_rules.current(generated / 'photo-thumbs' / f'{key}.jpg', source=original))
        cards = list((generated / 'cover-thumbs').glob('SYN-281.*.webp'))
        self.assertTrue(cards)
        self.assertTrue(all(artifact_rules.current(card, source=cover) for card in cards))

    def preview_service(self, folder):
        from peach.ffmpeg import FFmpegResolver
        from peach.repository import MediaAsset

        sheets = folder / 'snapshots'
        sheets.mkdir(parents=True)
        resolver = FFmpegResolver(folder)
        if not resolver.ffmpeg():
            missing_prerequisite('九宫格裁切需要 FFmpeg')
        record = MediaAsset(id=7, path=None, snapshot_path=str(sheets / '图.jpg'))
        repository = SimpleNamespace(media_asset=lambda key: record if key == 7 else None)
        return previews.PreviewService(repository, resolver, sheets, folder / 'posters',
                                       folder / 'avatars', folder / 'logos')

    def test_posters_match_the_original_for_every_cell_and_reuse_the_verified_result(self):
        from peach import native_media

        sheet = Image.new('RGB', (1440, 810))
        for key in range(9):
            x, y = (key % 3) * 480, (key // 3) * 270
            sheet.paste((24 * key, 205 - 17 * key, 33 + 19 * key), (x, y, x + 480, y + 270))
        build_release()
        worker = native_media.executable()
        self.assertIsNotNone(worker)
        captures = []
        for mode, binary in [('legacy', None), ('worker', worker)]:
            service = self.preview_service(self.root / mode)
            source = service.snapshot_root / '图.jpg'
            sheet.save(source, quality=93)
            with patch.object(native_media, 'executable', return_value=binary), \
                    patch.object(native_media, '_invoke', wraps=native_media._invoke) as called:
                cells = [service.poster(7, i) for i in range(9)]
                self.assertEqual(service.poster(7, -2), cells[0])
                self.assertEqual(service.poster(7, 10), cells[8])
                self.assertEqual(called.call_count, 9 if binary else 0)
                self.assertTrue(all(artifact_rules.current(p, source=source) for p in cells))
                captures.append([p.read_bytes() for p in cells])
        self.assertEqual(len(set(captures[0])), 9)
        self.assertEqual(*captures)

    def test_a_snapshot_outside_the_approved_directory_is_rejected_before_any_decoder(self):
        from support.native_stream import link_directory
        from peach.repository import MediaAsset

        service = self.preview_service(self.root / 'linked')
        private = self.root / 'other'
        private.mkdir()
        pattern((480, 270)).save(private / 'source.jpg')
        alias = service.snapshot_root / 'alias'
        link_directory(alias, private)
        service.repository.media_asset = lambda key: MediaAsset(
            id=key, path=None, snapshot_path=str(alias / 'source.jpg'))
        with patch.object(service, '_ffmpeg', side_effect=AssertionError('越界快照不应选择解码器')):
            with self.assertRaises(previews.PreviewUnavailable):
                service.poster(7)
            with self.assertRaises(previews.PreviewUnavailable):
                service.avatar(7)
        self.assertFalse(service.avatar_root.exists())
        self.assertFalse(service.poster_root.exists())

    def test_the_thumbnail_of_a_cloud_asset_is_still_confined_to_the_local_snapshot_root(self):
        from peach.media import FilesystemBackend, MediaUnavailable
        from peach.repository import MediaAsset
        from support.native_stream import link_directory

        allowed = self.root / 'snapshots'
        other = self.root / 'private'
        allowed.mkdir()
        other.mkdir()
        (other / 'frame.jpg').write_bytes(b'private')
        alias = allowed / 'linked'
        link_directory(alias, other)
        backend = FilesystemBackend((), allowed)
        for location in ('local', 'pikpak', '115'):
            with self.subTest(location=location), self.assertRaises(MediaUnavailable):
                backend.file_for(MediaAsset(7, None, str(alias / 'frame.jpg'), location), thumbnail=True)
        frame = allowed / 'frame.jpg'
        frame.write_bytes(b'local')
        self.assertEqual(backend.file_for(MediaAsset(7, None, str(frame), '115'), thumbnail=True), frame)

    def test_the_native_box_keeps_source_pixels_and_original_rounding_including_half_ties(self):
        from peach import images
        seed = random.Random(20261230)
        module = Mock(wraps=native)
        for _ in range(2048):
            width, height = seed.randint(1, 4096), seed.randint(1, 4096)
            box = {key: seed.randint(-limit, 3 * limit) / 2
                   for key, limit in [('x0', width), ('y0', height), ('x1', width), ('y1', height)]}
            with patch.object(native_stream, 'extension', return_value=None):
                expected = images.clamp_box(box, width, height)
            with patch.object(native_stream, 'extension', return_value=module):
                self.assertEqual(images.clamp_box(box, width, height), expected, (box, width, height))
        self.assertEqual(module.clamp_box.call_count, 2048)
        for value in (float('inf'), float('nan'), float('-inf')):
            self.assertIsNone(native.clamp_box(800, 540, (0.0, 1.0, value, 540.0)))

    def test_measurement_and_crop_share_the_original_pixel_coordinate_system(self):
        from peach import images

        for format, mode in [('PNG', 'RGBA'), ('JPEG', 'RGB'), ('WEBP', 'RGBA'),
                             ('GIF', 'RGB'), ('BMP', 'RGB')]:
            with self.subTest(format=format):
                data = io.BytesIO()
                exif = Image.Exif()
                exif[274] = 6
                pattern((240, 180), mode).save(data, format, exif=exif)
                original = data.getvalue()
                box = (6, 12, 222, 165)
                with patch.object(native_stream, 'extension', return_value=None):
                    old = images.crop_to_box(original, box)
                module = Mock(wraps=native)
                with patch.object(native_stream, 'extension', return_value=module):
                    self.assertEqual(images.measure_image_size(original), (240, 180))
                    cropped = images.crop_to_box(original, box)
                module.dimensions.assert_called_once()
                module.crop.assert_called_once()
                with Image.open(io.BytesIO(old)) as expected, Image.open(io.BytesIO(cropped)) as actual:
                    self.assertEqual((actual.size, actual.format), ((216, 153), expected.format))
                    if format == 'PNG':
                        self.assertEqual(actual.convert('RGBA').tobytes(), expected.convert('RGBA').tobytes())
                    if format == 'WEBP':
                        self.assertEqual(actual.convert('RGB').getpixel((25, 25)), (255, 255, 255))
                    self.assertEqual(characteristics(io.BytesIO(old)), characteristics(io.BytesIO(cropped)))
                self.assertEqual(data.getvalue(), original)

    def test_an_invalid_cut_cannot_wrap_dimensions_or_read_outside_the_image(self):
        from peach import images

        data = io.BytesIO()
        pattern((160, 120), 'RGBA').save(data, 'PNG')
        with patch.object(native_stream, 'extension', return_value=native):
            for box in [(-1, 0, 120, 120), (0, 0, 161, 10), (0, 5, 36, 5), (9, 0, 1, 2),
                        (0, 0, 1 << 60, 10), (10, 5, 11), None]:
                self.assertIsNone(images.crop_to_box(data.getvalue(), box))
            self.assertIsNone(images.measure_image_size(b'bad bytes'))
            self.assertIsNone(images.crop_to_box(b'bad bytes', (0, 0, 1, 1)))
            with Image.open(io.BytesIO(images.crop_to_box(data.getvalue(), (159, 119, 160, 120)))) as result:
                self.assertEqual(result.size, (1, 1))
        tiff = io.BytesIO()
        pattern((160, 120)).save(tiff, 'TIFF')
        with patch.object(native_stream, 'extension', return_value=native):
            self.assertEqual(images.measure_image_size(tiff.getvalue()), (160, 120))
            self.assertIsNotNone(images.crop_to_box(tiff.getvalue(), (0, 0, 8, 9)))

    def test_a_cold_photo_and_cover_use_the_native_encoder_without_reopening_in_pillow(self):
        source = self.root / '图像.png'
        pattern((1001, 713), 'RGBA').save(source)
        photo = previews.PhotoThumbnailService(self.root / 'photos')
        cover = previews.DerivedImageService(self.root / 'covers', edge=800, quality=85)
        with patch.object(native_stream, 'extension', return_value=native), \
                patch.object(Image, 'open', side_effect=AssertionError('仍在使用旧的图片编码路径')):
            image = photo.thumbnail(8, source)
            card = cover.thumbnail('film', source)
        self.assertEqual(characteristics(image)[:2], ('JPEG', (640, 456)))
        self.assertEqual(characteristics(card)[:2], ('WEBP', (800, 570)))
        self.assertEqual(characteristics(image)[2], characteristics(card)[2])
        for item in (image, card):
            self.assertTrue(artifact_rules.current(item, source=source))

    def test_derived_images_match_original_rotation_color_channels_and_dimensions(self):
        for form, mode in [('JPEG', 'RGB'), ('PNG', 'RGBA'), ('WEBP', 'RGB'), ('BMP', 'RGB'), ('GIF', 'RGB')]:
            for orientation in (range(1, 9) if form == 'JPEG' else [1]):
                with self.subTest(form=form, mode=mode, orientation=orientation):
                    outputs = []
                    for branch, module in [('legacy', None), ('native', native)]:
                        folder = self.root / form / str(orientation) / branch
                        folder.mkdir(parents=True)
                        source = folder / 'input.bin'
                        exif = Image.Exif()
                        exif[274] = orientation
                        pattern((303, 175), mode).save(source, form, exif=exif)
                        photo = previews.PhotoThumbnailService(folder / 'photos', width=91)
                        cover = previews.DerivedImageService(folder / 'covers', edge=140, quality=80)
                        with patch.object(native_stream, 'extension', return_value=module):
                            outputs.append([characteristics(photo.thumbnail(9, source)),
                                            characteristics(cover.thumbnail('album', source))])
                    self.assertEqual(*outputs)

    def test_no_upscale_and_a_long_portrait_keep_the_existing_thumbnail_rounding(self):
        rng = random.Random(20261229)
        for width, height in [(1, 1), (3, 1111), (1431, 2), (16, 13), (88, 64)] + [
                (rng.randrange(1, 136), rng.randrange(1, 214)) for _ in range(48)]:
            original = Image.new('RGB', (width, height), 'red')
            buf = io.BytesIO()
            original.save(buf, 'PNG')
            for quality, size in ((None, (29, 232)), (80, (29, 29))):
                expected = original.copy()
                expected.thumbnail(size, Image.Resampling.LANCZOS)
                encoded = native.thumbnail(buf.getvalue(), 29, quality)
                with Image.open(io.BytesIO(encoded)) as actual:
                    self.assertEqual(actual.size, expected.size, (width, height, quality))

    def test_invalid_or_oversized_frames_cannot_publish_or_silently_change_decoder(self):
        source = self.root / 'bad.jpg'
        photo = previews.PhotoThumbnailService(self.root / 'photos')
        original = self.root / 'source.png'
        pattern((10, 10)).save(original)
        for data in (b'\xff\xd8\xff', original.read_bytes()[:32]):
            source.write_bytes(data)
            with patch.object(native_stream, 'extension', return_value=native), \
                    patch.object(Image, 'open', side_effect=AssertionError('损坏图片不能重复解码')):
                with self.assertRaises(previews.PreviewUnavailable):
                    photo.thumbnail(7, source)
            self.assertEqual(list(photo.root.iterdir()), [])
        for edge, quality in [(0, None), (1 << 22, None), (50, 101)]:
            with self.assertRaises(ValueError):
                native.thumbnail(original.read_bytes(), edge, quality)
        self.assertIsNone(native.thumbnail(b'<svg/>', 640, None))

    def test_concurrent_cold_reads_encode_once_and_a_changed_source_never_publishes(self):
        source = self.root / 'frame.png'
        pattern((360, 240)).save(source)
        service = previews.DerivedImageService(self.root / 'cover', edge=160)
        module = Mock(wraps=native)
        with patch.object(native_stream, 'extension', return_value=module), ThreadPoolExecutor(8) as pool:
            paths = list(pool.map(lambda _: service.thumbnail('a', source), range(16)))
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(module.thumbnail.call_count, 1)
        self.assertTrue(artifact_rules.current(paths[0], source=source))
        before = paths[0].read_bytes()

        def replace_source(*args):
            output = native.thumbnail(*args)
            Image.new('RGB', (425, 300), 'green').save(source)
            return output

        module.thumbnail.side_effect = replace_source
        Image.new('RGB', (420, 290), 'blue').save(source)
        with patch.object(native_stream, 'extension', return_value=module):
            self.assertIsNone(service.thumbnail('a', source))
        self.assertEqual(paths[0].read_bytes(), before)
        self.assertFalse(artifact_rules.current(paths[0], source=source))
        with patch.object(native_stream, 'extension', return_value=native):
            self.assertEqual(service.thumbnail('a', source), paths[0])
        self.assertNotEqual(paths[0].read_bytes(), before)
        self.assertTrue(artifact_rules.current(paths[0], source=source))

    def test_cold_samples_share_both_the_download_and_generation_across_viewers(self):
        from threading import Barrier
        from peach import sample_images

        payload = io.BytesIO()
        pattern((960, 540)).save(payload, 'JPEG')
        cache = sample_images.SampleCache(self.root)
        for n, data in [(1, payload.getvalue()), (2, b'invalid')]:
            start = Barrier(12, timeout=10)
            download = Mock(return_value=data)
            module = Mock(wraps=native)

            def view(index, start=start, n=n, download=download):
                start.wait()
                return cache.fetch('abc-123', n, 'fixture', download, thumb=index % 3 != 0)

            with self.subTest(n=n), patch.object(native_stream, 'extension', return_value=module), \
                    ThreadPoolExecutor(max_workers=12) as pool:
                results = list(pool.map(view, range(12)))
                download.assert_called_once_with('fixture')
                if n == 1:
                    self.assertEqual([result.name for result in results], ['1.jpg', '1.thumb.jpg', '1.thumb.jpg'] * 4)
                    module.thumbnail.assert_called_once()
                else:
                    self.assertEqual(results, [None] * 12)
                    self.assertTrue(cache.failed_recently('ABC-123', n))
                    module.thumbnail.assert_not_called()
        self.assertFalse(list(self.root.rglob('*.tmp*')))

    def test_a_sample_replaced_during_generation_keeps_the_previous_file_for_retry(self):
        from peach import sample_images

        cache = sample_images.SampleCache(self.root)
        source = io.BytesIO()
        pattern((720, 540)).save(source, 'JPEG')
        download = Mock(return_value=source.getvalue())
        previous = cache.fetch('abc-123', 1, 'fixture', download, thumb=True)
        old = previous.read_bytes()
        original = cache.cached('abc-123', 1, thumb=False)
        pattern((720, 800)).save(original, 'JPEG')

        def replace(*args):
            data = native.thumbnail(*args)
            pattern((800, 600)).save(original, 'JPEG')
            return data

        module = Mock(wraps=native)
        module.thumbnail.side_effect = replace
        with patch.object(native_stream, 'extension', return_value=module):
            self.assertIsNone(cache.fetch('abc-123', 1, 'fixture', download, thumb=True))
        self.assertEqual(previous.read_bytes(), old)
        self.assertEqual(cache.fetch('abc-123', 1, 'fixture', download, thumb=True), previous)
        self.assertEqual(characteristics(previous)[:2], ('JPEG', (640, 480)))
        download.assert_called_once()

    def test_a_sample_cache_link_cannot_redirect_downloads_or_thumbnail_writes(self):
        from peach import sample_images
        from support.native_stream import link_directory

        cache = sample_images.SampleCache(self.root / 'cache')
        outside = self.root / 'other'
        outside.mkdir()
        cache.root.mkdir()
        link_directory(cache.root / 'ABC-123', outside)
        pattern((820, 600)).save(outside / '1.jpg')
        download = Mock(return_value=b'invalid')
        self.assertIsNone(cache.cached('ABC-123', 1, thumb=False))
        self.assertIsNone(cache.fetch('ABC-123', 1, 'fixture', download, thumb=True))
        self.assertIsNone(cache.fetch('ABC-123', 2, 'fixture', download, thumb=True))
        download.assert_not_called()
        self.assertEqual(list(outside.iterdir()), [outside / '1.jpg'])
