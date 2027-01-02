"""在只有独立程序的目录里核对旧账本与原命令回执。"""
from contextlib import closing, contextmanager, redirect_stdout
from hashlib import file_digest
from http.cookiejar import CookieJar
import io
import json
import os
import secrets
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from unittest import TestCase
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen
from zipfile import ZipFile

import psutil

from peach import access, cli, media_identity, migrations, settings_file
from peach import ledger_backups as backups
from tests.test_ledger_backups import note, notes
from support.browser import chrome_executable
from support.conditions import missing_prerequisite, windows_ledger_roots

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = 'peach.exe' if os.name == 'nt' else 'peach'
SQL = ROOT / 'migrations'


def setUpModule():
    if not shutil.which('cargo'):
        missing_prerequisite('独立程序需要 Rust 工具链')
    targets = ['-p', 'peach-retire']
    if os.name == 'nt':
        targets.extend(['-p', 'peach-tray'])
    subprocess.run(['cargo', 'build', '--release', '--locked', '--target-dir', 'target', *targets],
                   check=True, cwd=ROOT, timeout=600)


class IsolatedProgram(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.program = self.root / PROGRAM
        shutil.copy2(ROOT / 'target/release' / PROGRAM, self.program)
        self.data = self.root / '数据 #%'
        self.data.mkdir()
        self.db = self.data / 'database' / 'ledger.db'
        self.env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR', 'TEMP', 'TMP') if key in os.environ}
        self.env.update(PATH=str(self.root), PEACH_DATA_ROOT=str(self.data), HOME=str(self.data))

    def invoke(self, *args, expected=0):
        result = subprocess.run([self.program, *args], env=self.env, cwd=self.root, encoding='utf-8',
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, expected, (result.stdout, result.stderr))
        return result.stdout if not expected else result.stderr


class LocalServiceTests(IsolatedProgram):
    @contextmanager
    def start(self):
        service = subprocess.Popen([self.program, 'serve', '--port', '0', '--stop-on-eof'], cwd=self.root,
                                   env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, encoding='utf-8')

        def shutdown():
            service.stdin.close()
            try:
                service.wait(timeout=10)
            except subprocess.TimeoutExpired:
                service.kill()
                service.wait()
                raise
            finally:
                service.stdout.close()
                errors = service.stderr.read()
                if errors:
                    print(errors)
                service.stderr.close()
            self.assertEqual(service.returncode, 0, errors)

        try:
            origin = service.stdout.readline().strip()
            self.assertTrue(origin.startswith('http://127.0.0.1:'), origin)
            probe = '/healthz?ready=1' if self.db.exists() else '/healthz'
            with urlopen(origin + probe, timeout=5) as response:
                status = json.load(response)
                if self.db.exists():
                    self.assertTrue(status['ready'])
                else:
                    self.assertFalse(status['configured'])
            process = psutil.Process(service.pid)
            self.assertFalse(process.children(recursive=True))
            self.assertFalse([m.path for m in process.memory_maps() if 'python' in Path(m.path).name.lower()])
            yield origin
            self.assertFalse(process.children(recursive=True))
            self.assertFalse([m.path for m in process.memory_maps() if 'python' in Path(m.path).name.lower()])
        finally:
            shutdown()

    def request(self, origin, path, *, client=None, body=None, headers=None, status=200):
        fields = {'Origin': origin, **(headers or {})}
        data = None
        if path == '/login':
            data = urlencode(body).encode()
        elif body is not None:
            fields['Content-Type'] = 'application/json'
            data = json.dumps(body).encode()
        req = Request(origin + path, data=data, headers=fields)
        try:
            reply = (client.open if client else urlopen)(req, timeout=10)
        except HTTPError as exc:
            reply = exc
        with reply:
            self.assertEqual(reply.status, status, path)
            if reply.info().get_content_type() == 'application/json':
                return json.load(reply)
            return reply.read()

    def test_password_logins_survive_a_restart_and_respect_device_revocation(self):
        password = secrets.token_urlsafe(26)
        policy = self.data / 'secrets' / 'access.json'
        first, second = [build_opener(HTTPCookieProcessor(CookieJar())) for _ in range(2)]
        sessions = '/api/configuration/access/sessions'
        with self.start() as origin:
            questions = self.request(origin, '/api/setup/questions')
            defaults = {q['key']: q['default'] for q in questions['questions']}
            setup = dict(defaults, media_dir=[], skip_media=True, scan_now=False, access_enabled=True,
                         access_password=password, access_confirm=password)
            self.request(origin, '/api/setup', body=setup, headers={'Origin': 'http://localhost'}, status=403)
            self.assertFalse(self.db.exists())
            self.request(origin, '/api/setup', body=setup, client=first)
            self.request(origin, '/api/setup', body=setup, status=409)
            self.assertTrue(access.verify(access.load(policy), password))
            self.request(origin, '/api/items', status=401)
            self.request(origin, '/login', body={'token': 'wrong'}, status=401)
            self.request(origin, '/login', body={'token': password, 'days': '30'}, client=second)
        with self.start() as origin:
            devices = self.request(origin, sessions, client=first)
            me, other = devices['sessions']
            self.assertTrue(me['current'])
            self.assertFalse(other['current'])
            self.request(origin, '/api/items', client=second)
            removed = self.request(origin, sessions + '/revoke', client=first,
                                   body={'id': other['id'], 'revision': devices['revision']})
            self.assertEqual(removed['removed'], 1)
            self.request(origin, '/api/items', client=second, status=401)
            self.request(origin, '/api/items', client=first)
            new_password = secrets.token_urlsafe(26)
            access.save(policy, new_password)
            self.request(origin, '/api/items', client=first, status=401)
            self.request(origin, '/login', client=first, body={'token': new_password})
            self.request(origin, '/api/items', client=first)
        policy.write_text('{}', encoding='utf-8')
        self.invoke('serve', '--port', '0', '--stop-on-eof', expected=1)

    def test_legacy_library_login_and_same_origin_writes(self):
        self.env['PEACH_TOKEN'] = secrets.token_urlsafe(32)
        self.invoke('migrate', 'upgrade', '--yes')
        with self.start() as origin:
            self.request(origin, '/api/items', status=401)
            client = build_opener(HTTPCookieProcessor(CookieJar()))
            self.request(origin, '/login', body={'token': self.env['PEACH_TOKEN']}, client=client)
            self.assertEqual(self.request(origin, '/api/items', client=client)['total'], 0)
            self.request(origin, '/api/items', headers={'X-Token': self.env['PEACH_TOKEN']})
            self.request(origin, '/api/items', headers={'Host': 'localhost'}, status=403)
            self.request(origin, '/api/search-history', body={'query': 'test'}, client=client,
                         headers={'Origin': 'null'}, status=403)
            self.assertEqual(self.request(origin, '/api/search-history', client=client)['items'], [])

    def test_existing_entities_keep_aliases_and_another_hosts_jobs_stay_in_the_archive(self):
        self.env['PEACH_TOKEN'] = secrets.token_urlsafe(32)
        headers = {'X-Token': self.env['PEACH_TOKEN']}
        self.invoke('migrate', 'upgrade', '--yes')
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript(r"""
                INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at)
                    VALUES(1,'performer','North','north','2020','2020'),(2,'performer','South','south','2020','2020');
                INSERT INTO entity_alias(entity_id,alias,normalized_alias,source)
                    VALUES(1,'Polar','polar','test'),(1,'Polar','polar','second');
                INSERT INTO asset(id,location,path,name,medium,code)
                    VALUES(1,'local','A:\Atlas\one.mp4','one.mp4','video','XYZ-012');
                INSERT INTO asset_entity(asset_id,entity_id,role,source)
                    VALUES(1,1,'performer','test'),(1,2,'performer','test');
                INSERT INTO task_run(task_key,trigger,status,host)
                    VALUES('library-import','manual','running','previous');
            """)
        with self.start() as origin:
            def read(path):
                return self.request(origin, '/api/' + path, headers=headers)

            first, second = read('entity/shapes')['entities']
            self.assertEqual(first['names'], ['North', 'Polar'])
            self.assertEqual(second['parts'], ['costars', 'jav'])
            self.assertEqual(read('tasks')['running'], [])
            self.assertFalse(read('result-updates')['busy'])
            self.assertEqual(read('library-imports')['jobs'], [])
            self.request(origin, '/api/media-processing', headers=headers, body={'metadata_only': True})
            self.request(origin, '/api/media-processing', headers=headers, body={'metadata_only': 0}, status=400)
            self.assertTrue(read('media-processing')['metadata_only'])
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT host,status FROM task_run').fetchall(), [('previous', 'running')])

    @windows_ledger_roots
    def test_a_paused_import_stays_paused_until_the_task_center_cancels_it(self):
        chrome, node = chrome_executable(), shutil.which('node')
        if not chrome or not node:
            missing_prerequisite('任务中心需要 Chrome 和 Node')
        folder = self.root / 'Batch'
        folder.mkdir()
        for index in range(1024):
            (folder / f'{index:04}.mp4').touch()
        with self.start() as origin:
            questions = self.request(origin, '/api/setup/questions')
            fields = {q['key']: q['default'] for q in questions['questions']}
            self.request(origin, '/api/setup', body=dict(fields, media_dir=[], skip_media=True,
                                                         scan_now=False, access_enabled=False))
            result = self.request(origin, '/api/library-imports', body={'path': str(folder)})
            job = result['jobs'][0]['id']
            url = f'/api/tasks/{job}'
            try:
                stopped = self.request(origin, url + '/control', body={'action': 'pause'})['run']
            except AssertionError:
                print(self.request(origin, url)['run'])
                raise
            self.assertEqual(stopped['control']['state'], 'paused')
            initial = self.request(origin, '/api/items?summary_only=1')['total']
            self.assertLess(initial, 1024)
        with self.start() as origin:
            self.assertEqual(self.request(origin, url)['run']['control']['state'], 'paused')
            state = self.request(origin, '/api/library-processing')
            self.assertEqual((state['status'], state['run_id']), ('paused', job))
            updated = self.request(origin, '/api/library-processing',
                                   body={'job_id': state['job_id'], 'action': 'set_speed', 'speed_mode': 'low'})
            self.assertEqual((updated['status'], updated['speed_mode']), ('paused', 'low'))
            env = dict(os.environ, PEACH_E2E_ORIGIN=origin, PEACH_E2E_CHROME=chrome,
                       PEACH_E2E_STEP='cancel', PEACH_E2E_RUN=str(job))
            subprocess.run([node, 'e2e/native-retire.ts'], env=env, cwd=ROOT / 'frontend', check=True, timeout=90)
        with self.start() as origin:
            self.assertEqual(self.request(origin, url)['run']['status'], 'cancelled')
            self.assertEqual(self.request(origin, '/api/library-processing')['status'], 'idle')
            self.request(origin, url + '/control', body={'action': 'resume'}, status=409)
            self.assertEqual(self.request(origin, '/api/items?summary_only=1')['total'], initial)

    @windows_ledger_roots
    def test_import_search_and_play_with_only_the_bundled_application(self):
        from peach.ffmpeg import FFmpegResolver

        chrome, node = chrome_executable(), shutil.which('node')
        tool = FFmpegResolver(self.root).ffmpeg()
        if not chrome or not node or not tool:
            missing_prerequisite('原版界面需要 Chrome、Node 及 FFmpeg')
        folder = self.root / '旅行 %'
        folder.mkdir()
        subprocess.run([str(tool.path), '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=s=480x270:r=24:d=12', '-c:v', 'libx264', '-preset', 'ultrafast',
                        '-threads', '2', '-movflags', '+faststart', str(folder / 'Peach Journey.mp4')],
                       check=True, timeout=30)
        shutil.copyfile(folder / 'Peach Journey.mp4', folder / 'Autumn.mp4')
        for attempt in ('setup', 'resume'):
            with self.start() as origin:
                env = dict(os.environ, PEACH_E2E_ORIGIN=origin, PEACH_E2E_CHROME=chrome,
                           PEACH_E2E_IMPORT_ROOT=str(folder), PEACH_E2E_STEP=attempt)
                subprocess.run([node, 'e2e/native-retire.ts'], env=env, cwd=ROOT / 'frontend', check=True, timeout=90)
            config = settings_file.load_config(self.root, environ=self.env)
            media_identity.validate_catalog(config.library_catalog, config.storage_roots)
            with closing(sqlite3.connect(self.db)) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM asset').fetchone(), (2,))
                self.assertEqual(db.execute('SELECT query FROM search_history').fetchall(), [('Journey',)])
                path, plays, ratio = db.execute(
                    "SELECT path,play_count,leave_ratio FROM asset WHERE name='Peach Journey.mp4'").fetchone()
                self.assertEqual(Path(path), folder / 'Peach Journey.mp4')
                self.assertEqual(plays, 1 if attempt == 'setup' else 2)
                self.assertGreaterEqual(ratio, .45)
        with closing(sqlite3.connect(self.db)) as db:
            db_rows = db.execute('SELECT * FROM asset ORDER BY id').fetchall()
        more = self.root / 'More'
        more.mkdir()
        shutil.copyfile(folder / 'Autumn.mp4', more / 'Summer.mp4')
        with self.start() as origin:
            previous = self.request(origin, '/api/configuration')
            env = dict(os.environ, PEACH_E2E_ORIGIN=origin, PEACH_E2E_CHROME=chrome,
                       PEACH_E2E_IMPORT_ROOT=str(more), PEACH_E2E_STEP='extend')
            subprocess.run([node, 'e2e/native-retire.ts'], env=env, cwd=ROOT / 'frontend', check=True, timeout=90)
            saved = self.request(origin, '/api/configuration')
            self.assertEqual(saved['library_count'], 2)
            self.assertNotEqual(saved['revision'], previous['revision'])
            obsolete = {key: previous[key] for key in ('media_dirs', 'media_sources', 'revision')}
            obsolete.update(scan_now=True, port=str(previous['port']))
            self.request(origin, '/api/configuration', body=obsolete, status=409)
            self.assertEqual(self.request(origin, '/api/configuration'), saved)
        config = settings_file.load_config(self.root, environ=self.env)
        media_identity.validate_catalog(config.library_catalog, config.storage_roots)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute('SELECT * FROM asset ORDER BY id LIMIT 2').fetchall(), db_rows)
            self.assertEqual(db.execute('SELECT count(*) FROM asset').fetchone(), (3,))
            mtime, = db.execute("SELECT mtime FROM asset WHERE name='Summer.mp4'").fetchone()
            self.assertEqual(mtime, time.strftime('%Y-%m-%d', time.localtime((more / 'Summer.mp4').stat().st_mtime)))


