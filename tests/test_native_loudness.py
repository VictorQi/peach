"""同一段本地声音分别交给两套响度测量器，关闭时不得迟到发布。"""
import json
from pathlib import Path
import random
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from peach import native_stream, playback_loudness as loud
from peach.ffmpeg import FFmpegResolver
from support.conditions import missing_prerequisite
from support.native_stream import link_directory, playback_module


class NativeLoudness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.resolver = FFmpegResolver(self.root)
        if not self.resolver.ffprobe() or not self.resolver.ffmpeg():
            missing_prerequisite("播放器响度测量需要 FFmpeg")

    def sample(self, name, sound):
        path = self.root / (name + ".wav")
        subprocess.run([str(self.resolver.ffmpeg().path), "-v", "error", "-nostdin",
                        "-f", "lavfi", "-i", sound, "-t", "0.9", "-c:a", "pcm_s16le", str(path)],
                       timeout=10, check=True)
        return path

    def service(self, name):
        worker = loud.PlaybackLoudness(self.resolver, self.root / name)
        self.addCleanup(worker.close)
        return worker

    def test_independent_cache_matches_original_for_mono_stereo_and_silence(self):
        for i, sound in enumerate(["sine=frequency=631:sample_rate=44100",
                                   "aevalsrc=0.3*sin(347*t)|0.8*sin(129*t):s=48000",
                                   "anullsrc=cl=stereo:r=44100"]):
            path = self.sample(str(i), sound)
            before, after = self.service(f"old{i}"), self.service(f"new{i}")

            def finish(service, engine):
                with patch.object(native_stream, "extension", return_value=engine):
                    gain, phase, pending = service._result(1, path, path.stat(), prepare=True, background=False)
                    self.assertEqual((gain, phase), (None, "measuring"))
                    self.assertTrue(pending.result(timeout=20))
                    receipt = service.result(1, path, path.stat())
                value = json.loads((service.cache_root / "1.json").read_text(encoding="utf-8"))
                return receipt, value
            expected = finish(before, None)
            with patch.object(after, "_run", side_effect=AssertionError("legacy loudness")):
                self.assertEqual(finish(after, self.native), expected)
            self.assertEqual(expected[0][1], "unavailable" if i == 2 else "ready")
            self.assertEqual(len(list(after.cache_root.glob("*.json"))), 1)

    def test_cancel_after_last_frame_prevents_publication_and_releases_the_slot(self):
        path = self.sample("music", "sine=frequency=330")
        worker = self.service("late")
        original = loud._file_generation
        calls = 0

        def generation(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                worker.note_activity()
            return original(*args)
        with patch.object(native_stream, "extension", return_value=self.native), \
                patch.object(loud, "_file_generation", side_effect=generation), \
                patch.object(worker, "_idle", return_value=True):
            status, pending = worker.prepare_background(1, path, path.stat())
            self.assertEqual(status, "measuring")
            self.assertFalse(pending.result(timeout=20))
            self.assertFalse((worker.cache_root / "1.json").exists())
            self.assertTrue(worker.background_ready())

    def test_a_linked_cache_must_not_return_or_replace_a_different_library_measurement(self):
        path = self.sample("different", "sine=frequency=220")
        worker = self.service("cache")
        other = self.root / "other"
        other.mkdir()
        link_directory(worker.cache_root, other)
        value = json.dumps({"generation": loud._file_generation(path, path.stat()), "measurement": [-24, -5]})
        (other / "1.json").write_text(value, encoding="utf-8")
        with patch.object(native_stream, "extension", return_value=self.native):
            self.assertEqual(worker.result(1, path, path.stat(), prepare=True), (None, "unavailable"))
        self.assertEqual((other / "1.json").read_text(encoding="utf-8"), value)

    def test_seeded_peak_reserve_and_gain_follow_python_rounding(self):
        rng = random.Random(5321)
        for _ in range(2048):
            level = rng.randint(-900, 0) / 10
            peak = rng.randint(-600, 80) / 10
            summary = f"Integrated loudness:\n I: {level} LUFS\n LRA: 0.0 LU\nTrue peak:\n Peak: {peak} dBFS\n"
            expected = loud._measurement(summary.encode())
            self.assertEqual(self.native.loudness_summary(summary.encode()), expected)
            if expected:
                self.assertEqual(self.native.playback_gain(*expected), loud.playback_gain(*expected))
