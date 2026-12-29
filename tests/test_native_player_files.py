"""定位与外部播放器只接受本次授权范围的路径和回执。"""
import json
from pathlib import Path
import random
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from peach import native_stream, playback_tracking as tracking, routes_api, settings_file
from support.native_stream import link_directory, playback_module


class ExternalBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def test_reveal_accepts_known_roots_and_distinguishes_missing_from_other_libraries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            data = root / "data"
            state = data / "state"
            state.mkdir(parents=True)
            other = root / "other"
            other.mkdir()
            log = state / "日志.txt"
            log.write_text("example")
            (other / "private.txt").write_text("other")
            link_directory(state / "alias", other)
            config = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(data)})
            with patch.object(settings_file, "active", return_value=config), \
                    patch.object(native_stream, "extension", return_value=self.native), \
                    patch.object(self.native, "reveal_target", wraps=self.native.reveal_target) as native:
                self.assertEqual(routes_api._own_data_path(str(data)), data)
                self.assertEqual(routes_api._own_data_path(str(log)), log)
                self.assertEqual(routes_api._own_data_path(str(state / "gone.txt")), state / "gone.txt")
                for path in (other / "private.txt", state / "alias/private.txt", state / "../../other/private.txt"):
                    self.assertIsNone(routes_api._own_data_path(str(path)))
                self.assertEqual(native.call_count, 6)

    def test_vlc_fractional_positions_and_mpv_event_order_survive_generated_sequences(self):
        rng = random.Random(483)
        for i in range(512):
            duration, ratio = rng.randrange(1, 7200), rng.random()
            same = i % 6 != 0
            playing = i % 5 != 0
            name = "movie.mp4" if same else "other.mp4"
            report = {"length": duration, "position": ratio, "time": 1, "state": "playing" if playing else "paused",
                      "information": {"category": {"meta": {"filename": name}}}}
            self.assertEqual(self.native.vlc_snapshot(json.dumps(report).encode(), "movie.mp4"),
                             (ratio * duration, duration, not playing, not same))
            response = {"request_id": i, "error": "success", "data": ratio}
            self.assertEqual(self.native.mpv_reply(json.dumps(response).encode(), i), (False, True, ratio))
            self.assertEqual(self.native.mpv_reply(json.dumps(response).encode(), i + 1), (False, False, None))
        self.assertEqual(self.native.mpv_reply(b'{"event":"end-file","reason":"eof"}', 7), (True,False,None))
        for bad in (b'[0]', b'\xff', b'{}' + b' ' * 1048576):
            with self.assertRaises(ValueError):
                self.native.vlc_snapshot(bad, "movie.mp4")
            with self.assertRaises(ValueError):
                self.native.mpv_reply(bad, 1)

    def test_a_flooded_pipe_stops_prefetching_and_closes_without_another_consumer(self):
        class Pipe:
            calls = 0
            def __init__(self):
                self.closed = Event()
            def read(self, size):
                self.calls += 1
                return b"x" * size if self.calls <= 256 else b""
            def close(self):
                self.closed.set()
        pipe = Pipe()
        channel = tracking.PipeChannel(pipe)
        try:
            self.assertEqual(len(channel.recv(1)), 65536)
            self.assertGreater(channel._arrived.maxsize, 0)
            self.assertLessEqual(channel._arrived.maxsize * 65536, 1 << 20)
        finally:
            channel.close()
        self.assertTrue(pipe.closed.wait(2))
        channel._reader.join(2)
        self.assertFalse(channel._reader.is_alive())
        self.assertLess(pipe.calls, 32)
