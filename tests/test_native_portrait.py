"""实体资料图与九宫格代表头像在临时媒体根内的契约。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from peach import artifact_rules, native_media, previews
from peach.ffmpeg import FFmpegResolver
from peach.repository import MediaAsset
from support.conditions import missing_prerequisite, windows_ledger_roots
from support.native_stream import build_release


class RepresentativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_release()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.resolver = FFmpegResolver(self.root)
        if not self.resolver.ffmpeg():
            missing_prerequisite("合成九宫格需 FFmpeg")
        self.worker = native_media.executable()
        self.assertIsNotNone(self.worker)

    def preview(self, root, levels):
        folder = self.root / root
        sheets = folder / 'sheets'
        sheets.mkdir(parents=True)
        sheet = Image.new('RGB', (960, 540))
        for cell, level in zip((4, 0, 7, 2, 6, 8), levels):
            x, y = (cell % 3) * 320, (cell // 3) * 180
            sheet.paste((level, level, level), (x, y, x + 320, y + 180))
        source = sheets / '图.jpg'
        sheet.save(source, quality=96)
        asset = MediaAsset(id=17, path=None, snapshot_path=str(source))
        service = previews.PreviewService(SimpleNamespace(media_asset=lambda _: asset), self.resolver,
                                          sheets, folder / 'posters', folder / 'avatars', folder / 'logos')
        return service, source

    def test_first_clear_cell_or_brightest_dim_cell_matches_the_existing_avatar(self):
        for index, (values, choice) in enumerate([
                ([170, 220, 0, 0, 0, 0], 170),
                ([4, 20, 83, 233, 110, 0], 83),
                ([2, 23, 13, 36, 44, 17], 44),
                ([0, 1, 3, 2, 0, 4], None)]):
            results = []
            for mode, worker in [('old', None), ('new', self.worker)]:
                service, source = self.preview(f'{mode}-{index}', values)
                original = source.read_bytes()
                with self.subTest(index=index, mode=mode), \
                        patch.object(native_media, 'executable', return_value=worker), \
                        patch.object(native_media, '_invoke', wraps=native_media._invoke) as calls:
                    if choice is None:
                        with self.assertRaises(previews.PreviewUnavailable) as error:
                            service.avatar(17)
                        self.assertEqual(error.exception.code, 'errors.previews.snapshotTooDark')
                        self.assertFalse((service.avatar_root / '17.jpg').exists())
                    else:
                        avatar = service.avatar(17)
                        with Image.open(avatar) as image:
                            self.assertEqual((image.format, image.size), ('JPEG', (160, 160)))
                            self.assertAlmostEqual(image.getpixel((80, 80))[0], choice, delta=3)
                        results.append(avatar.read_bytes())
                        self.assertEqual(service.avatar(17), avatar)
                        self.assertTrue(artifact_rules.current(avatar, source=source))
                    self.assertEqual(source.read_bytes(), original)
                    self.assertFalse(list(service.avatar_root.glob('*.tmp*')))
                    self.assertEqual(calls.call_count, int(worker is not None))
            if choice is not None:
                self.assertEqual(results[0], results[1])

    def test_concurrent_requests_use_one_worker_and_discard_a_stale_result(self):
        service, source = self.preview('many', [180])
        with patch.object(native_media, '_invoke', wraps=native_media._invoke) as calls, \
                ThreadPoolExecutor(max_workers=12) as pool:
            files = list(pool.map(service.avatar, [17] * 12))
        self.assertEqual(len(set(files)), 1)
        calls.assert_called_once()
        old = files[0].read_bytes()
        run = native_media._invoke

        def change(*args, **kwargs):
            result = run(*args, **kwargs)
            Image.new('RGB', (1200, 810), 'green').save(source)
            return result

        Image.new('RGB', (1020, 660), 'white').save(source)
        with patch.object(native_media, '_invoke', side_effect=change):
            with self.assertRaises(previews.PreviewUnavailable) as error:
                service.avatar(17)
        self.assertEqual(error.exception.code, 'errors.previews.avatarSnapshotChanged')
        self.assertEqual(files[0].read_bytes(), old)
        self.assertFalse(list(service.avatar_root.glob('*.tmp*')))
        self.assertEqual(service.avatar(17), files[0])
        self.assertNotEqual(files[0].read_bytes(), old)


class EntityArtworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from support.native_stream import playback_module
        cls.native = playback_module()

    def setUp(self):
        from peach.web_state import WebContract
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        self.root = root
        self.avatars, self.logos, self.marks = [root / name for name in ('avatars', 'logos', 'marks')]
        for folder in (self.avatars, self.logos, self.marks):
            folder.mkdir()
        self.service = previews.PreviewService(SimpleNamespace(), SimpleNamespace(),
            root / 'sheets', root / 'posters', self.avatars, self.logos, self.marks)
        self.contract = WebContract(root / 'ledger.db', avatar_root=self.avatars,
                                    logo_root=self.logos, marks_root=self.marks)

    @staticmethod
    def png(path, edge):
        Image.new('RGB', (edge, edge), 'navy').save(path, 'PNG')
        if path.suffix == '.img':
            Path(str(path) + '.ct').write_text('image/png; source=local', encoding='utf-8')
        return path

    def test_originals_and_version_indexes_share_scope_and_file_names(self):
        from peach import native_stream

        for number, kind in enumerate(previews.ENTITY_IMAGE_KINDS, 1):
            self.png(self.avatars / f'{kind}-{number}.img', 50 + number)
        for name in ['4.jpg', '07.jpg', '7.tmp.jpg', 'performer-9.img.ct', 'bad.jpg', '1.jpg.rule']:
            (self.avatars / name).write_bytes(b'test')
        self.png(self.logos / '作品_B.icon.img', 140)
        self.png(self.logos / '作品_B.img', 350)
        self.png(self.marks / 'Bundled.png', 220)
        (self.avatars / 'creator-99.img').mkdir()
        (self.logos / 'Other.img').mkdir()

        def collect():
            return (self.contract._scan_avatar_root(), self.contract._scan_logo_root(),
                    [self.service.entity_image(kind, n) for n, kind in enumerate(previews.ENTITY_IMAGE_KINDS, 1)])

        with patch.object(native_stream, 'extension', return_value=None):
            reference = collect()
        self.assertEqual(reference[0].generated, frozenset({4, 7}))
        with patch.object(native_stream, 'extension', return_value=self.native), \
                patch('peach.web_state.os.scandir', side_effect=AssertionError('仍在旧目录扫描器')):
            actual = collect()
        self.assertEqual(reference, actual)
        for number, kind in enumerate(previews.ENTITY_IMAGE_KINDS, 1):
            self.assertEqual(actual[2][number - 1], (self.avatars / f'{kind}-{number}.img', 'image/png'))
        with self.assertRaises(previews.PreviewUnavailable):
            self.service.entity_image('other', 1)

    def test_requested_logo_size_uses_approved_files_before_bundled_and_refreshes_on_replace(self):
        from peach import native_stream

        base = self.png(self.logos / '作品_B.img', 450)
        word = self.png(self.logos / '作品_B.logo.img', 450)
        icon = self.png(self.logos / '作品_B.icon.img', 127)
        self.png(self.marks / '作品_B.icon.png', 1024)
        backup = self.png(self.marks / 'Bundled.png', 340)
        with patch.object(native_stream, 'extension', return_value=self.native), \
                patch.object(self.service, '_logo_file', side_effect=AssertionError('仍在逐项查找标识')):
            for variant, path in [('', base), ('large', word), ('ring', word), ('icon', icon),
                                  ('logo', word), ('anything', base)]:
                self.assertEqual(self.service.logo('作品 b', variant), (path, 'image/png'))
            self.assertEqual(self.service.logo('bundled', 'large'), (backup, 'image/png'))
            self.png(icon, 128)
            self.assertEqual(self.service.logo('作品 b', 'ring')[0], icon)
            self.png(icon, 850)
            self.assertEqual(self.service.logo('作品 b', 'large')[0], icon)
            word.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
            Path(str(word) + '.ct').write_text('image/svg+xml', encoding='utf-8')
            self.assertEqual(self.service.logo('作品 b', 'large'), (word, 'image/svg+xml'))
            with self.assertRaises(previews.PreviewUnavailable):
                self.service.logo('unknown', 'large')

    def test_bad_sidecars_do_not_set_a_non_image_response_type_or_override_valid_bytes(self):
        from peach import native_stream

        source = self.png(self.avatars / 'performer-7.img', 75)
        logo = self.png(self.logos / 'Studio.img', 220)
        for module in [None, self.native]:
            for payload in [b'text/html', b'image/png\r\nother: x', b'\xff', b'x' * 65537]:
                with self.subTest(built=module is not None, size=len(payload)), \
                        patch.object(native_stream, 'extension', return_value=module):
                    for path in [source, logo]:
                        Path(str(path) + '.ct').write_bytes(payload)
                    self.assertEqual(self.service.entity_image('performer', 7), (source, 'image/png'))
                    self.assertEqual(self.service.logo('Studio'), (logo, 'image/png'))


    def test_candidate_inspection_decodes_the_body_without_changing_the_content_identity(self):
        import io
        from unittest.mock import Mock
        from peach import avatar_provider, native_stream

        for kind in ('JPEG', 'PNG', 'WEBP', 'GIF', 'BMP'):
            stream = io.BytesIO()
            Image.new('RGB', (167, 199), 'navy').save(stream, kind)
            data = stream.getvalue()
            for contents in [data, data[:len(data)//2], data[:9]]:
                with self.subTest(kind=kind, length=len(contents)):
                    with patch.object(native_stream, 'extension', return_value=None):
                        expected = avatar_provider.inspect_avatar(contents)
                    module = Mock(wraps=self.native)
                    with patch.object(native_stream, 'extension', return_value=module):
                        actual = avatar_provider.inspect_avatar(contents)
                    self.assertEqual(actual, expected)
                    module.inspect_avatar.assert_called_once()
        for data in [b'', b'R', b'GIF', b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n']:
            self.assertIsNone(self.native.inspect_avatar(data))


class OriginalPortraitPages(unittest.TestCase):
    @windows_ledger_roots
    def test_the_original_index_and_five_profiles_resolve_their_own_artwork(self):
        from contextlib import closing
        import sqlite3
        import subprocess
        from peach import entities, media_imports, settings_file
        from scripts.install_agencies import apply_rows, collect
        from support.native_stream import media_server

        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        server = media_server(self, root)
        config = settings_file.PeachConfig(server.data, server.data / settings_file.SETTINGS_FILENAME,
            present=True, data_root_found=True, server=settings_file.ServerSettings(port=server.port))
        folder = root / 'Fourth'
        folder.mkdir()
        config, _ = media_imports.prepare(config, str(folder))
        settings_file.write(config)
        movie = folder / 'SYN-740.mp4'
        ffmpeg = FFmpegResolver(root).ffmpeg()
        if not ffmpeg:
            missing_prerequisite("资料页的合成媒体需要 FFmpeg")
        subprocess.run([str(ffmpeg.path), '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                        'testsrc2=s=320x180:r=25:d=3', '-c:v', 'libx264', '-threads', '2', str(movie)],
                       cwd=root, timeout=30, check=True)
        generated = config.directory('generated')
        avatars, logos, sheets = [generated / name for name in ('avatars', 'logos', 'snapshots')]
        for path in (avatars, logos, sheets):
            path.mkdir(parents=True, exist_ok=True)
        snapshot = sheets / '1.jpg'
        Image.new('RGB', (960, 540), 'lightblue').save(snapshot)
        images = {}
        with closing(sqlite3.connect(server.db)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("INSERT INTO asset(id,location,path,name,medium,size,code,duration,width,height,snapshot_path) "
                         "VALUES(1,'local',?,?,'video',?,'SYN-740',3,320,180,?)",
                         (str(movie), movie.name, movie.stat().st_size, str(snapshot)))
            for kind, name in [('performer', 'Mira Demo'), ('creator', 'Sample Author'),
                               ('studio', 'North Sample'), ('series', 'Sample Edition')]:
                key = entities.upsert_asset_entity(conn, kind=kind, name=name, asset_id=1, role=kind,
                    source='user:test', metadata={'agency': {'name': 'Demo Office'}} if kind == 'performer' else {})
                self.assertIsNotNone(key)
                images[kind] = key
            conn.execute("INSERT INTO entity_alias(entity_id,alias,normalized_alias,source,confidence) "
                         "VALUES(?,'小米','小米','test',1)", (images['performer'],))
            self.assertIsNotNone(entities.upsert_asset_entity(
                conn, kind='tag', name='合成场景', asset_id=1, role='tag', source='user:test'))
            conn.commit()
            apply_rows(conn, collect(conn), '2026-01-01')
            conn.commit()
            images['agency'] = conn.execute(
                "SELECT id FROM entity WHERE kind='agency' AND canonical_name='Demo Office'").fetchone()[0]
        originals = {}
        for kind, key in images.items():
            path = avatars / f'{kind}-{key}.img'
            image = Image.new('RGB', (920, 740), '#1d6070')
            image.paste('#f2bc73', (60, 80, 470, 560))
            image.paste('#e68876', (310, 250, 900, 680))
            image.save(path, 'PNG')
            Path(str(path) + '.ct').write_text('image/png', encoding='utf-8')
            originals[path] = path.read_bytes()
        for kind, edge in [('icon', 180), ('logo', 330)]:
            path = logos / f'North_Sample.{kind}.img'
            Image.new('RGB', (edge, edge), '#b76853').save(path, 'PNG')
            Path(str(path) + '.ct').write_text('image/png', encoding='utf-8')
            originals[path] = path.read_bytes()
        server.visit('portraits', released=next(iter(originals)))
        for path, content in originals.items():
            self.assertEqual(path.read_bytes(), content)
