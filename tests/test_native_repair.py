"""媒体修复对照原版，所有破损样片、账本和替换都在测试目录中。"""
from contextlib import closing
from io import BytesIO
import os
from pathlib import Path
import random
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import media_io, mp4repair as repair, mp4recover as recover, native_stream, web_media_repair as web
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module
import test_mp4repair as header
import test_web_media_repair as maintenance


class Repair(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spy = Mock(wraps=self.module)
        self.enterContext(patch.object(native_stream, "extension", return_value=self.spy))

    def test_probe_order_uses_only_unique_known_frame_timestamps(self):
        rng = random.Random(751015)
        for count in range(2, 130):
            times = [n * 400 for n in range(count)]
            output = times[:]
            rng.shuffle(output)
            raw = "".join(f"{pts},\r\n" for pts in output).encode()
            with patch.object(repair, "run_task_process", return_value=header._Probe(raw)):
                order = repair._display_order(Path("probe"), self.root / "movie.mp4", times)
            self.assertEqual(order, [output.index(time) for time in times])
        with patch.object(repair, "run_task_process", return_value=header._Probe(b"0\ninvalid\n")):
            with self.assertRaises(repair.RepairUnavailable):
                repair._display_order(Path("probe"), self.root / "movie.mp4", [0, 400])
        self.assertTrue(self.spy.repair_rank.called)

    def test_replaced_movie_during_probe_does_not_publish_a_stale_header(self):
        case = header.HeaderRepairStoreTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        sidecar = case.sidecar()
        def changed(source, *_):
            source.write_bytes(b"a newly added movie")
            return case.header
        with patch.object(repair, "repaired_header", side_effect=changed):
            self.assertFalse(case.store.repair_now(6297, case.source))
        self.assertFalse(sidecar.exists())

    def test_only_the_expected_sibling_can_be_swapped_in(self):
        source = self.root / "video.mp4"
        source.write_bytes(b"original")
        foreign = self.root / "new.mp4"
        foreign.write_bytes(b"unrelated")
        with self.assertRaises((OSError, repair.RepairUnavailable)):
            recover.swap_in(source, foreign)
        self.assertEqual(source.read_bytes(), b"original")
        self.assertEqual(foreign.read_bytes(), b"unrelated")

    def test_composition_timing_and_chunk_addresses_match_the_original(self):
        rng = random.Random(750014)
        def render(path, data, order):
            path.write_bytes(data)
            with patch.object(repair, "_display_order", return_value=order):
                result = repair.repaired_header(path, Path("ffprobe"))
            self.assertEqual(path.read_bytes(), data)
            return result

        for i in range(96):
            count = len(header.DECODE_TO_DISPLAY)
            order = list(range(count))
            rng.shuffle(order)
            source = self.root / f"case-{i}.mp4"
            options = dict(timescale=1000, sample_delta=400, samples=count, keyframe_every=6)
            data = header.tail_mp4() if i % 2 else header.minimal_mp4(**options)

            with patch.object(native_stream, "extension", return_value=None):
                reference = render(source.with_suffix(".ref"), data, order)
            self.assertEqual(render(source, data, order), reference)
        self.assertEqual(self.spy.repair_rebuild.call_count, 96)

    def test_an_extended_header_cannot_be_shorter_than_its_own_length_field(self):
        self.assertEqual(repair._top_level(BytesIO(struct.pack(">I4sQ", 1, b"mdat", 12))), [])
        self.assertEqual(repair._top_level(BytesIO(struct.pack(">I4sQ", 1, b"mdat", 16))), [(b"mdat", 0, 16, 16)])

    def test_invalid_sidecar_ranges_are_unavailable_before_any_payload_read(self):
        path = self.root / "sidecar"
        for start, end in [(61, 60), (2, 2), (10, 2**64 - 1)]:
            path.write_bytes(repair.SIDECAR_MAGIC + struct.pack(">QQQQ", 1, 1, start, end) + b"xy")
            self.assertIsNone(repair.read_sidecar(path))

    def test_untrusted_sample_counts_and_duplicate_rank_are_bounded(self):
        payload = struct.pack(">IIII", 0, 1, 0xFFFFFFFF, 400)
        with self.assertRaises(ValueError):
            self.module.repair_decode(payload)
        with self.assertRaises(ValueError):
            self.module.repair_timing([0, 400, 800], [0, 0, 2])
        rng = random.Random(750015)
        for _ in range(1024):
            data = rng.randbytes(rng.randrange(100))
            try:
                times = self.module.repair_decode(data)
            except ValueError:
                continue
            self.assertEqual(sorted(times), times)
            self.assertLessEqual(len(times), 4_000_000)

    def test_reference_choice_and_playability_match_for_finite_measurements(self):
        rng = random.Random(750016)
        cases = [{"video": i / 10, "audio": (i + diff) / 10} for i in range(120) for diff in (-3, 0, 1, 4)]
        for durations in cases:
            errors = rng.randrange(6)
            with patch.object(native_stream, "extension", return_value=None):
                expected = recover.acceptable(durations, errors)
            self.assertEqual(recover.acceptable(durations, errors), expected)
        for i in range(64):
            source = rf"R:\库\影片\{i:02}.mp4"
            pool = [rf"R:\库\{group}\{n:02}.mp4" for group in ("影片", "另一批") for n in range(28)]
            rng.shuffle(pool)
            with patch.object(native_stream, "extension", return_value=None):
                expected = recover.pick_references(source, pool)
            self.assertEqual(recover.pick_references(source, pool), expected)
        self.assertTrue(self.spy.repair_references.called)
        self.assertTrue(self.spy.repair_acceptable.called)

    def test_nonfinite_or_negative_measurements_never_select_an_output(self):
        for value in (float("nan"), float("inf"), -1):
            self.assertFalse(recover.acceptable({"video": value}, 0))
            self.assertFalse(recover.acceptable({"video": 120, "audio": value}, 0))

    def test_an_existing_stage_alias_cannot_truncate_someone_elses_file(self):
        source, repaired, owned = [self.root / name for name in ("source.mp4", "done.mp4", "owned.bin")]
        source.write_bytes(b"original")
        repaired.write_bytes(b"recovered")
        owned.write_bytes(b"protected")
        alias = source.with_name(f".{source.name}.peach-repair.tmp")
        os.link(owned, alias)
        with self.assertRaises((OSError, repair.RepairUnavailable)):
            recover.stage_replacement(source, repaired)
        self.assertEqual(owned.read_bytes(), b"protected")
        self.assertEqual(source.read_bytes(), b"original")
        self.assertEqual(repaired.read_bytes(), b"recovered")

    def fixture(self):
        case = maintenance.MediaRepairRunTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        raw = "B:" + maintenance.SEP + "cut.mp4"
        return case, raw, case.media / "cut.mp4"

    def run_recovery(self, case, raw, tool):
        with patch.object(recover, "recover", side_effect=tool), media_io.MountWorker() as worker:
            return web._recover(case.contract, worker, 6, raw, tuple(map(Path, ["untrunc", "ffmpeg", "ffprobe"])))

    def test_failed_probe_or_decoder_cannot_approve_partial_output(self):
        from subprocess import CompletedProcess
        source = self.root / "broken.mp4"
        for failure in ("probe", "decoder"):
            def run(args, timeout, failure=failure):
                if args[0] == "untrunc":
                    Path(args[args.index("-dst") + 1]).write_bytes(maintenance.CUT_SHORT)
                stdout = b"video,10\naudio,10\n" if args[0] == "probe" else b""
                return CompletedProcess(args, int(args[0] == failure), stdout, b"read failure")

            with self.subTest(failure=failure), patch.object(recover, "_run", side_effect=run):
                with self.assertRaises(repair.RepairUnavailable):
                    recover.recover(source, [self.root / "reference.mp4"], untrunc=Path("untrunc"),
                                    ffprobe=Path("probe"), ffmpeg=Path("decoder"), work=self.root, total=10)
                self.assertFalse((self.root / "recovered-0.mp4").exists())

    def test_changed_source_during_repair_is_not_swapped_or_recorded(self):
        case, raw, source = self.fixture()
        before = case.ledger_row(6)
        def changed(*args, **kwargs):
            output = case.recover(*args, **kwargs)
            source.write_bytes(b"another movie")
            return output
        self.assertFalse(self.run_recovery(case, raw, changed))
        self.assertEqual(source.read_bytes(), b"another movie")
        self.assertEqual(case.ledger_row(6), before)
        self.assertEqual(list(case.media.glob(".*.peach-*")), [])

    def test_user_relocating_the_movie_during_recovery_preserves_both_files(self):
        case, raw, source = self.fixture()
        before = case.ledger_row(6)
        def relocated(*args, **kwargs):
            output = case.recover(*args, **kwargs)
            with closing(sqlite3.connect(case.db_path)) as wr, wr:
                wr.execute("UPDATE asset SET path=? WHERE id=6", (raw + ".new",))
            return output
        self.assertFalse(self.run_recovery(case, raw, relocated))
        self.assertEqual(source.read_bytes(), maintenance.CUT_SHORT)
        self.assertEqual(case.ledger_row(6), before)
        self.assertEqual(list(case.media.glob(".*.peach-*")), [])

    def test_a_changed_version_does_not_inherit_the_old_repair_failure(self):
        case, raw, source = self.fixture()
        original = maintenance.MediaRepairRunTests.recover
        def changing(*args, **kwargs):
            result = original(case, *args, **kwargs)
            source.write_bytes(maintenance.CUT_SHORT + b"new version")
            return result
        case.recover = changing
        case.run_once()
        verdict = web._load_cache(case.contract)
        self.assertNotEqual(verdict.get(web._key(6, source, source.stat())), web.UNAVAILABLE)
        self.assertEqual(source.read_bytes(), maintenance.CUT_SHORT + b"new version")

    def test_a_change_at_the_commit_boundary_preserves_the_users_decision(self):
        case, raw, source = self.fixture()
        before = case.ledger_row(6)
        record = web._record_replacement
        def dispose(*args, **kwargs):
            with closing(sqlite3.connect(case.db_path)) as db, db:
                db.execute("UPDATE asset SET disposal='trash',disposal_reason='manual' WHERE id=6")
            return record(*args, **kwargs)
        with patch.object(web, "_record_replacement", side_effect=dispose):
            self.assertFalse(self.run_recovery(case, raw, case.recover))
        self.assertEqual(source.read_bytes(), maintenance.CUT_SHORT)
        self.assertEqual(case.ledger_row(6), before)
        with closing(sqlite3.connect(case.db_path)) as db:
            self.assertEqual(db.execute("SELECT disposal FROM asset WHERE id=6").fetchone(), ("trash",))

    def test_failed_ledger_commit_returns_original_media_and_cleans_staging(self):
        case, raw, source = self.fixture()
        before = case.ledger_row(6)
        with patch.object(web, "_record_replacement", side_effect=OSError("ledger unavailable")):
            self.assertFalse(self.run_recovery(case, raw, case.recover))
        self.assertEqual(source.read_bytes(), maintenance.CUT_SHORT)
        self.assertEqual(case.ledger_row(6), before)
        self.assertEqual(list(case.media.glob(".*.peach-*")), [])


class RepairPage(unittest.TestCase):
    @windows_ledger_roots
    def test_repair_a_real_b_frame_movie_then_reopen_its_virtual_stream_after_restart(self):
        import hashlib
        import subprocess
        from peach.ffmpeg import FFmpegResolver
        from peach.mp4index import _find, _video_stbl, composition_offsets_present
        from support.native_stream import playback_sample
        server, movie = playback_sample(self)
        tools = FFmpegResolver(server.root)
        encoded = server.root / "ordered.mp4"
        subprocess.run([str(tools.ffmpeg().path), "-v", "error", "-nostdin", "-i", str(movie),
                        "-c:v", "libx264", "-preset", "veryfast", "-threads", "2", "-bf", "2", "-g", "50",
                        "-x264-params", "b-adapt=0:b-pyramid=none", "-bsf:v", "filter_units=remove_types=6",
                        "-movflags", "+faststart", "-c:a", "copy", str(encoded)], check=True, timeout=45)
        damaged = bytearray(encoded.read_bytes())
        moov = _find(damaged, 0, len(damaged), b"moov")
        _, table = _video_stbl(damaged, *moov)
        start, _ = _find(damaged, *table, b"ctts")
        damaged[start-4:start] = b"free"
        movie.write_bytes(damaged)
        digest = hashlib.sha256(damaged).digest()
        self.assertIs(composition_offsets_present(movie), False)
        with closing(sqlite3.connect(server.db)) as db, db:
            db.execute("UPDATE asset SET size=?,rating=3 WHERE id=1", (movie.stat().st_size,))
        server.visit("repair-start", released=movie)
        stored = list(server.data.rglob("*.mp4hdr"))
        self.assertEqual(len(stored), 1)
        fixed = repair.read_sidecar(stored[0])
        self.assertIsNotNone(fixed)
        self.assertTrue(header.table(header.moov_of(fixed.prefix), b"ctts"))
        complete = server.root / "virtual.mp4"
        complete.write_bytes(fixed.prefix + damaged[fixed.payload_start:fixed.payload_end] + fixed.suffix)
        self.assertIs(composition_offsets_present(complete), True)
        result = subprocess.run([str(tools.ffprobe().path), "-v", "error", "-select_streams", "v:0",
                                 "-show_entries", "frame=pts", "-of", "csv=p=0", str(complete)],
                                capture_output=True, timeout=25, check=True)
        times = [int(row.strip(b",")) for row in result.stdout.splitlines() if row.strip(b",")]
        self.assertEqual(len(times), 300)
        self.assertEqual(times, sorted(set(times)))
        server.visit("repair-reopen", released=movie)
        self.assertEqual(hashlib.sha256(movie.read_bytes()).digest(), digest)
        self.assertEqual(repair.read_sidecar(stored[0]), fixed)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT id,path,rating FROM asset").fetchall(), [(1, str(movie), 3)])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

        if binary := os.environ.get(recover.UNTRUNC_ENV):
            self._restore_index(Path(binary))

    def _restore_index(self, binary):
        """发布构建指定随包 untrunc 时，再走完整换片和重启播放。"""
        import hashlib
        import shutil
        import subprocess
        from peach.ffmpeg import FFmpegResolver
        from support.native_stream import playback_sample

        def sha(path):
            return hashlib.sha256(path.read_bytes()).digest()

        server, movie = playback_sample(self)
        managed = server.data / "tools" / "untrunc" / "untrunc.exe"
        managed.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(binary, managed)
        reference = movie.with_name("reference.mp4")
        shutil.copyfile(movie, reference)
        ref_hash = sha(reference)
        boxes = repair.top_level_boxes(movie)
        self.assertEqual(boxes[-1][0], b"moov")
        with movie.open("r+b") as stream:
            stream.truncate(boxes[-1][1])
        original = sha(movie)
        self.assertTrue(recover.missing_index(movie))
        with closing(sqlite3.connect(server.db)) as db, db:
            db.execute("UPDATE asset SET duration=-1,hash='obsolete',hash_kind='sha1',rating=4,size=? WHERE id=1",
                       (movie.stat().st_size,))
            db.execute("INSERT INTO asset(id,location,path,name,medium,size,duration,width,height) "
                       "VALUES(2,'local',?,?,'video',?,12,768,576)",
                       (str(reference), reference.name, reference.stat().st_size))
        server.visit("repair-start", released=movie)
        kept = movie.with_name(f".{movie.name}.peach-original")
        self.assertEqual(sha(kept), original)
        self.assertNotEqual(sha(movie), original)
        self.assertFalse(recover.missing_index(movie))
        self.assertEqual(sha(reference), ref_hash)
        self.assertFalse(list(movie.parent.glob("*.tmp")))
        with closing(sqlite3.connect(server.db)) as db:
            row = db.execute("SELECT duration,size,rating,hash,hash_kind FROM asset WHERE id=1").fetchone()
            self.assertGreater(row[0], 10)
            self.assertEqual(row[1:], (movie.stat().st_size, 4, None, None))
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        probe = FFmpegResolver(server.root).ffprobe().path
        measured = subprocess.check_output([str(probe), "-v", "error", "-show_entries", "format=duration",
                                            "-of", "csv=p=0", str(movie)], timeout=12)
        self.assertEqual(float(measured), row[0])
        with patch.dict(os.environ, PEACH_E2E_REPAIRED_DURATION=str(row[0])):
            server.visit("index-reopen", released=movie)
        self.assertEqual(sha(kept), original)
