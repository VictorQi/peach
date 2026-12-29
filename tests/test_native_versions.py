"""以实际文件顺序对照分卷、版本、重复副本和可播放详情。"""
from contextlib import closing
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock,patch

from peach import catalog_rules as rules, catalog_versions as versions, native_stream, settings_file
from peach import web_catalog as catalog
from peach.web_state import WebContract
from support.conditions import windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import playback_module


def rows(names, code="DOC-345"):
    return [dict(id=i+1,name=name,code=code,location="local",path=f"D:/Library/{i}/{name}",
                 size=10500,duration=600,width=1920,height=1080,edition="censored") for i,name in enumerate(names)]


class Editions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module=playback_module()

    def compare(self,items):
        def read(engine):
            with patch.object(native_stream,"extension",return_value=engine):
                parts=versions if engine else rules
                groups=versions.partition_versions(items)
                return (groups,versions.foldable_versions(groups),versions.version_label_parts(groups),
                        parts.ordered_multipart_items(items),parts.names_without_shared_part_tail(items),
                        parts.duration_clusters(items),catalog._part_labels(items))
        expected=read(None)
        engine=Mock(wraps=self.module)
        actual=read(engine)
        self.assertEqual(actual,expected,items)
        engine.partition_versions.assert_called_once()
        engine.duration_clusters.assert_called()
        engine.ordered_parts.assert_called()
        self.assertEqual(sorted(row["id"] for group in actual[0] for row in group["items"]),
                         sorted(item["id"] for item in items))
        return actual

    def test_gaps_duplicates_bare_first_and_edition_tail_never_guess_a_part(self):
        for suffixes in [["-B","-A"],["-1","-2","-4"], ["-1","-1","-2"],["-a","-1"], ["","-2"],
                         ["","-b"],["-2-4K修复","-3-4K修复","-1-4K修复"],["-cd01","-cd02"],
                         ["-①故事","-②故事"],["-pt3","-pt2","-pt1"],["-1","-02","-2"],["",""]]:
            with self.subTest(names=suffixes):
                sample=rows(["DOC-345"+part+".mp4" for part in suffixes])
                self.compare(sample)
        group=rows(["DOC-345.mp4","DOC-345-2.mp4"])
        group[0]["duration"]=901
        self.assertEqual(self.compare(group)[3],[])
        group[0]["duration"]=900
        self.assertEqual(self.compare(group)[3],group)
        for names in [["-12","-9"], ["-gift",""],["-sp2","-sp",""],["-1","-sp",""],["-9","-09"],
                      ["【demo】(特典)",""],["-8","-①"],["-①","-③"],["-0","-01"]]:
            self.compare(rows(["FC2-PPV-765432"+part+".mp4" for part in names],"FC2-PPV-765432"))

    def test_same_work_copies_resolution_and_duration_evidence(self):
        main,second,first=rows(["DOC-345.mp4","DOC-345-2.mp4","DOC-345-1.mp4"])
        main["duration"]=1200
        sample=[main,second,first]
        groups,folded,labels,*_=self.compare(sample)
        self.assertTrue(folded)
        self.assertEqual([g["multipart"] for g in groups],[False,True])
        self.assertNotEqual(labels[0],labels[1])
        for ratio in [0,0.89,0.9,1.0,1.11]:
            sample=rows(["DOC-345.4K.mp4","DOC-345.1080p.mp4"])
            sample[0].update(width=3840,height=2160,duration=600*ratio)
            self.compare(sample)
        for suffix in ["4K","1080p","720p","480p","2160P","x4k","1440P","修复","美颜"]:
            sample=rows(["DOC-345."+suffix+".mp4","DOC-345.mkv"])
            sample[0].update(width=None,height=0)
            self.compare(sample)

    def test_generated_names_markers_and_group_invariants(self):
        rng=random.Random(927109)
        pieces=["a","h","B","-d","-part1","-fhd2","pt3","vol4","x3","-01","-9","-10","-0","-99",
                "-①","-⑳","_gift","【4K】","(特典)","", "-2-4K修复","-sp_1","_720p","-００","📀","A-b"]
        samples=["".join(rng.choices(pieces,k=rng.randint(1,5)))+rng.choice([".mp4",".mkv",".m4v",".x",".webm",""])
                 for _ in range(4096)]
        def markers(engine):
            with patch.object(native_stream,"extension",return_value=engine):
                parts=versions if engine else rules
                return [parts.part_marker(name) for name in samples]
        native=Mock(wraps=self.module)
        self.assertEqual(markers(None),markers(native))
        native.part_marker.assert_called()
        for _ in range(384):
            items=rows(["DOC-345"+rng.choice(pieces)+".mp4" for _ in range(rng.randint(1,7))])
            rng.shuffle(items)
            for item in items:
                item.update(duration=rng.choice([None,0,30,44,46,1300,1320,1480]),
                            height=rng.choice([None,0,1080,1440,2160]),edition=rng.choice(["censored","uncensored"]))
            self.compare(items)


