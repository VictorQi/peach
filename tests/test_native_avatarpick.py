"""手工头像和别名的确认边界。样片、实体、图片与账本都在临时目录。"""
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from peach import avatar_cover_face, avatar_picker as picker, avatar_provider as avatars, native_stream
from peach import performer_alias_followup as aliases
from support.conditions import windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import link_directory, playback_module


def picture(color="teal", size=(360, 480)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "JPEG")
    return out.getvalue()


def people(conn):
    conn.executemany("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                     "VALUES(?,'performer',?,?,'t','t')", [(71,"蒼野みら","蒼野みら"), (72,"花野れい","花野れい")])
    conn.execute("INSERT INTO entity_alias(entity_id,alias,normalized_alias,source,confidence)"
                 " VALUES(71,'青野みら','青野みら','user:manual',1)")


def asset(conn):
    conn.execute("INSERT INTO asset(id,location,path,name,medium,code,size) "
                 "VALUES(1,'local','sample.mp4','sample.mp4','video','PCHX-702',100)")
    conn.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence)"
                 " VALUES(1,71,'performer','user:manual',1)")


class Picker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spy = Mock(wraps=self.module)
        self.enterContext(patch.object(native_stream, "extension", return_value=self.spy))
        self.covers = self.root / "covers"
        self.covers.mkdir()
        self.art = picker.ArtworkSource(self.covers, lambda _id, _n: None)
        self.cover = self.covers / "PCHX-702.jpg"
        self.cover.write_bytes(picture(size=(640, 320)))

    def connection(self, name):
        path = self.root / name
        path.mkdir()
        conn = self.enterContext(closing(sqlite3.connect(fresh_ledger(path))))
        with conn:
            people(conn)
            asset(conn)
        return conn

    def test_all_alias_outcomes_and_owners_match_a_separate_ledger(self):
        def execute(name):
            db = self.connection(name)
            def apply(person, expected, names):
                with db:
                    return aliases.land(db, person, expected, aliases.MINNANO,
                                        "https://example.invalid/demo", names, "auto:alias@5")
            pool = ["青野みら", "花野れい", "美空あかり", "西空あかり", "み", "Example", "未確認"]
            rng = random.Random(197062)
            cases = [apply(71,"蒼野みら",pool), apply(71,"前の名前",pool), apply(90,"未登録",pool)]
            for _ in range(80):
                person, canonical = rng.choice([(71,"蒼野みら"), (72,"花野れい")])
                cases.append(apply(person, canonical, rng.choices(pool, k=rng.randrange(1, 8))))
            rows = db.execute("SELECT entity_id,alias,normalized_alias,source,confidence FROM entity_alias "
                              "ORDER BY entity_id,alias").fetchall()
            self.assertTrue(any(row['action'] == aliases.TAKEN for row in cases[0]))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return cases, rows, picker.name_chain(db,71), picker.cast_sizes(db,71)
        with patch.object(native_stream,"extension",return_value=None):
            expected = execute("old")
        self.assertEqual(execute("new"),expected)
        self.assertTrue(self.spy.alias_plan.called)
        self.assertTrue(self.spy.avatar_names.called)
        self.assertTrue(self.spy.avatar_cast.called)

    def test_a_failed_alias_batch_cannot_leave_one_new_name_when_the_caller_commits(self):
        db = self.connection("fail")
        db.execute("CREATE TRIGGER stop_alias BEFORE INSERT ON entity_alias WHEN NEW.alias='西空あかり' "
                   "BEGIN SELECT RAISE(ABORT,'cancelled'); END")
        with db:
            db.execute("UPDATE asset SET rating=4 WHERE id=1")
            with self.assertRaises(sqlite3.IntegrityError):
                aliases.land(db,71,"蒼野みら",aliases.MINNANO,"page",["美空あかり","西空あかり"],"auto:alias@5")
        self.assertEqual(db.execute("SELECT alias FROM entity_alias ORDER BY alias").fetchall(), [("青野みら",)])
        self.assertEqual(db.execute("SELECT rating FROM asset WHERE id=1").fetchone(), (4,))

    def test_every_initial_square_keeps_the_original_edges_and_refuses_stale_dimensions(self):
        rng = random.Random(197063)
        for _ in range(2048):
            w,h = rng.randrange(1,4097),rng.randrange(1,2161)
            face = {"cx":rng.randrange(101)/100,"cy":rng.randrange(101)/100,"w":rng.randrange(1,101)/100}
            record = {"px":[w,h],"face":face}
            with patch.object(native_stream,"extension",return_value=None):
                expected = avatar_cover_face.face_square(record,w,h)
            actual = avatar_cover_face.face_square(record,w,h)
            self.assertEqual(actual,expected)
            if actual:
                a,b,c,d = actual
                self.assertTrue(0 <= a < c <= w and 0 <= b < d <= h and c-a == d-b)
            self.assertIsNone(avatar_cover_face.face_square(record,w+1,h))
        self.assertTrue(self.spy.avatar_square.called)

    def test_reference_groups_preserve_current_choice_visible_order_and_crop_bases(self):
        rng = random.Random(197064)
        for _ in range(256):
            items = [picker.Choice(ref=f"choice:{rng.randrange(7)}",source=rng.choice(["asset","history","social"]),
                                   current=bool(rng.randrange(4)==1), label=f"label{rng.randrange(5)}",
                                   detail=str(i%3), bases=(f"b{i}", "common"))
                     for i in range(rng.randrange(1,25))]
            with patch.object(native_stream, "extension", return_value=None):
                expected = picker._distinct_choices(items,self.root,None)
            self.assertEqual(picker._distinct_choices(items,self.root,None),expected)
        self.assertTrue(self.spy.avatar_groups.called)

    def test_an_artist_cannot_use_an_unrelated_or_withdrawn_movie_as_a_new_portrait(self):
        db = self.connection("ownership")
        def read(person):
            return picker.resolve("asset:1:cover",db,self.root,person,None,self.art)
        self.assertEqual(read(71)[0], self.cover.read_bytes())
        with self.assertRaises(picker.PickerError):
            read(72)
        with db:
            db.execute("UPDATE asset SET disposal='vanished' WHERE id=1")
        with self.assertRaises(picker.PickerError):
            read(71)
        self.assertEqual(picker.asset_artwork(db, self.covers, 71), [])
        self.assertTrue(self.spy.avatar_asset.called)

    def test_a_replaced_cover_cannot_supply_pixels_for_an_already_open_frame(self):
        db = self.connection("version")
        old = picker.cover_version(self.cover)
        original = Path.read_bytes
        def read(path):
            body = original(path)
            if path == self.cover:
                path.write_bytes(picture("orange"))
                import os
                after = int(old,16)+2_000_000_000
                os.utime(path, ns=(after,after))
            return body
        with patch.object(Path,"read_bytes",read), self.assertRaises(picker.PickerError):
            picker.resolve("asset:1:cover",db,self.root,71,None,self.art,version=old)

    def test_an_interrupted_replacement_keeps_the_previous_four_files_together(self):
        root = self.root / "avatars"
        before = picture("green")
        old = avatars.install_entity_avatar(root,"performer",71,before,"image/jpeg",{"provider":"demo"},
                                            face={"px":[360,480],"face":None})
        files = [old, Path(f"{old}.ct"), old.with_suffix(".face.json"), Path(f"{old}.provenance.json")]
        saved = [p.read_bytes() for p in files]
        with patch.object(avatars, "FaceProbe", return_value=Mock(side_effect=OSError("interrupted"))):
            with self.assertRaises(OSError):
                avatars.install_entity_avatar(root,"performer",71,picture("blue"),"image/jpeg",{"provider":"next"})
        self.assertEqual([p.read_bytes() == v for p,v in zip(files,saved)],[True]*4)

    def test_a_late_automatic_portrait_cannot_replace_a_confirmed_user_picture(self):
        root = self.root / "avatars"
        before = picture("green")
        old = avatars.install_entity_avatar(root,"performer",71,before,"image/jpeg",
                                            {"provider":"upload","user_selected":True},probe_face=False)
        with self.assertRaises((avatars.AvatarImageError,OSError)):
            avatars.install_entity_avatar(root,"performer",71,picture("blue"),"image/jpeg",
                                          {"provider":"auto"},probe_face=False)
        self.assertEqual(hashlib.sha256(old.read_bytes()).digest(),hashlib.sha256(before).digest())
        self.assertTrue(json.loads(Path(f"{old}.provenance.json").read_text("utf-8"))["user_selected"])
        self.assertTrue(self.spy.avatar_replace.called)

    def test_a_redirected_installation_cannot_write_to_another_folder(self):
        other = self.root / "unrelated"
        other.mkdir()
        link_directory(self.root / "avatars",other)
        with self.assertRaises((avatars.AvatarImageError,OSError)):
            avatars.install_entity_avatar(self.root / "avatars","performer",71,picture(),"image/jpeg",
                                          {"provider":"demo"},probe_face=False)
        self.assertEqual(list(other.iterdir()),[])

    def test_model_states_preserve_failure_and_retry_receipts_without_downloading(self):
        from types import SimpleNamespace
        from peach import face_detect, face_match, face_models
        for available in (False,True):
            for status in (None, "failed", "running", "succeeded", "cancelled"):
                last = SimpleNamespace(status=status, active=status=="running", finished_at=42, id=72, error="fixture")
                runs=Mock()
                runs.query.return_value = [last] if status else []
                with patch.object(face_detect, "bundled_model", return_value=self.root if available else None), \
                        patch.object(face_detect, "MODEL_PATH", self.root / "demo"), \
                        patch.object(face_match, "MODEL_PATH", self.root / "match"):
                    with patch.object(native_stream, "extension", return_value=None):
                        expected = face_models.status(runs)
                    self.assertEqual(face_models.status(runs), expected)
        self.assertTrue(self.spy.avatar_model.called)

    def test_no_incomplete_or_nonfinite_face_record_moves_a_crop(self):
        for data in ({"cx":0.5, "w":0.4}, {"cx":float("nan"), "cy":0.5, "w":0.2},
                     {"cx":0.5, "cy":0.5, "w":float("inf")}, {"cx":0.4, "cy":True, "w":0.2},
                     {"cx":-0.1, "cy":0.5, "w":0.4}, {"cx":0.5,"cy":0.5,"w":2}):
            self.assertIsNone(avatar_cover_face.face_square({"px":[80,120],"face":data},80,120))

    def test_confirmation_requires_a_live_entity_of_the_selected_kind(self):
        from fastapi.testclient import TestClient
        from peach.api import create_app
        from peach.config import PeachSettings
        database = fresh_ledger(self.root)
        with closing(sqlite3.connect(database)) as conn,conn:
            people(conn)
        app = create_app(PeachSettings(db_path=database, configured=True, token="testonly",
                         avatar_root=self.root / "avatars", candidate_root=self.root / "generated",
                         cover_root=self.covers))
        client=TestClient(app)
        self.addCleanup(client.close)
        with patch.object(avatars,"FaceProbe") as detector:
            detector.return_value.return_value = None
            for entity,kind in ((999,"performer"),(71,"creator"),(71,"unknown")):
                response=client.post("/api/avatar-pick",params={"id":entity,"kind":kind,"t":"testonly"},
                                     content=picture(),headers={"content-type":"image/jpeg"})
                self.assertEqual(response.status_code,400)
        self.assertFalse(list((self.root / "avatars").glob("*.img")))
        self.assertFalse(list((self.root / "generated").rglob("performer-*.json")))

    def test_the_selected_face_respects_low_confidence_and_ties(self):
        from peach import face_detect
        rng = random.Random(197065)
        for _ in range(512):
            faces = [face_detect.Face(.5, .4, rng.randrange(1,10)/10, rng.randrange(1,10)/10,
                                     rng.randrange(1,101)/100) for _ in range(rng.randrange(16))]
            with patch.object(native_stream, "extension", return_value=None):
                expected = face_detect.main_face(faces)
            self.assertIs(face_detect.main_face(faces),expected)
        self.assertTrue(self.spy.avatar_face.called)

    def test_failure_publishing_provenance_restores_the_previous_portrait_and_focus(self):
        import os
        root = self.root / "avatars"
        old = avatars.install_entity_avatar(root,"performer",71,picture(),"image/jpeg",{"provider":"demo"},
                                            face={"px":[360,480],"face":None})
        files = [old,Path(f"{old}.ct"),old.with_suffix(".face.json"),Path(f"{old}.provenance.json")]
        saved = [p.read_bytes() for p in files]
        original = os.replace
        failures = []
        def interrupted(a,b):
            if Path(b) == files[-1] and not failures:
                failures.append(True)
                raise OSError("interrupted")
            return original(a,b)
        with patch.object(os, "replace", side_effect=interrupted), self.assertRaises(OSError):
            avatars.install_entity_avatar(root,"performer",71,picture("blue"),"image/jpeg",
                                          {"provider":"next"},probe_face=False)
        self.assertEqual(failures,[True])
        self.assertEqual([p.read_bytes() == v for p,v in zip(files,saved)],[True]*4)
        self.assertFalse(list(root.glob("*.tmp")))

    def test_reassigning_ownership_mid_read_cannot_publish_another_artists_cover(self):
        db = self.connection("reassigned")
        original = Path.read_bytes
        def read(path):
            data = original(path)
            if path == self.cover:
                with db:
                    db.execute("UPDATE asset_entity SET entity_id=72 WHERE asset_id=1")
            return data
        with patch.object(Path,"read_bytes",read),self.assertRaises(picker.PickerError):
            picker.resolve("asset:1:cover",db,self.root,71,None,self.art)


