"""同目录的 NFO 和海报只属于已核实的那一部影片。"""
from contextlib import closing
import io
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from PIL import Image
from peach import library_nfo as nfo, library_processing as processing, local_poster, native_stream
from peach.settings_file import PeachConfig
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_module, link_directory


class Sidecar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.spy = Mock(wraps=self.module)
        self.enterContext(patch.object(native_stream, "extension", return_value=self.spy))

    def test_xml_fields_and_original_evidence_match_the_old_reader_across_encodings(self):
        cases = [
            "<title>Café &amp; Son</title><studio>A & B</studio><originaltitle>Actual</originaltitle>",
            "<title> A <![CDATA[&amp; C]]><!-- & --> B</title><set><name>Series</name></set><num>ABC-123</num>",
            "<uniqueid type='jav'>ABC-123</uniqueid><id>tt555</id><name>Test</name><actor/><actor><name>Jo</name></actor>",
            "<genre>B</genre><tag>A</tag><genre>A</genre><tag>C</tag><tag>A</tag><thumb>folder.jpg</thumb>",
            "<set>World</set><aired>2025</aired><id>FC2-PPV-1234567</id><art><poster>art/front.jpg</poster></art>",
            "<sorttitle>ABC-123</sorttitle><uniqueid>ABC-123</uniqueid><localtitle>Film</localtitle><thumb aspect='poster'>x.jpg</thumb>",
            "<runtime>120</runtime><director>Sample</director><generator>source</generator><title>one &unknown; two</title>",
        ]
        for kind in ("movie", "episodedetails", "musicvideo"):
            for encoding in ("utf-8", "utf-16", "utf-16-le", "utf-16-be", "iso-8859-1"):
                for body in cases:
                    raw = (f'<?xml version="1.0" encoding="{encoding}"?><{kind}>{body}</{kind}>').encode(encoding)
                    a, b = self.root / "old.nfo", self.root / "new.nfo"
                    a.write_bytes(raw)
                    b.write_bytes(raw)
                    with patch.object(native_stream, "extension", return_value=None):
                        expected = nfo.read_nfo(a)
                    self.assertEqual(nfo.read_nfo(b), expected, (encoding, kind, body))
        self.assertEqual(self.spy.sidecar_document.call_count, 105)

    def test_malformed_input_and_multiple_explicit_codes_do_not_become_a_title(self):
        path = self.root / "movie.nfo"
        for text in ("<!DOCTYPE movie><movie/>", '<!ENTITY x "a"><movie/>', "<library/>",
                     "<movie><num>ABC-123</num><id>XYZ-456</id></movie>", "<movie><title>Test</movie>"):
            for encoding in ("utf-8", "utf-16-be"):
                path.write_bytes(text.encode(encoding))
                with self.assertRaises((ET.ParseError, ValueError)):
                    nfo.read_nfo(path)
        path.write_bytes(b"<movie/>" + b" " * (1 << 20))
        with self.assertRaises(ValueError):
            nfo.read_nfo(path)
        rng = random.Random(252658)
        for index in range(256):
            raw = rng.randbytes(index)
            path.write_bytes(raw)
            with self.assertRaises((ET.ParseError, ValueError)):
                nfo.read_nfo(path)

    def test_generated_release_groups_and_numbered_stills_keep_exact_precedence(self):
        rng = random.Random(252659)
        pool = ["ABC-123-CD1.mp4", "ABC-123-CD2.mkv", "ABC-124.mp4", "abc-123-4k.mp4", "ABC-123.nfo",
                "ABC-123-4K.nfo", "ABC-123-CD1.NFO", "movie.nfo", "poster.jpg", "folder.jpeg",
                "ABC-123-CD1-poster.jpg", "ABC-123-CD1.png", "ABC-123-CD2.jpg", "ABC-123-CD3.jpg",
                "cover.png", "ABC-123-CD1-poster.tbn", "独立.mkv", "独立.jpg", "独立.nfo"]

        def selected(folder, names):
            files = {name.casefold(): folder / name for name in names}
            index = nfo.SidecarIndex(files)
            result = []
            for path in files.values():
                if path.suffix not in {".mp4", ".mkv"}:
                    continue
                doc, posters = index.for_video(path)
                result.append((doc.name if doc else None, [p.name for p in posters]))
            return result

        for _ in range(128):
            names = rng.sample(pool, rng.randrange(2, len(pool))) + [pool[0]]
            with patch.object(native_stream, "extension", return_value=None):
                expected = selected(self.root / "old", names)
            self.assertEqual(selected(self.root / "new", names), expected)
        self.assertTrue(self.spy.sidecar_select.called)

    def test_local_art_rejects_remote_paths_and_retargeted_parents_before_publication(self):
        media = self.root / "media"
        media.mkdir()
        outside = self.root / "other"
        outside.mkdir()
        (outside / "image.jpg").write_bytes(b"unrelated")
        link_directory(media / "art", outside)
        for value in ("art/image.jpg", "../other/image.jpg", "https://example.invalid/file.jpg", "file:///other"):
            self.assertIsNone(nfo.local_art(media / "movie.mp4", {"local_art": value}))
        (media / "image.jpg").touch()
        self.assertEqual(nfo.local_art(media / "movie.mp4", {"local_art": "image.jpg"}), media / "image.jpg")

    def test_poster_decoding_preserves_small_images_and_rejects_invalid_content(self):
        for fmt in ("JPEG", "PNG", "BMP", "GIF"):
            source = self.root / f"poster.{fmt.lower()}"
            Image.new("RGB", (29, 43), (20, 165, 180)).save(source, format=fmt)
            with patch.object(native_stream, "extension", return_value=None):
                old_data, old_size = local_poster.read_jpeg(source, isolated=False)
            new_data, size = local_poster.read_jpeg(source, isolated=False)
            self.assertEqual(size, old_size)
            with Image.open(io.BytesIO(old_data)) as old, Image.open(io.BytesIO(new_data)) as new:
                self.assertEqual((new.format, new.size), ("JPEG", old.size))
                self.assertLessEqual(max(abs(a-b) for a, b in zip(old.getpixel((4, 4)), new.getpixel((4, 4)))), 3)
        self.assertTrue(self.spy.sidecar_poster.called)
        source.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            local_poster.read_jpeg(source, isolated=False)

    def test_a_timed_out_mount_is_not_read_again_just_to_check_a_companion(self):
        source = self.root / "cover.jpg"
        target = self.root / "covers" / "PCHX-702.jpg"
        Image.new("RGB", (26, 41), "navy").save(source)
        job = (dict(id=1, name="movie.mp4"), source, "PCHX-702", target)
        state = {"speed_mode": "low", "covers": 0}
        with patch("peach.media_io.bounded", side_effect=TimeoutError), patch.object(
                local_poster, "read_jpeg", return_value=(source.read_bytes(), (26, 41))) as image:
            result = processing._read_local_posters([job], state, update=Mock(), issue=Mock())
        self.assertEqual(result, {1})
        image.assert_not_called()
        self.assertFalse(target.exists())

    def test_an_official_cover_is_not_installed_from_a_companion_that_changed_during_read(self):
        source = self.root / "poster.jpg"
        target = self.root / "covers" / "ABC-123.jpg"
        Image.new("RGB", (320, 500), "red").save(source)
        state = {"speed_mode": "low", "covers": 0}
        job = (dict(id=1, name="movie.mp4"), source, "ABC-123", target)
        def changing(path, **_):
            data = path.read_bytes()
            Image.new("RGB", (300, 400), "blue").save(path)
            return data, (320, 500)
        errors = Mock()
        with patch.object(local_poster, "read_jpeg", side_effect=changing):
            failed = processing._read_local_posters([job], state, update=lambda **_: None, issue=errors)
        self.assertEqual(failed, {1})
        self.assertTrue(errors.called)
        self.assertFalse(target.exists())
        self.assertEqual(state["covers"], 0)

    def test_metadata_read_cannot_assign_the_old_movies_code_to_a_relocated_row(self):
        media = self.root / "Folder"
        media.mkdir()
        movie = media / "localfilm.mp4"
        movie.touch()
        doc = media / "localfilm.nfo"
        doc.write_text("<movie><num>ABC-123</num><title>Old</title></movie>", encoding="utf-8")
        db = fresh_ledger(self.root)
        with closing(sqlite3.connect(db)) as writer, writer:
            writer.execute("INSERT INTO asset(id,path,name,location,medium) VALUES(1,?,?,'local','video')",
                           (str(movie), movie.name))
        config = PeachConfig(self.root, self.root / "config.toml", present=True, locations={"local": (str(media),)})
        listing = Mock()
        listing.contains_video.return_value = True
        listing.sidecars.return_value = (doc, [])
        row = dict(id=1, path=str(movie), name=movie.name, location="local", code=None)
        def relocate(_path):
            result = nfo.read_nfo(doc)
            with closing(sqlite3.connect(db)) as writer, writer:
                writer.execute("UPDATE asset SET name='next.mp4',path=? WHERE id=1", (str(media / "next.mp4"),))
            return result
        state = {"identified": 0, "covers": 0}
        issue = Mock()
        with patch.object(processing, "read_nfo", side_effect=relocate):
            result = processing._read_local_metadata(config, db, row, self.root / "covers", listing,
                                                     state, Mock(), issue, [])
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT name,code FROM asset").fetchone(), ("next.mp4", None))
        self.assertIsNone(result)
        self.assertEqual(state["identified"], 0)
        self.assertTrue(issue.called)

    def test_redirected_evidence_directory_cannot_publish_the_source_or_assign_a_code(self):
        media = self.root / "Folder"
        media.mkdir()
        movie = media / "localfilm.mp4"
        movie.touch()
        doc = media / "localfilm.nfo"
        doc.write_text("<movie><num>ABC-123</num><title>Test</title></movie>", encoding="utf-8")
        db = fresh_ledger(self.root)
        with closing(sqlite3.connect(db)) as writer, writer:
            writer.execute("INSERT INTO asset(id,path,name,location,medium) VALUES(1,?,?,'local','video')",
                           (str(movie), movie.name))
        config = PeachConfig(self.root, self.root / "config.toml", present=True, locations={"local": (str(media),)})
        outside = self.root / "unrelated"
        outside.mkdir()
        config.directory("sources").mkdir(parents=True, exist_ok=True)
        link_directory(config.directory("sources") / "library-metadata", outside)
        listing = Mock()
        listing.contains_video.return_value = True
        listing.sidecars.return_value = (doc, [])
        issue = Mock()
        state = {"identified": 0, "covers": 0}
        row = dict(id=1, path=str(movie), name=movie.name, location="local", code=None)
        with patch.object(processing, "read_nfo", side_effect=nfo.read_nfo):
            result = processing._read_local_metadata(config, db, row, self.root / "covers", listing,
                                                     state, Mock(), issue, [])
        self.assertEqual(list(outside.iterdir()), [])
        self.assertIsNone(result)
        self.assertTrue(issue.called)
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT code FROM asset").fetchone(), (None,))