def ledger(root):
    root.mkdir()
    session=WebContract(fresh_ledger(root),snapshot_root=root/"snapshots",candidate_root=root/"candidates",
                        avatar_root=root/"avatars",poster_root=root/"posters",logo_root=root/"logos",
                        cover_root=root/"covers",marks_root=root/"marks",follow_state_root=root/"state")
    with session.write_transaction() as db:
        files=rows(["DOC-345-B.mp4","DOC-345-A.mp4","DOC-345-4K.mp4","DOC-356.mp4",
                    "DOC-357.mp4","DOC-358.mp4","DOC-359.mp4","DOC-361.mp4"])
        files[2].update(width=3840,height=2160,duration=1200)
        for item in files[3:]:
            item["code"]=item["name"].removesuffix(".mp4")
        db.executemany("INSERT INTO asset(id,location,path,name,medium,studio,code,duration,size,width,height) "
                       "VALUES(:id,:location,:path,:name,'video','Demo Studio',:code,:duration,:size,:width,:height)",files)
        db.execute("UPDATE asset SET disposal='trash' WHERE id=6")
        db.execute("UPDATE asset SET disposal='vanished' WHERE id=7")
        db.execute("UPDATE asset SET feedback='dislike' WHERE id=8")
        db.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                   "VALUES(1,'performer','Mira','mira','now','now'),(2,'tag','Theme','theme','now','now')")
        db.executemany("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(?,1,'performer','test',1)",
                       [(i,) for i in range(1,9)])
        db.executemany("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(?,2,'tag','test',1)",
                       [(i,) for i in (1,2,3,4)])
    return session


