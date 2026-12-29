"""外部播放只用临时文件、隔离本机服务和内存播放器回执。"""
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from peach import external_playback as external, local_playback as local, native_stream
from peach import playback_tracking as tracking
from peach.user_messages import UserValueError
from support.conditions import windows_ledger_roots
from support.native_stream import playback_module, playback_sample


class ExternalContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def test_only_the_same_origin_asset_and_service_accept_the_original_six_hour_link(self):
        rng = random.Random(50317)
        moment = 1926000123.875
        origins = ["https://media.test:8443", "http://[::1]:3333", "https://test.example", ""]
        for i in range(256):
            key = rng.randbytes(32)
            origin = origins[i % len(origins)]
            asset = rng.randint(1, 2**60)
            with patch.object(native_stream, "extension", return_value=None):
                old = external.issue(key, asset, origin=origin, now=moment)
            with patch.object(native_stream, "extension", return_value=self.native), \
                    patch.object(external.hmac, "new", side_effect=AssertionError("legacy grant")):
                ticket = external.issue(key, asset, origin=origin, now=moment)
                self.assertTrue(ticket == old)
                self.assertTrue(external.valid(key, asset, old, origin=origin, now=moment + 1))
                for at in [moment - 1.1, int(moment) + external.TTL_SECONDS]:
                    self.assertFalse(external.valid(key, asset, old, origin=origin, now=at))
                self.assertFalse(external.valid(key, asset + 1, old, origin=origin, now=moment))
                self.assertFalse(external.valid(key, asset, old, origin="http://other.test", now=moment))
                self.assertFalse(external.valid(rng.randbytes(32), asset, old, origin=origin, now=moment))
                for bad in ["", "浏览", "x" * 2048, old + ".", old[:-1], old.upper(), old.replace(".", ".中文")]:
                    self.assertFalse(external.valid(key, asset, bad, origin=origin, now=moment))
            with patch.object(native_stream, "extension", return_value=None):
                self.assertTrue(external.valid(key, asset, ticket, origin=origin, now=moment))

    def test_original_desktop_arguments_keep_the_file_separate_and_never_pass_a_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            media = root / "测试 & sample (2).MP4"
            media.write_bytes(b"sample")
            installed = {"mpv":("mpv", str(root / "mpv.exe")), "vlc":("VLC", str(root / "vlc.exe")),
                         "iina":("IINA", "/Applications/IINA.app"), "potplayer":("PotPlayer", "player.exe")}

            def open_with(engine, platform, player, tracked):
                with patch.object(native_stream, "extension", return_value=engine), \
                        patch.object(local, "available", return_value=True), \
                        patch.object(local, "installed", return_value=installed), \
                        patch.object(local.sys, "platform", platform), \
                        patch.object(local.subprocess, "Popen") as launch, \
                        patch.object(local.subprocess, "run") as run, \
                        patch.object(local.os, "startfile", create=True) as association, \
                        patch.object(local.secrets, "token_hex", return_value="7" * 24), \
                        patch.object(local.secrets, "token_urlsafe", return_value="x" * 24), \
                        patch.object(tracking, "free_port", return_value=4400):
                    accepted = local.open_media(media, player, track=MagicMock(return_value=True) if tracked else None)
                    self.assertEqual(launch.call_count + run.call_count + association.call_count, 1)
                    if launch.called:
                        self.assertFalse(launch.call_args.kwargs.get("shell", False))
                        self.assertEqual(launch.call_args.args[0][-1], str(media))
                    return (accepted, launch.call_args, run.call_args, association.call_args)

            for platform, players in [("win32", ("mpv", "vlc", "potplayer", "default")),
                                      ("darwin", ("mpv", "vlc", "iina", "default"))]:
                for player in players:
                    for tracked in (False, True):
                        expected = open_with(None, platform, player, tracked)
                        with patch.object(self.native, "player_command", wraps=self.native.player_command) as plan:
                            self.assertEqual(open_with(self.native, platform, player, tracked), expected)
                            plan.assert_called_once()
            with patch.object(native_stream, "extension", return_value=self.native), \
                    patch.object(local, "available", return_value=True), \
                    patch.object(local.subprocess, "Popen") as launch:
                with self.assertRaises(UserValueError):
                    local.open_media(media.with_suffix(".bat"))
                launch.assert_not_called()

    def test_sequence_of_snapshots_and_accepted_flushes_matches_the_original_tracker(self):
        rng = random.Random(0x8894)
        for _ in range(50):
            player = self.native.PlayerProgress(7)
            legacy = tracking.Progress(7)
            reports = []
            position = 0.0
            for i in range(81):
                position = max(0, position + rng.choice([1, 1.1, -9, 0, 2, 4, 10]))
                frame = tracking.Snapshot(None if i % 8 == 0 else position, 120, i % 5 == 0)
                legacy.observe(frame)
                self.assertTrue(player.observe(frame.position, frame.duration, frame.paused, False, False))
                if i % 7 == 0:
                    expected = legacy.body()
                    self.assertEqual(player.body(), expected)
                    if expected:
                        self.assertEqual(player.first, not reports)
                        self.assertEqual(player.body(), expected)
                        legacy.flush(lambda body, first, reports=reports: reports.append((body, first)))
                        player.acknowledge()
                        self.assertIsNone(player.body())
            legacy.ended = legacy.near_end()
            player.finish(False)
            self.assertEqual(player.body(), legacy.body())
            self.assertFalse(player.observe(999, 1000, False, False, False))
            self.assertEqual(player.body(), legacy.body())

    def test_vlc_other_track_and_mpv_idle_never_mix_positions(self):
        for ended in (True, False):
            player = self.native.PlayerProgress(13)
            self.assertTrue(player.observe(None, None, True, False, True))
            self.assertTrue(player.observe(4, 120, False, False, False))
            self.assertTrue(player.observe(5, 120, False, False, False))
            self.assertFalse(player.observe(0, 200, True, ended, True))
            self.assertEqual(player.body(), {"id":13, "position":5, "duration":120,"seeks":0, "delta":1, "ended":ended})
            player.acknowledge()
            player.finish(ended)
            self.assertIsNone(player.body())

    def test_rejected_first_write_cannot_count_an_open_twice_on_the_next_flush(self):
        from contextlib import ExitStack
        from types import SimpleNamespace
        from peach import routes_media
        from tests.test_native_resume import Ledger
        with tempfile.TemporaryDirectory() as temp, ExitStack() as resources:
            ledger = Ledger(Path(temp))
            resources.callback(ledger.db.close)
            trackers = MagicMock()
            state = SimpleNamespace(web_contract=ledger, playback_trackers=trackers)
            tracker = routes_media._playback_tracker(state, 1)
            tracker(lambda: None, lambda: False)
            report = trackers.start.call_args.args[0].report
            body = dict(id=1, position=4, duration=10, delta=4, ended=False, seeks=0)
            with patch.object(native_stream, "extension", return_value=self.native):
                ledger.db.execute("CREATE TEMP TRIGGER deny_play BEFORE UPDATE OF play_seconds ON asset "
                                  "BEGIN SELECT RAISE(ABORT, 'simulated busy ledger'); END")
                import sqlite3
                with self.assertRaises(sqlite3.IntegrityError):
                    report(body, True)
                self.assertEqual(ledger.row()[0] or 0, 0)
                self.assertEqual(ledger.refreshes, 0)
                ledger.db.execute("DROP TRIGGER deny_play")
                report(body, True)
                self.assertEqual(ledger.row()[:2], (1, 4.0))
                self.assertEqual(ledger.commits, [True])

    def test_restarting_the_service_stops_accepting_issued_links(self):
        from peach.api import create_app
        from peach.config import PeachSettings
        from support.ledger import fresh_ledger
        from support.web import route_client
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            media = root / "media"
            media.mkdir()
            movie = media / "authorized.mp4"
            movie.write_bytes(b"abcdefgh")
            config = PeachSettings(db_path=fresh_ledger(root), configured=True, token="",
                                   follow_state_root=root / "state", allowed_media_roots=(media,))
            app = create_app(config)
            with app.state.database.write_transaction() as db:
                db.execute("INSERT INTO asset(id,location,path,name,medium,size) VALUES(1,'local',?,?,'video',8)",
                           (str(movie), movie.name))
            with patch.object(native_stream, "extension", return_value=self.native):
                with route_client(app) as client:
                    response = client.post("/api/external-playback?id=1", json={})
                    self.assertEqual(response.status_code, 200)
                    link = response.json()
                    self.assertEqual(client.get(link["url"]).content, b"abcdefgh")
                    self.assertEqual(client.head(link["url"], headers={"Range": "bytes=1-2"}).status_code, 206)
                    playlist = client.get(link["playlist"])
                    self.assertEqual(playlist.status_code, 200)
                    self.assertEqual(playlist.headers["cache-control"], "no-store")
                    self.assertTrue(playlist.text.endswith(link["url"] + "\n"))
                with route_client(create_app(config)) as restarted:
                    for address in (link["url"], link["playlist"]):
                        self.assertEqual(restarted.get(address).status_code, 401)

class OriginalExternalPlayer(unittest.TestCase):
    @windows_ledger_roots
    def test_choose_network_player_check_head_and_read_the_playlist(self):
        server, movie = playback_sample(self)
        server.visit("external", released=movie)
