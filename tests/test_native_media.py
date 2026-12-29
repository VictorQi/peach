"""同一类合成片分别进入原实现和本地媒体工作进程。"""
from __future__ import annotations

from contextlib import closing, redirect_stdout
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops
import psutil

from peach import frame_capture, media_probe
from peach.ffmpeg import FFmpegResolver
from support.conditions import missing_prerequisite, pin_capacity_reserve, windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import build_release, bundle_release, cargo_environment, media_server
from support.native_ocr import first_scan, recorded_tiles

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "build" / "native-test"
WORKER = TARGET / "debug" / ("peach-media.exe" if os.name == "nt" else "peach-media")


def setUpModule():
    if not shutil.which("cargo"):
        missing_prerequisite("本地媒体契约需要 Rust 工具链")
    for action in ("test", "build"):
        subprocess.run(["cargo", action, "--workspace", "--locked", "--target-dir", str(TARGET)],
                       cwd=ROOT, check=True, timeout=600, env=cargo_environment())


class LocalMediaTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        resolver = FFmpegResolver(self.root)
        ffmpeg, ffprobe = resolver.ffmpeg(), resolver.ffprobe()
        if not ffmpeg or not ffprobe:
            missing_prerequisite("原生媒体处理需要 FFmpeg 和 ffprobe")
        self.ffmpeg, self.ffprobe = str(ffmpeg.path), str(ffprobe.path)

    def video(self, folder, sar="1/1", *, audio=False):
        folder.mkdir(exist_ok=True)
        source = folder / "片段 01.mp4"
        sound = ["-f", "lavfi", "-i", "anullsrc=d=4:r=8000", "-c:a", "aac"] if audio else []
        subprocess.run([self.ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=720x576:r=25:d=4", *sound, "-vf", f"setsar={sar}",
                        "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", str(source)],
                       check=True, capture_output=True, timeout=30)
        return source

    def test_local_probe_keeps_display_geometry_and_reports_observed_audio(self):
        from peach import native_media
        for sar, width, audio in (("1/1", 720, False), ("16/15", 768, True), ("8/9", 640, False)):
            with self.subTest(sar=sar):
                source = self.video(self.root / str(width), sar, audio=audio)
                original = media_probe.measure(self.ffprobe, 23, str(source))
                copy = shutil.copyfile(source, source.with_name("副本.mp4"))
                with native_media.bind(WORKER):
                    measured = media_probe.measure(self.ffprobe, 23, str(copy), layout_root=self.root / "layout")
                self.assertEqual(original[:5], (4.0, width, 576, "h264", 25.0))
                self.assertEqual(measured[:5], original[:5])
                self.assertEqual(measured[5], int(audio))
                self.assertEqual(measured[6:], original[6:])
                self.assertEqual(copy.read_bytes(), source.read_bytes())

    def test_sheet_uses_the_original_nine_midpoints_and_display_aspect(self):
        from peach import native_media
        source = self.video(self.root, "16/15")
        for index in range(9):
            at = 4 * (0.03 + 0.94 * (index + 0.5) / 9)
            self.assertTrue(frame_capture.capture_with_retry(
                self.ffmpeg, str(source), at, self.root / f"s{index:02d}.jpg", decode_options=()))
        original = self.root / "original.jpg"
        self.assertTrue(frame_capture.tile_frames(self.ffmpeg, str(self.root / "s%02d.jpg"), 3, 3, original))
        duplicate = shutil.copyfile(source, source.with_name("另一份.mp4"))
        output = self.root / "result.jpg"
        events = []
        with native_media.bind(WORKER):
            native_media.sheet(self.ffmpeg, duplicate, 4, (), output, timeout=120,
                               progress=lambda: events.append(True))
        self.assertGreaterEqual(len(events), 9)
        with Image.open(original) as expected, Image.open(output) as actual:
            self.assertEqual(actual.size, (1440, 1080))
            self.assertIsNone(ImageChops.difference(expected, actual).getbbox())

    def test_worker_rejects_invalid_requests_without_echoing_paths_or_creating_files(self):
        for request in ({}, {"op": "probe", "source": "https://example.invalid/private"},
                        {"op": "sheet", "duration": -1}, {"op": "unknown", "source": "private"}):
            with self.subTest(request=request):
                result = subprocess.run([WORKER], input=json.dumps(request).encode(), cwd=self.root,
                                        capture_output=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(b"private", result.stderr + result.stdout)
                self.assertEqual(list(self.root.iterdir()), [])

    def test_only_direct_local_media_is_eligible(self):
        from peach import native_media, smb_media
        source = self.root / 'movie.mp4'
        self.assertFalse(native_media.handles(source))
        with native_media.bind(WORKER):
            self.assertTrue(native_media.handles(source))
            for path in (self.root / 'part.STRM', self.root / 'disc.iso', 'relative.mp4', 'https://example.invalid'):
                with self.subTest(path=path):
                    self.assertFalse(native_media.handles(path))
            with patch.object(smb_media, 'configured_root', return_value=self.root):
                self.assertFalse(native_media.handles(source))
        self.assertFalse(native_media.handles(source))

    def test_broken_media_restores_mp4_header_but_a_missing_worker_leaves_the_probe_retryable(self):
        from peach import native_media
        from support.mp4 import multi_mdat_mp4
        source = self.root / 'broken.mp4'
        # 保留需要整理的 mdat 布局，移去可读的时间表。
        original = multi_mdat_mp4().replace(b'mvhd', b'free').replace(b'trak', b'free')
        source.write_bytes(original)
        journal = self.root / 'layout'
        with native_media.bind(WORKER):
            result = media_probe.measure(self.ffprobe, 9, str(source), layout_root=journal)
        self.assertEqual(result, (-1, 0, 0, None, 0, 0, None, None, None, 9))
        self.assertEqual(source.read_bytes(), original)
        records = [json.loads(path.read_bytes()) for path in journal.rglob('*.json')]
        self.assertEqual([record['status'] for record in records], ['rolled-back'])
        with native_media.bind(self.root / 'missing-worker'), self.assertRaises(RuntimeError):
            media_probe.measure(self.ffprobe, 9, str(source), layout_root=journal)
        self.assertEqual(source.read_bytes(), original)
        with native_media.bind(WORKER), self.assertRaises(RuntimeError):
            media_probe.measure(str(self.root / 'missing-ffprobe'), 9, str(source), layout_root=journal)
        self.assertEqual(source.read_bytes(), original)

    def test_cancel_and_timeout_reap_the_owned_tree_before_cleaning_the_staging_folder(self):
        from peach import native_media
        source = self.video(self.root)
        output = self.root / 'old.jpg'
        output.write_bytes(b'previous')
        original = subprocess.Popen
        processes, staging, descendants = [], [], []

        def track(*args, **kwargs):
            staging.append(Path(kwargs['cwd']))
            processes.append(original(*args, **kwargs))
            return processes[-1]

        for failure in (InterruptedError('cancel'), subprocess.TimeoutExpired('preview', 1)):
            def stop(error=failure):
                try:
                    descendants.extend(psutil.Process(processes[-1].pid).children(recursive=True))
                except psutil.NoSuchProcess:
                    pass
                raise error

            with self.subTest(failure=failure), native_media.bind(WORKER), \
                    patch.object(subprocess, 'Popen', side_effect=track), self.assertRaises(type(failure)):
                native_media.sheet(self.ffmpeg, source, 4, (), output, timeout=30, progress=stop)
            self.assertFalse(staging[-1].exists())
            self.assertIsNotNone(processes[-1].poll())
            self.assertEqual(psutil.wait_procs(descendants, timeout=2)[1], [])
            self.assertEqual(output.read_bytes(), b'previous')
        self.assertEqual(len(processes), 2)

    def _save_fourth(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from peach import media_configuration, media_imports, onboarding
        from peach import routes_configuration as routes, settings_file
        from support.conditions import without_capacity_reserve

        self.enterContext(patch.dict(os.environ, PEACH_DATA_ROOT=str(self.root), PEACH_TRANSCODE_BACKEND='software'))
        self.enterContext(without_capacity_reserve())
        settings_file.reset_cache()
        self.addCleanup(settings_file.reset_cache)
        config = replace(settings_file.load_config(), present=True)
        for name in ('First', 'Second', 'Third'):
            folder = self.root / name
            folder.mkdir()
            config, _ = media_imports.prepare(config, str(folder))
        settings_file.write(config)
        config = settings_file.load_config()
        original = config.storage_roots
        self.assertEqual(len(original), 3)
        source = self.video(self.root / 'Fourth', '16/15', audio=True)
        sources = media_configuration.rows(config, windows=os.name == 'nt')
        sources.append(dict(location='local', path=str(source.parent), library_policy='local', cost='free'))
        config.directory('database').mkdir(exist_ok=True)
        db = fresh_ledger(config.directory('database'))
        app = FastAPI()
        app.include_router(routes.router)
        app.state.settings = SimpleNamespace(token='test', access_path=self.root / 'access.json',
                                             db_path=db, mdns_name='peach')
        body = dict(revision=routes.revision(config), media_sources=sources, port=config.server.port, scan_now=True)
        with patch.object(routes, 'managed_configuration', return_value=True), TestClient(
                app, client=('127.0.0.1', 50000), base_url='http://127.0.0.1') as client:
            self.assertEqual(client.post('/api/configuration', json=body).status_code, 401)
            client.headers['X-Token'] = 'test'
            response = client.post('/api/configuration', json=body)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()['saved'])
            self.assertEqual(client.post('/api/configuration', json=body).status_code, 409)
        settings_file.reset_cache()
        saved = settings_file.active()
        self.assertEqual(len(saved.storage_roots), 4)
        for key, value in original.items():
            self.assertEqual(saved.storage_roots[key], value)
        location = onboarding.take_first_scan_request(saved)
        self.assertEqual(location, 'configured')
        self.assertFalse(onboarding.take_first_scan_request(saved))
        return saved, db, location

    def test_unavailable_ocr_keeps_the_published_sheet_and_the_retryable_failure(self):
        from peach import cli, image_ocr, library_processing, native_media

        config, db, location = self._save_fourth()
        missing = image_ocr.OcrUnavailable('Windows OCR language unavailable: zh-Hans-CN', engine=True)
        with patch.object(native_media, 'executable', return_value=WORKER), \
                patch.object(image_ocr.ImageReader, '_read', side_effect=missing) as recognize, \
                closing(sqlite3.connect(db)) as connection, redirect_stdout(io.StringIO()):
            self.assertEqual(cli._process_library(SimpleNamespace(db=db, location=location)), 1)
            recognize.assert_called_once()
            state = library_processing.snapshot(config)
            self.assertEqual((state['status'], state['outcome'], state['issue_count']), ('failed', 'partial', 1))
            self.assertEqual(state['issue_preview'][0]['message_code'], 'errors.junkVisual.ocrUnavailable')
            asset_id, preview = connection.execute('SELECT id, snapshot_path FROM asset').fetchone()
            self.assertEqual(state['retryable_asset_ids'], [asset_id])
            with Image.open(preview) as image:
                self.assertEqual(image.size, (1440, 1080))
            self.assertEqual(connection.execute("SELECT status FROM task_run WHERE task_key='library-processing'").fetchall(),
                             [('failed',)])

    def test_fourth_root_save_scan_and_rescan_keep_owners_and_one_published_snapshot(self):
        from peach import cli, image_ocr, library_processing, native_media

        saved, db, location = self._save_fourth()
        with patch.object(native_media, 'executable', return_value=WORKER), \
                patch.object(image_ocr.ImageReader, '_read', side_effect=recorded_tiles) as recognize, \
                patch.object(native_media, 'probe', wraps=native_media.probe) as probe, \
                patch.object(native_media, 'sheet', wraps=native_media.sheet) as sheet, \
                closing(sqlite3.connect(db)) as connection, redirect_stdout(io.StringIO()):
            for count in (1, 2):
                code = cli._process_library(SimpleNamespace(db=db, location=location))
                state = library_processing.snapshot(saved)
                self.assertEqual(code, 0, [item.get('message_code') for item in state['issue_preview']])
                runs = connection.execute("SELECT status,progress_code,progress_current,progress_total "
                                          "FROM task_run WHERE task_key='library-processing' ORDER BY id").fetchall()
                self.assertEqual(len(runs), count)
                self.assertEqual(runs[-1][:2], ('succeeded', 'stage.library.finished'))
                self.assertIsNotNone(runs[-1][2])
                self.assertEqual(runs[-1][2], runs[-1][3])
                rows = connection.execute('SELECT duration,width,height,has_audio,ctx_length,ctx_orient,'
                                          'ctx_quality,snapshot_path FROM asset WHERE disposal IS NULL').fetchall()
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0][:7], (4, 768, 576, 1, 'quick', 'landscape', 'low'))
                with Image.open(rows[0][7]) as image:
                    self.assertEqual(image.size, (1440, 1080))
            probe.assert_called_once()
            sheet.assert_called_once()
            recognize.assert_called_once()
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchone(), ('ok',))
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])

    @windows_ledger_roots
    def test_first_scan_replays_only_the_missing_language_and_persists_nine_results(self):
        from peach import image_ocr, junk_visual, process_job
        from peach.repository import LedgerDatabase
        from tests.test_web_e2e import OfflineProxy, offline_environment

        _, db, location = self._save_fourth()
        pin_capacity_reserve(self.root)
        proxy = OfflineProxy()
        self.addCleanup(proxy.close)
        env = offline_environment(self.root, proxy, PYTHONIOENCODING='utf-8')
        command = [str(ROOT / '.venv' / 'Scripts' / 'peach.exe'), 'process', location]
        unavailable = image_ocr.OcrUnavailable('Windows PowerShell unavailable', engine=True)
        with patch.object(image_ocr.ImageReader, '_windows', side_effect=unavailable), \
                self.assertRaises(image_ocr.OcrUnavailable):
            first_scan(command, env=env)

        build_release()
        missing = image_ocr.OcrUnavailable('Windows OCR language unavailable: zh-Hans-CN', engine=True)
        with patch.object(image_ocr.ImageReader, '_windows', side_effect=missing):
            child = first_scan(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        job = process_job.create_kill_on_close_job()
        try:
            process_job.assign_to_job(job, child)
            output, _ = child.communicate(timeout=120)
        finally:
            process_job.close_job(job)
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
        self.assertEqual(child.returncode, 0, output[-1500:])
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT status FROM task_run WHERE task_key='library-processing'").fetchall(),
                             [('succeeded',)])
            [(asset_id,)] = conn.execute('SELECT id FROM asset').fetchall()
        evidence = junk_visual.read(LedgerDatabase(db), asset_id)[asset_id]
        self.assertEqual(len(evidence['frames']), 9)
        self.assertIn('440', evidence['frames'][5]['text'])

    @unittest.skipUnless(sys.platform in ('win32', 'darwin'), '桌面发行包')
    def test_desktop_worker_bundle_has_runtime_and_licenses_under_the_frozen_root(self):
        from peach import native_media
        release = bundle_release()
        tools = self.root / 'tools' / 'native'
        tools.mkdir(parents=True)
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, '_MEIPASS', self.root, create=True):
            self.assertIsNone(native_media.executable())
            for name in (WORKER.name, 'THIRD_PARTY_NATIVE.txt'):
                shutil.copy(release / name, tools / name)
            self.assertEqual(native_media.executable(), tools / WORKER.name)
            with native_media.bind(native_media.executable()):
                result = native_media.probe(self.ffprobe, self.video(self.root), 20)
        self.assertEqual(result[:3], (4, 720, 576))
        notices = (tools / 'THIRD_PARTY_NATIVE.txt').read_text('utf-8')
        for marker in ('tokio ', 'image ', 'serde_json ', 'LICENSE-UNICODE', 'Copyright'):
            self.assertIn(marker, notices)

    @windows_ledger_roots
    def test_original_page_saves_fourth_root_then_finds_and_plays_the_scanned_movie(self):
        from peach import media_imports, settings_file
        Server = media_server(self, self.root)
        config = settings_file.PeachConfig(Server.data, Server.data / settings_file.SETTINGS_FILENAME,
            present=True, data_root_found=True, server=settings_file.ServerSettings(port=Server.port))
        library_id = None
        for name in ('First', 'Second', 'Third'):
            folder = self.root / name
            folder.mkdir()
            config, key = media_imports.prepare(config, str(folder), library_id=library_id)
            library_id = config.storage_roots[key]['library_id']
        settings_file.write(config)
        old = self.video(self.root / 'First')
        with closing(sqlite3.connect(Server.db)) as connection:
            connection.execute("INSERT INTO asset(location,path,name,medium,duration,width,height) "
                               "VALUES('local',?,?,'video',4,720,576)", (str(old), old.name))
            connection.commit()
        movie = self.video(self.root / 'Fourth', '16/15', audio=True)
        movie = movie.rename(movie.with_name('fourthmovie.mp4'))
        self._save_scan_and_play(Server, movie, first_scan)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS 挂载与预制账本')
    def test_macos_fourth_root_rescans_existing_media_without_rewriting_ledger_paths(self):
        from peach import media_imports, settings_file
        from support.native_stream import playback_sample

        server, movie = playback_sample(self, folder_name='First', subtitles=False)
        config = settings_file.load_config(environ={'PEACH_DATA_ROOT': str(server.data)})
        library_id, = config.library_catalog
        for name in ('Second', 'Third'):
            folder = server.root / name
            folder.mkdir()
            config, _ = media_imports.prepare(config, str(folder), library_id=library_id)
        settings_file.write(config, force=True)
        (server.root / 'Fourth').mkdir()
        # 首扫覆盖全部已配置目录。第四个根为空，待测影片来自已有的 Windows 快照。
        with closing(sqlite3.connect(server.db)) as db, db:
            db.execute('UPDATE asset SET duration=NULL,width=NULL,height=NULL,has_audio=NULL WHERE id=1')
        self._save_scan_and_play(server, movie, subprocess.Popen)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT path,duration,height FROM asset").fetchall(),
                             [(r'B:\Movies\fourthmovie.mp4', 12, 576)])
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))

    def _save_scan_and_play(self, Server, movie, popen):
        from peach import library_processing, onboarding, process_job, settings_file, task_control
        from peach.task_runs import TaskRunStore
        from peach.tray import SetupGate
        from tests.test_web_e2e import offline_environment

        original = settings_file.load_config(environ={'PEACH_DATA_ROOT': str(Server.data)})
        self.assertEqual(len(original.storage_roots), 3)
        Server.visit('save', released=movie)
        saved = settings_file.load_config(environ={'PEACH_DATA_ROOT': str(Server.data)})
        self.assertEqual(len(saved.storage_roots), 4)
        for key, value in original.storage_roots.items():
            self.assertEqual(saved.storage_roots[key], value)
            owner = value["library_id"]
            self.assertEqual(saved.library_catalog[owner], original.library_catalog[owner])
        self.assertTrue((saved.directory('state') / onboarding.RELOAD_NAME).is_file())
        manager = SimpleNamespace(child_environment=lambda: offline_environment(
            Server.root, Server.proxy, PEACH_TRANSCODE_BACKEND='software'))
        gate = SetupGate(manager, saved, waiting=False, popen=popen)
        store = TaskRunStore(Server.db)
        process = gate.start_first_scan(saved)
        self.assertIsNotNone(process)
        job = process_job.create_kill_on_close_job()
        try:
            process_job.assign_to_job(job, process)
            deadline = time.monotonic() + 60
            while process.poll() is None and time.monotonic() < deadline:
                runs = store.query(task_key='library-processing')
                if runs and runs[0].progress_code:
                    break
                try:
                    process.wait(timeout=.05)
                except subprocess.TimeoutExpired:
                    continue
            else:
                self.fail('首扫未发布进行中的任务进度')
            self.assertEqual(len(runs), 1)
            run = runs[0]
            self.assertTrue(run.progress_code.startswith('stage.library.'))
            self.assertEqual(run.status, 'running')
            self.assertEqual(library_processing.snapshot(saved).get('run_id'), run.id)
            task_control.request(store, run.id, 'pause')
            if sys.platform == 'darwin':
                Server.visit('browse-scanning', run_id=run.id, released=movie)
            Server.visit('resume', run_id=run.id)
            code = process.wait(timeout=120)
        finally:
            process_job.close_job(job)
            if process.poll() is None:
                process.kill()
                process.wait(timeout=10)
        state = library_processing.snapshot(saved)
        self.assertEqual(code, 0, ([item.get('message_code') for item in state.get('issue_preview', [])],
                                   (saved.directory('logs') / 'tray-scan.out.log').read_text(encoding='utf-8')[-2500:]))
        self.assertIsNone(gate.start_first_scan(saved))
        self.assertEqual([(r.id, r.status, r.progress_code) for r in store.query(task_key='library-processing')],
                         [(run.id, 'succeeded', 'stage.library.finished')])
        with closing(sqlite3.connect(Server.db)) as connection:
            rows = connection.execute("SELECT width,has_audio,snapshot_path FROM asset WHERE name=?",
                                      (movie.name,)).fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][:2], (768, 1))
            self.assertTrue(Path(rows[0][2]).is_file())
        Server.visit('play', released=movie)