class Details(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name).resolve()
        config=settings_file.load_config(environ={"PEACH_DATA_ROOT":str(root/"config")})
        self.enterContext(patch.object(settings_file,"active",return_value=config))
        self.before=ledger(root/"before")
        self.after=ledger(root/"after")

    def test_exact_detail_part_order_versions_related_and_deleted_media(self):
        def read(contract,engine):
            with patch.object(native_stream,"extension",return_value=engine):
                return (catalog.q_item(contract,1), catalog.q_parts(contract,{"id":1}),
                        catalog.q_editions(contract,{"id":1}),catalog.q_related(contract,1),
                        catalog.q_items(contract,{"sort":"name","dir":"asc"}),
                        catalog.q_item(contract,500),catalog.q_parts(contract,{"id":7}),
                        catalog.q_editions(contract,{"id":6}))
        expected=read(self.before,None)
        self.assertEqual(expected[0]["id"],1)
        self.assertNotIn("path",expected[0])
        self.assertEqual([row["id"] for row in expected[1]["items"]],[2,1])
        self.assertEqual(expected[2]["count"],2)
        self.assertEqual({row["id"] for row in expected[2]["items"]},{1,2,3})
        self.assertEqual([row["id"] for row in expected[3]["items"]],[4,5])
        self.assertEqual(expected[5],{"error":"not found"})
        native=Mock(wraps=playback_module())
        self.assertEqual(read(self.after,native),expected)
        native.asset_detail.assert_called()
        native.group_rows.assert_called()
        native.related_candidates.assert_called()
        native.rank_related.assert_called()
        with closing(sqlite3.connect(self.after.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
            self.assertEqual(db.execute("SELECT count(*) FROM asset").fetchone()[0],8)

    def test_recommendation_order_reason_scores_and_seed_match_independent_replay(self):
        from peach import related
        rng=random.Random(1671)
        def candidate(ident):
            entities={key:rng.sample(range(1,16),rng.randrange(4)) for key in related.KINDS}
            return {"id":ident,"entities":entities,"year":rng.choice([None,2005,2007,2015]),
                    "duration":rng.choice([None,0,102,500,600,1200]),"size":rng.choice([None,10,11,30])}
        engine=Mock(wraps=playback_module())
        for turn in range(84):
            source=candidate(1)
            pool=[candidate(i) for i in range(1,rng.randint(4,60))]
            options={"limit":rng.randrange(32),"seed":str(turn),"diversity":rng.choice([0.0,0.22,0.6])}
            with patch.object(native_stream,"extension",return_value=None):
                expected=related.rank_related(source,pool,**options)
            with patch.object(native_stream,"extension",return_value=engine):
                actual=related.rank_related(source,pool,**options)
            self.assertEqual(actual,expected,turn)
            self.assertTrue(all("why_codes" not in row for row in pool))
        engine.rank_related.assert_called()

    def test_link_summary_quality_goal_and_saved_sources_read_without_network(self):
        import json
        from peach import custom_metadata,web_contract,web_links,web_stats
        def run(session,engine):
            with session.write_transaction() as db:
                db.executemany("INSERT INTO entity_link(entity_id,link_kind,label,url,hostname,created_at,updated_at) "
                               "VALUES(1,?,?,?,?,'now','now')",[
                               ("official","Example","https://library.example.org/a","library.example.org"),
                               ("social","Page","https://page.example.org/b","page.example.org")])
            web_contract.w_quality_goal(session,{"id":1,"wanted":True,"reason":"Upgrade"})
            settings=session.db_path.parent / "custom-metadata.json"
            valid={"id":"custom-0000000000000001","name":"Example","enabled":True,"content_types":["censored"],
                   "endpoint":"https://metadata.example.org/item/{code}","fields":{"code":"data.id","title":"title"}}
            with patch.object(native_stream,"extension",return_value=engine):
                settings.write_text(json.dumps([valid,{**valid,"id":"other"}]),encoding="utf-8")
                sources=custom_metadata.load(settings.parent)
                self.assertEqual(len(sources),1)
                for data in [{},[valid]*13,[{**valid,"fields":{"code":"x.y["}}]]:
                    settings.write_text(json.dumps(data),encoding="utf-8")
                    with self.assertRaises(ValueError):
                        custom_metadata.load(settings.parent)
                goals=web_stats.q_quality_goals(session,{"q":"doc","limit":"1"})
                links=web_links.w_links(session)
                self.assertTrue(goals["items"][0].pop("updated_at"))
                return links,goals,sources
        expected=run(self.before,None)
        self.assertEqual(expected[0]["total"],2)
        self.assertEqual(expected[1]["total"],1)
        self.assertNotIn("path",expected[1]["items"][0])
        native=Mock(wraps=playback_module())
        self.assertEqual(run(self.after,native),expected)
        native.link_summary.assert_called()
        native.quality_goals.assert_called()
        native.saved_sources.assert_called()


class OriginalEditions(unittest.TestCase):
    @windows_ledger_roots
    def test_original_grid_opens_both_editions_and_switches_to_the_next_part(self):
        import subprocess
        from peach import media_imports
        from peach.ffmpeg import FFmpegResolver
        from support.conditions import missing_prerequisite
        from support.native_stream import media_server

        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        server = media_server(self,Path(scratch.name).resolve())
        ffmpeg = FFmpegResolver(server.root).ffmpeg()
        if ffmpeg is None:
            missing_prerequisite("分卷样片需要 FFmpeg")
        config = settings_file.PeachConfig(server.data,server.data / settings_file.SETTINGS_FILENAME,
            present=True,data_root_found=True,server=settings_file.ServerSettings(port=server.port))
        folder = server.root / "Fourth"
        folder.mkdir()
        settings_file.write(media_imports.prepare(config,str(folder))[0])
        sources = [("DOC-345-A","blue",1280,720,6),("DOC-345-B","green",1280,720,6),
                   ("DOC-345-1080p","red",1920,1080,12),("DOC-356","orange",640,360,6)]
        with closing(sqlite3.connect(server.db)) as db:
            for index,(name,color,width,height,duration) in enumerate(sources,1):
                path = folder / (name+".mp4")
                subprocess.run([str(ffmpeg.path),"-v","error","-nostdin","-f","lavfi","-i",
                                f"color=c={color}:s={width}x{height}:r=12:d={duration}",
                                "-c:v","libx264","-preset","ultrafast","-g","12","-threads","2",str(path)],
                               cwd=folder,check=True,timeout=30)
                db.execute("INSERT INTO asset(id,location,path,name,medium,code,size,studio,width,height,duration,has_audio)"
                           "VALUES(?,'local',?,?,'video',?,?,'Demo Studio',?,?,?,0)",
                           (index,str(path),path.name,name[:7],path.stat().st_size,width,height,duration))
            db.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                       "VALUES(1,'performer','Mira','mira','now','now')")
            db.executemany("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(?,1,'performer','test',1)",
                           [(index,) for index in range(1,5)])
            db.commit()
        server.visit("editions", released=folder / "DOC-345-B.mp4")
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM asset").fetchone()[0],4)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