class PortableTests(TestCase):
    @windows_ledger_roots
    def test_unpacked_tray_owns_only_its_service_and_preserves_the_new_library_on_exit(self):
        shell = shutil.which('pwsh')
        if not shell:
            missing_prerequisite('打包需要 PowerShell 7')
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        output = root / '产物'
        bundle = root / 'Peach 解压 %'
        subprocess.run([shell, '-NoProfile', '-File', str(ROOT / 'scripts/build_native_portable.ps1'),
                        '-OutputDirectory', str(output)], cwd=ROOT, check=True, timeout=600)
        archive, = output.glob('*.zip')
        with archive.open('rb') as stream:
            self.assertEqual(file_digest(stream, 'sha256').hexdigest(),
                             archive.with_suffix('.zip.sha256').read_text(encoding='utf-8').split()[0])
        with ZipFile(archive) as package:
            self.assertCountEqual(package.namelist(), ['peach.exe', 'peach-tray.exe', 'LICENSE',
                                  'README.txt', 'THIRD_PARTY_NATIVE.txt', 'THIRD_PARTY_NOTICES.md',
                                  'THIRD_PARTY_NOTICES.zh-CN.md'])
            notices = package.read('THIRD_PARTY_NATIVE.txt').decode('utf-8')
            self.assertIn('tray-icon ', notices)
            self.assertIn('axum ', notices)
            self.assertNotIn('pyo3 ', notices)
            package.extractall(bundle)
        env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR', 'TEMP', 'TMP') if key in os.environ}
        env.update(PATH=str(bundle), LOCALAPPDATA=str(root / 'profile'), PEACH_DATA_ROOT=str(root / 'unrelated'))
        for configured in (False, True):
            tray = subprocess.Popen([bundle / 'peach-tray.exe', '--stop-on-eof', '--no-open'], env=env,
                                    cwd=bundle, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, encoding='utf-8')
            try:
                process = psutil.Process(tray.pid)
                deadline = time.monotonic() + 20
                port = None
                while time.monotonic() < deadline and tray.poll() is None:
                    children = process.children(recursive=True)
                    executables = [(p, Path(p.exe())) for p in children if p.is_running()]
                    services = [p for p, path in executables if path == bundle / PROGRAM]
                    if services:
                        print('Tray process tree', [path.name for _, path in executables])
                        self.assertFalse([path.name for _, path in executables if 'python' in path.name.lower()])
                        child, = services
                        self.assertEqual(Path(child.exe()), bundle / PROGRAM)
                        listeners = [row.laddr for row in child.net_connections('tcp4')
                                     if row.status == psutil.CONN_LISTEN]
                        if listeners:
                            addr, = listeners
                            self.assertEqual(addr.ip, '127.0.0.1')
                            port = addr.port
                            break
                    time.sleep(.1)
                self.assertIsNotNone(port)
                origin = f'http://127.0.0.1:{port}'
                with urlopen(origin + '/healthz', timeout=5) as response:
                    self.assertEqual(json.load(response)['configured'], configured)
                for program in (process, *process.children(recursive=True)):
                    self.assertFalse([m.path for m in program.memory_maps() if 'python' in Path(m.path).name.lower()])
                if not configured:
                    with urlopen(origin + '/api/setup/questions', timeout=5) as response:
                        defaults = {q['key']: q['default'] for q in json.load(response)['questions']}
                    body = dict(defaults, media_dir=[], skip_media=True, access_enabled=False, scan_now=False)
                    with urlopen(Request(origin + '/api/setup', data=json.dumps(body).encode(),
                                         headers={'Content-Type': 'application/json', 'Origin': origin}), timeout=10) as reply:
                        self.assertTrue(json.load(reply)['skip_media'])
                with urlopen(origin + '/healthz?ready=1', timeout=5) as response:
                    self.assertTrue(json.load(response)['ready'])
            finally:
                try:
                    stdout, stderr = tray.communicate(timeout=22)
                except subprocess.TimeoutExpired:
                    tray.kill()
                    tray.communicate()
                    raise
                self.assertEqual(tray.returncode, 0, stderr)
            self.assertEqual(stdout.strip(), origin)
            self.assertFalse(child.is_running())
            self.assertFalse((root / 'unrelated').exists())
            self.assertTrue((root / 'profile/Peach Native/peach-data/database/ledger.db').is_file())