class PickerPage(unittest.TestCase):
    @windows_ledger_roots
    def test_original_picker_applies_a_crop_and_keeps_it_across_restart(self):
        import subprocess
        from types import SimpleNamespace
        from peach import avatar_followup, face_detect, gfriends, settings_file
        from peach.ffmpeg import FFmpegResolver
        from support.conditions import missing_prerequisite
        from support.native_stream import playback_sample
        from tests.test_web_e2e import offline_attempts

        if face_detect.bundled_model(face_detect.MODEL_PATH.name, face_detect.MODEL_SHA256) is None:
            missing_prerequisite("离线确认头像需要 PEACH_FACE_MODELS 指向已核验的随包模型")
        server, movie = playback_sample(self)
        config = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(server.data)})
        self.assertEqual(config.data_root, server.data)
        root = config.directory("generated")
        index = root / "provider-cache" / "performer-avatars" / picker.GFRIENDS_CACHE
        cover = root / "covers" / "PCHX-702.jpg"
        sheet = root / "snapshots" / "1.jpg"
        for folder in (index, cover.parent, sheet.parent):
            folder.mkdir(parents=True, exist_ok=True)
        (index / gfriends.INDEX_NAME).write_text(json.dumps({"Content": {}}), encoding="utf-8")
        sample = Image.new("RGB", (960, 480), "#194463")
        sample.paste("#3c9493", (480, 0, 960, 480))
        sample.paste("#fcbb69", (535, 59, 850, 385))
        sample.paste("#cf5c5e", (705, 258, 900, 425))
        sample.save(cover)
        ffmpeg = FFmpegResolver(server.root).ffmpeg()
        subprocess.run([str(ffmpeg.path), "-nostdin", "-v", "error", "-i", str(movie),
                        "-vf", "fps=1,scale=480:360,tile=3x3", "-frames:v", "1", str(sheet)],
                       cwd=server.root, timeout=30, check=True)
        original = cover.read_bytes()
        with closing(sqlite3.connect(server.db)) as conn, conn:
            people(conn)
            conn.execute("UPDATE asset SET code='PCHX-702',catalog_title='海岸记录',snapshot_path=? WHERE id=1",
                         (str(sheet),))
            conn.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence)"
                         " VALUES(1,71,'performer','user:manual',1)")
            self.assertEqual(aliases.land(conn, 71, "蒼野みら", aliases.MINNANO, "example", ["美空あかり"],
                                          "auto:alias@5")[0]["action"], aliases.WRITE)
        avatar = root / "avatars" / "performer-71.img"
        contract = SimpleNamespace(avatar_root=avatar.parent, candidate_root=root, cover_root=cover.parent)
        for action in ("avatar-save", "avatar-cell", "avatar-reopen"):
            server.visit(action, released=movie)
            self.assertEqual(offline_attempts((server.root / "serve.log").read_text(encoding="utf-8"), server.proxy), [])
            self.assertEqual(cover.read_bytes(), original)
            info = json.loads(Path(f"{avatar}.provenance.json").read_text(encoding="utf-8"))
            self.assertIs(info["user_selected"], True)
            self.assertEqual(info["asset_id"], 1)
            if action == "avatar-save":
                source = original
                self.assertEqual(info["external_id"], "1:cover")
                self.assertEqual(info["crop_source_px"], [960, 480])
            else:
                source = next(root.rglob("1_4.jpg")).read_bytes()
                self.assertEqual(info["external_id"], "1:cell4")
                self.assertEqual(info["crop_source_px"], [480, 360])
            self.assertEqual(info["crop_source_sha256"], hashlib.sha256(source).hexdigest())
            self.assertEqual(info["source_kind"], "user_cropped")
            self.assertEqual(avatar.read_bytes(), picker.crop(source, dict(zip(
                ("x0", "y0", "x1", "y1"), info["crop_box"], strict=True)))[0])
            self.assertFalse(avatar_followup.needs_avatar(avatar.parent, "performer", 71))
            with closing(sqlite3.connect(server.db)) as conn:
                self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM entity_alias WHERE entity_id=71").fetchone(), (2,))
            key = f"{avatar_followup.TASK_KEY}:performer:71"
            self.assertEqual(avatar_followup._run(contract, key, None), avatar_followup.said("hasAvatar"))
            with self.assertRaises(avatars.UserAvatarKept):
                avatars.install_entity_avatar(avatar.parent, "performer", 71, picture(), "image/jpeg",
                                              {"provider": "auto"}, probe_face=False)
            self.assertEqual(info["sha256"], hashlib.sha256(avatar.read_bytes()).hexdigest())