class SidecarPage(unittest.TestCase):
    @desktop_playback
    def test_a_title_without_a_confirmed_code_stays_in_review_and_its_picture_is_visible(self):
        from support.native_stream import playback_sample
        server, movie = playback_sample(self)
        movie.with_suffix(".nfo").write_text("<movie><title>留待核实</title></movie>", encoding="utf-8")
        Image.new("RGB", (390, 560), (14, 155, 125)).save(movie.with_suffix(".jpg"))
        server.visit("scan-nfo-uncoded", released=movie)
        with closing(sqlite3.connect(server.db)) as conn:
            self.assertEqual(conn.execute("SELECT id,catalog_title,code FROM asset").fetchall(), [(1, None, None)])
            self.assertFalse(conn.execute("SELECT 1 FROM review_decision WHERE status='approved' "
                                          "AND item_key='asset:1:title'").fetchone())
        [poster] = list(server.data.rglob("1_4.jpg"))
        with Image.open(poster) as image:
            self.assertEqual(image.size, (390, 560))
        self.assertTrue(any("留待核实" in file.read_text(encoding="utf-8-sig")
                            for file in server.data.rglob("*.csv")))

    @desktop_playback
    def test_local_art_and_manual_title_survive_a_second_real_collection(self):
        from tests.test_web_e2e import offline_attempts
        from support.native_stream import playback_sample
        import hashlib
        from peach.field_owners import owner_of

        server, movie = playback_sample(self, filename="PCHX-702.mp4")
        from peach import media_identity, settings_file
        config = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(server.data)})
        libraries, roots = media_identity.catalog(config)
        for library in libraries.values():
            library.update(policy="local")
        self.assertEqual(config.data_root, server.data)
        settings_file.write(media_identity.project(config, libraries, roots), force=True)
        companion = movie.with_suffix(".nfo")
        art = movie.parent / "art"
        art.mkdir()
        Image.new("RGB", (360, 540), (12, 143, 155)).save(art / "poster.jpg")
        Image.new("RGB", (300, 450), (250, 15, 33)).save(movie.with_suffix(".jpg"))
        for action, title in (("scan-nfo", "海岸记录 & 片段"), ("scan-nfo-repeat", "新资料中的片名")):
            payload = ('<?xml version="1.0" encoding="utf-16"?>'
                       f'<movie><num>PCHX-702</num><title>{title}</title><studio>Demo Studio</studio>'
                       '<actor><name>Mira Example</name></actor><genre>海岸</genre>'
                       '<art><poster>art/poster.jpg</poster></art></movie>').encode("utf-16")
            companion.write_bytes(payload)
            server.visit(action, released=movie)
            self.assertFalse(offline_attempts((server.root / 'serve.log').read_text('utf-8'), server.proxy))
            with closing(sqlite3.connect(server.db)) as check:
                self.assertEqual(check.execute("SELECT COUNT(*) FROM task_run WHERE task_key='code-samples'").fetchone()[0], 0)
            evidence = list(server.data.rglob(hashlib.sha256(payload).hexdigest() + ".nfo"))
            self.assertEqual(len(evidence), 1)
            self.assertEqual(evidence[0].read_bytes(), payload)
            posters = list(server.data.rglob("PCHX-702.jpg"))
            self.assertEqual(len(posters), 1)
            with Image.open(posters[0]) as poster:
                self.assertEqual(poster.size, (360, 540))
                self.assertLess(poster.getpixel((11, 15))[0], 24)
            with closing(sqlite3.connect(server.db)) as conn:
                [(identity, name, ownership)] = conn.execute("SELECT id,catalog_title,field_owners FROM asset").fetchall()
                self.assertEqual((identity, name), (1, "手工保留的标题"))
                self.assertTrue(owner_of(ownership, 'catalog_title').startswith('user:'))
                self.assertEqual(conn.execute(
                    "SELECT e.canonical_name FROM asset_entity a JOIN entity e ON e.id=a.entity_id "
                    "WHERE a.asset_id=1 AND e.kind='performer'").fetchall(), [("Mira Example",)])
                self.assertEqual(conn.execute(
                    "SELECT tag FROM asset_tag WHERE asset_id=1 AND tag NOT LIKE 'performer:%'").fetchall(),
                    [("海岸",)])
                self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())
            self.assertTrue(movie.is_file())