class MigrationTests(IsolatedProgram):
    def status(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main(['migrate', 'status', '--db', str(self.db)]), 0)
        self.assertEqual(self.invoke('migrate', 'status', '--db', self.db), output.getvalue())

    def test_an_empty_directory_needs_no_source_tree_and_status_never_creates_a_database(self):
        self.status()
        self.assertFalse(self.db.parent.exists())
        self.invoke('migrate', 'upgrade', expected=1)
        self.assertFalse(self.db.parent.exists())
        self.invoke('migrate', 'upgrade', '--yes')
        self.status()
        self.assertEqual(migrations.plan(self.db, SQL)[1], [])
        self.invoke('migrate', 'upgrade', '--yes')
        self.assertEqual(list(self.db.parent.iterdir()), [self.db])

    def test_upgrade_backs_up_the_live_wal_and_keeps_personal_records(self):
        old = self.root / 'earlier'
        old.mkdir()
        for path in SQL.glob('*.sql'):
            if path.name < '0058_':
                shutil.copyfile(path, old / path.name)
        self.db.parent.mkdir()
        migrations.upgrade(self.db, old)
        sample = (1, 'local', r'R:\media\one.mp4', 'one.mp4', 'video', 3, 80)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('INSERT INTO asset(id,location,path,name,medium,play_count,rating) VALUES(?,?,?,?,?,?,?)',
                         sample)
            conn.commit()
            self.status()
            self.invoke('migrate', 'upgrade', '--db', self.db, '--yes')
        backup, = self.db.parent.glob('ledger.pre-migrate-*.db')
        for db, expected in ((backup, 3), (self.db, 0)):
            self.assertEqual(len(migrations.plan(db, SQL)[1]), expected)
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
                self.assertFalse(conn.execute('PRAGMA foreign_key_check').fetchall())
                row = conn.execute('SELECT id,location,path,name,medium,play_count,rating FROM asset').fetchone()
                self.assertEqual(row, sample)

    def test_interrupted_restore_and_replication_cannot_be_mistaken_for_a_new_library(self):
        self.db.parent.mkdir()
        marker = self.db.with_name('ledger.restore.json')
        marker.write_text('{}', encoding='utf-8')
        self.invoke('migrate', 'upgrade', '--yes', expected=1)
        self.assertFalse(self.db.exists())
        self.assertTrue(marker.exists())
        marker.unlink()
        (self.data / 'config.toml').write_text('[replication]\nenabled = true\n', encoding='utf-8')
        self.invoke('migrate', 'upgrade', '--yes', '--db', self.db, expected=1)
        self.assertFalse(self.db.exists())

    def test_incompatible_migrations_leave_the_original_file_alone(self):
        self.db.parent.mkdir()
        migrations.upgrade(self.db, SQL)
        for sql in ("UPDATE schema_migration SET checksum='changed' WHERE version='0001'",
                    "UPDATE schema_migration SET version='9000' WHERE version='0002'"):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute(sql)
            before = self.db.read_bytes()
            self.invoke('migrate', 'upgrade', '--yes', expected=1)
            self.assertEqual(self.db.read_bytes(), before)
            self.assertFalse(list(self.db.parent.glob('*.pre-*.db')))

    def test_restart_finishes_the_interrupted_restore_before_looking_at_the_schema(self):
        self.db.parent.mkdir()
        migrations.upgrade(self.db, SQL)
        note(self.db, 'original')
        marker = self.db.with_name(backups.MARKER_NAME)
        staged = self.db.with_name(backups.STAGING_NAME)
        saved = self.db.with_name('ledger.pre-restore-20261031-232359.db')
        migrations.sqlite_backup(self.db, saved)
        for outcome in ('kept', 'completed', 'rolled-back'):
            migrations.sqlite_backup(saved, staged)
            note(staged, 'staged')
            if outcome != 'kept':
                self.db.unlink()
            if outcome == 'rolled-back':
                staged.write_bytes(b'broken')
            marker.write_text(json.dumps({'state': 'replacing', 'saved': str(saved)}), encoding='utf-8')
            self.invoke('migrate', 'upgrade', '--yes')
            self.assertEqual(backups.read_result(self.db)['outcome'], outcome)
            self.assertFalse(staged.exists())
            self.assertFalse(marker.exists())
            self.assertEqual(notes(self.db), ['original', 'staged'] if outcome == 'completed' else ['original'])
            self.assertEqual(notes(saved), ['original'])

    def test_shared_marker_wins_a_tie_before_any_files_are_created(self):
        state = self.data / 'state'
        state.mkdir()
        (state / 'device-id').write_text('writer', encoding='utf-8')
        shared = self.root / 'peach-sync' / 'database'
        shared.mkdir(parents=True)
        self.db.parent.mkdir()
        (self.data / 'config.toml').write_text('[replication]\nenabled = true\n', encoding='utf-8')
        self.db.with_name('ledger.db.sync.json').write_text('{"device":"writer","generation":2}', encoding='utf-8')
        remote = shared / 'ledger.db.sync.json'
        remote.write_text('{"device":"other","generation":2}', encoding='utf-8')
        self.invoke('migrate', 'upgrade', '--yes', expected=1)
        self.assertFalse(self.db.exists())
        remote.write_text('{"device":"other","generation":1}', encoding='utf-8')
        self.invoke('migrate', 'upgrade', '--yes')
        self.status()
