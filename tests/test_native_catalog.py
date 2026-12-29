"""原 SQLite 馆藏和页面契约。两份独立账本，空白图库、同键排序和后台新增都按真实查询回放。"""
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, settings_file, web_catalog as catalog
from peach.user_messages import UserValueError
from peach.web_state import WebContract
from support.conditions import windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import playback_module


def library(root, count=33):
    root.mkdir()
    db = fresh_ledger(root)
    session = WebContract(db, snapshot_root=root / "snapshots", candidate_root=root / "candidates",
                          avatar_root=root / "avatars", poster_root=root / "posters",
                          logo_root=root / "logos", cover_root=root / "covers",
                          marks_root=root / "marks", follow_state_root=root / "state")
    rows = []
    for i in range(1, count + 1):
        name = f"Episode {i % 5}" if i % 3 else f"演示故事 {i % 4}"
        rows.append((i, "online" if i % 8 == 0 else "local", f"example/{i}.mp4", name,
                     "image" if i % 11 == 0 else "video", ["jp","kr","cn",""][i%4],
                     [None, "2024", "2023-02-18", "unknown"][i%4], (i % 4) * 321,
                     i % 4 or None, i % 2, i % 5, None if i % 4 else 80, i % 3,
                     "trash" if i in (11,12) else "vanished" if i == 5 else None,
                     [None, catalog.PORTRAIT, "landscape"][i % 3],
                     None if i % 2 else "2025-01-03T07:05:04Z"))
    with session.write_transaction() as conn:
        conn.executemany("INSERT INTO asset(id,location,path,name,medium,region,release_date,size,duration,"
                         "play_count,last_played,rating,o_count,disposal,ctx_orient,first_seen) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        conn.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                     "VALUES(1,'performer','Mira Example','mira example','now','now')")
        conn.execute("INSERT INTO entity_alias(entity_id,alias,normalized_alias,source,confidence) "
                     "VALUES(1,'小米','小米','test',1)")
        conn.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) VALUES(1,1,'performer','test',1)")
        conn.execute("INSERT INTO asset_tag(asset_id,tag,source) VALUES(2,'Drama','manual')")
    return session


class CatalogContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = playback_module()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        config = settings_file.load_config(environ={"PEACH_DATA_ROOT": str(self.root / "config")})
        self.enterContext(patch.object(settings_file, "active", return_value=config))
        self.before, self.after = [library(self.root / kind) for kind in ("before", "after")]

    def compare(self, query, **options):
        with patch.object(native_stream, "extension", return_value=None):
            expected = catalog.q_items(self.before, dict(query), **options)
        with patch.object(native_stream, "extension", return_value=self.native), \
                patch.object(catalog, "_catalog_order", side_effect=AssertionError("legacy order")), \
                patch.object(catalog, "_catalog_keyword_filter", side_effect=AssertionError("legacy keyword")):
            actual = catalog.q_items(self.after, dict(query), **options)
        self.assertEqual(actual, expected, query)
        for item in actual.get("items", []):
            self.assertNotIn("path", item)
            self.assertNotIn("snapshot_path", item)
            if not options.get("assignment"):
                self.assertNotIn("file_path", item)
        return actual

    def test_each_sort_direction_nulls_ties_summary_and_bounded_lookahead(self):
        for sort in [*catalog.SORT_COLUMNS, "seed", "daily", "unknown", "name DESC; SELECT 2", ""]:
            for direction in ("asc", "desc"):
                self.compare(dict(sort=sort, dir=direction, limit="7", offset="2", seed="-301"))
        first = self.compare(dict(sort="name", count="0", limit="5", offset="-2"))
        self.assertIsNone(first["total"])
        self.assertTrue(first["has_more"])
        summary = self.compare({"summary_only":"1"})
        self.assertEqual(set(summary), {"total","bytes","work_total"})
        self.assertGreater(summary["total"], 20)
        self.assertFalse(self.compare({"offset":"600","count":"0"})["has_more"])

    def test_media_and_search_filters_match_for_long_and_short_queries_and_aliases(self):
        queries = [
            {"q":"小米"}, {"q":"Mira"}, {"q":"Episode 1"}, {"q":"演示故事"}, {"q":'a"b'},
            {"table_q":"Episode", "q_any":"1，2,1"}, {"q":"%"}, {"q":"' OR '1'='1"},
            {"state":"fresh"}, {"state_any":"played,later"}, {"state":"flagged"},
            {"translation_missing_any":"zh-CN,en"}, {"owner":"none"}, {"performer":"小米"},
            {"tag":"Drama"}, {"tag":"Drama,Other","tag_match":"any"},
            {"thumb":"1"}, {"region":"kr,none"}, {"year":"2024,none"}, {"loc":"local"},
            {"dur_min":"-2","dur_max":"2"}, {"exclude_vertical":"1"}, {"orient":"竖屏"},
            {"column_filters":json.dumps({"size":{"range":{"max":500}}})},
            {"state":"trash","thumb":"1","dur_min":"200","orient":"竖屏","jav":"1","year":"2023"},
        ]
        for query in queries:
            with self.subTest(query=query):
                result = self.compare({**query,"sort":"name"})
                if query.get("state") == "trash":
                    self.assertEqual({row["id"] for row in result["items"]}, {11,12})
                if query.get("q") == "小米":
                    self.assertEqual([row["id"] for row in result["items"]], [1])
        self.assertTrue(self.compare({"sort":"new"},assignment=True)["items"][0]["file_path"])
        self.assertTrue(all(row["location"]!="online" for row in self.compare({},playback_queue=True)["items"]))

    def test_seeded_pages_never_repeat_and_columns_never_change_count_semantics(self):
        self.assertTrue(hasattr(self.native, "CatalogPage"))
        rng = random.Random(6001)
        with patch.object(native_stream, "extension", return_value=self.native):
            for _ in range(384):
                column = rng.choice([*catalog.SORT_COLUMNS, "seed", "daily", "other"])
                direction = rng.choice(["ASC", "desc", "invalid"])
                day = int(catalog.time.strftime("%Y%m%d"))
                seed = str(rng.randint(-2**50, 2**50))
                limit, offset = rng.randint(-100, 350), rng.randint(-12, 200)
                plan = self.native.CatalogPage(column, direction, seed, day, limit, offset, False)
                self.assertEqual(plan.order, catalog._catalog_order(dict(sort=column,dir=direction,seed=seed)))
                self.assertEqual(plan.limit, max(1,min(200,limit)))
                self.assertEqual(plan.offset, max(0,offset))
                self.assertEqual(plan.fetch, plan.limit + 1)
            query = dict(sort="seed", seed="2345", count="0")
            combined = []
            for offset in range(0,40,4):
                page = catalog.q_items(self.after, {**query,"limit":4,"offset":offset})
                combined.extend(row["id"] for row in page["items"])
                if not page["has_more"]:
                    break
            whole = catalog.q_items(self.after, query)
        self.assertEqual(combined,[row["id"] for row in whole["items"]])
        self.assertEqual(len(combined),len(set(combined)))

    def test_invalid_columns_year_and_multi_select_return_the_same_message(self):
        def outcome(session,engine,query):
            with patch.object(native_stream,"extension",return_value=engine):
                try:
                    catalog.q_items(session,query)
                except UserValueError as error:
                    return error.code
                except ValueError:
                    return "bad input"
                self.fail(f"accepted invalid query {query}")
        for query in [{"year":"2024,0000"},{"year":"202x"},{"q_any":"x"*101},{"state_any":",，"},
                      {"performer_any":",".join(str(i) for i in range(51))},
                      {"scope_kind":"unsupported"},{"column_filters":"{"},{"dur_max":"abc"},
                      {"limit":"bad"},{"offset":"-1.2"},{"sort":"seed","seed":"invalid"}]:
            self.assertEqual(outcome(self.before,None,query),outcome(self.after,self.native,query))
        with closing(sqlite3.connect(self.after.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM asset").fetchone()[0],33)

    def test_commit_between_page_and_totals_is_visible_only_on_the_next_read(self):
        session = self.after
        with closing(sqlite3.connect(session.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        totals = catalog._catalog_totals

        def commit_then_count(*args):
            with session.write_transaction() as writer:
                writer.execute("INSERT INTO asset(location,path,name,medium,size) "
                               "VALUES('local','example/new.mp4','After page','video',777)")
            return totals(*args)

        with patch.object(native_stream, "extension", return_value=self.native):
            with patch.object(catalog, "_catalog_totals", side_effect=commit_then_count):
                first = catalog.q_items(session, {"sort":"name", "dir":"asc"})
            second = catalog.q_items(session, {"sort":"name", "dir":"asc"})
        self.assertEqual(first["total"], len(first["items"]))
        self.assertEqual(second["total"], len(second["items"]))
        self.assertEqual(second["total"], first["total"] + 1)
        self.assertEqual(second["bytes"], first["bytes"] + 777)
        self.assertEqual(second["items"][0]["name"], "After page")

    def test_nested_catalog_reads_share_a_snapshot_and_release_it_after_an_error(self):
        with self.assertRaisesRegex(ValueError, "invalid catalog scope"):
            with self.after.catalog_snapshot() as first:
                with self.after.catalog_snapshot() as nested, self.before.read_connection() as other:
                    self.assertIs(first, nested)
                    self.assertIsNot(first, other)
                    self.assertTrue(first.in_transaction)
                    catalog.q_items(self.after, {"scope_kind":"invalid"})
        with self.assertRaises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")
        with self.after.read_connection() as fresh:
            self.assertFalse(fresh.in_transaction)

    def test_root_and_folder_scope_keeps_ownership_and_exact_component_boundaries(self):
        from peach import media_folders, media_libraries, web_folders
        from peach.settings_file import PeachConfig

        config = PeachConfig(self.root, self.root / "config.toml", present=True,
                             locations={"local": (r"R:\Films", r"S:\Films", r"R:\Films\副库"),
                                        "115": (r"\\server\video",)},
                             library_names={r"R:\Films":"电影", r"S:\Films":"电影",
                                            r"R:\Films\副库":"短片",r"\\server\video":"云"})
        paths = [("local", r"R:\Films\电影100%_a\x.mp4"),("local", "r:/films/电影100%_a/y.mp4"),
                 ("local", r"R:\Films\电影100%_a\sub\z.mp4"),("local", r"R:\Films\电影100%_abc\a.mp4"),
                 ("local", r"R:\Films2\outside.mp4"),("local", r"S:\Films\B\s.mp4"),
                 ("115", r"\\server\video\A\1.mp4"),("115", r"\\server\video-mine\2.mp4"),
                 ("local",r"R:\Films\副库\精选\1.mp4"), ("local", "R:\\Films\\副库\\精选\\"),
                 ("115", r"R:\Films\wrong.mp4"),("local", r"R:\Films\X\img.png")]
        for contract in (self.before,self.after):
            with contract.write_transaction() as db:
                db.executemany("INSERT INTO asset(id,location,path,medium,name) VALUES (?,?,?,?,?)",
                               [(50+i,loc,path,"image" if i==11 else "video",f"Doc {i}")
                                for i,(loc,path) in enumerate(paths)])
        parent = media_folders.folder_id("local",r"R:\Films\电影100%_a")
        def read(contract, module):
            with patch.object(settings_file, "active", return_value=config), \
                    patch.object(native_stream, "extension", return_value=module):
                libraries = media_libraries.libraries(config)
                pages = [web_folders.q_folders(contract,args) for args in (
                    {}, {"folder":parent}, {"q":"电影"}, {"loc":"115"},
                    {"library":libraries[0]["id"]},{"library":"missing"})]
                ids = [[item["id"] for item in catalog.q_items(contract,{**args,"sort":"name","dir":"asc"})["items"]]
                       for args in ({"folder":parent}, {"folder":parent,"folder_recursive":"0"},
                                    {"library":"missing"}, {"folder":parent,"loc":"115"},
                                    {"folder":"missing"},{"library":libraries[0]["id"]})]
                return libraries,pages,ids
        expected = read(self.before,None)
        self.assertEqual(expected[2][:5],[[50,51,52],[50,51],[],[],[]])
        self.assertEqual(expected[1][1]["selected"]["files"],3)
        self.assertTrue(hasattr(self.native,"folder_index"))
        with patch.object(media_folders,"within",side_effect=AssertionError("legacy traversal")):
            result = read(self.after,self.native)
        self.assertEqual(expected,result)

    def test_generated_directory_predicates_are_literal_and_bound(self):
        from peach import media_folders
        rng = random.Random(1419)
        self.assertTrue(hasattr(self.native,"folder_scope"))
        for _ in range(1024):
            parent = "R:\\Movies\\" + "".join(rng.choices("x' %_\\汉🙂1/02",k=rng.randint(1,40)))
            recursive = rng.choice([True,False])
            with patch.object(native_stream, "extension", return_value=None):
                expected = media_folders.path_predicate("local",parent,recursive)
            with patch.object(native_stream,"extension",return_value=self.native):
                self.assertEqual(media_folders.path_predicate("local",parent,recursive),expected)
            self.assertNotIn(parent,expected[0])

    def test_suggestions_resolve_aliases_words_counts_and_duplicate_copies_like_original(self):
        from peach import web_entity
        for session in (self.before,self.after):
            with session.write_transaction() as db:
                db.execute("UPDATE asset SET code='DOC-144',catalog_title='Summer Demo' WHERE id IN(1,2)")
                db.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) "
                           "VALUES(2,1,'performer','test',1)")
        def run(session,engine):
            with patch.object(native_stream,"extension",return_value=engine):
                return [web_entity.q_suggest(session,term,limit,kind)
                        for term in ["Mi","小米","144","DOC","Sum","Episode","Ep","例","%","'"," "]
                        for kind,limit in [((),5),(("asset",),1),(("performer","creator"),32)]]
        expected=run(self.before,None)
        engine=Mock(wraps=self.native)
        with patch.object(web_entity,"_suggest_asset_rows",side_effect=AssertionError("legacy suggestions")):
            actual=run(self.after,engine)
        engine.suggest.assert_called()
        self.assertEqual(expected,actual)
        self.assertEqual(actual[3]["groups"][0]["items"][0]["matched"],"小米")
        self.assertEqual(actual[10]["groups"][0]["total"],1)

    def test_facets_options_people_date_and_tops_select_the_same_scope_as_grid(self):
        def run(session,engine):
            with patch.object(native_stream,"extension",return_value=engine):
                global_sets = [catalog.q_facets(session,**args) for args in (
                    {},{"state":"fresh"},{"state":"flagged"},{"filters":{"year":"2024","loc":"local"}},
                    {"filters":{"library":"missing"}},{"scope_kind":"performer","scope_name":"小米"},
                    {"filters":{"tag":"Drama"}},{"asset_id":1},{"jav":True},{"filters":{"q":"故事"}})]
                options = [catalog.q_facets(session,column=kind,column_query=word,column_offset=offset,column_limit=2)
                           for kind in ["people","tags",*catalog.CATALOG_DATE_COLUMNS,*catalog.SCALAR_COLUMN_EXPRESSIONS]
                           for word,offset in [("",0),("小米",0),("",2)]]
                tops = [catalog.q_tops(session,n=1,seed="seed",state=state,page=page)
                        for state in ["","fresh","flagged","later"] for page in range(2)]
                return global_sets,options,tops
        engine=Mock(wraps=self.native)
        self.assertEqual(run(self.before,None),run(self.after,engine))
        engine.facet_groups.assert_called()
        engine.facet_column.assert_called()
        engine.catalog_tops.assert_called()

    def test_history_recommendations_and_saved_playback_queue_keep_order_and_local_scope(self):
        from peach import web_search,web_stats,web_library_shortcuts as shortcuts
        def read(session,engine):
            with patch.object(native_stream,"extension",return_value=engine):
                with session.write_transaction() as db:
                    db.executemany("INSERT INTO search_history(query,used_count,last_used_at) VALUES(?,1,?)",
                                   [(f"term {i:02}", str(i%5)) for i in range(60)])
                    data = {shortcuts.KEY:{"filters":[{"id":"saved", "name":"Latest",
                            "href":"/unseen?sort=name&dir=asc&thumb=0"},{"id":"x","name":"bad","href":"https://example.invalid"}]}}
                    db.execute("UPDATE profile SET settings_json=? WHERE id='local-default'", (json.dumps(data),))
                history=[web_stats.q_search_history(session,n) for n in (-1,10,70)]
                suggestions=web_search._words([{"code":" ABC ", "performers":["Mira"],"creator":"ABC"}],
                    [{"performer_refs":[{"name":"A"},{"name":"Mira"},{"name":"Mina"}]}])
                return (history,suggestions,shortcuts.q_library_shortcuts(session),
                        shortcuts.q_filter_queue(session,{"id":"saved"}))
        expected=read(self.before,None)
        self.assertEqual([len(x["items"]) for x in expected[0]],[1,10,50])
        self.assertEqual(expected[1],["ABC","Mira","Mina"])
        self.assertEqual(len(expected[2]["filters"]),1)
        self.assertTrue(expected[3]["items"])
        self.assertTrue(all(row["location"]!="online" for row in expected[3]["items"]))
        engine=Mock(wraps=self.native)
        self.assertEqual(read(self.after,engine),expected)
        engine.recent_searches.assert_called()
        engine.recommend_words.assert_called()
        engine.shortcut_filters.assert_called()

    def test_registered_libraries_keep_stable_keys_and_never_expose_physical_root_paths(self):
        from peach import media_libraries,routes_api
        from peach.settings_file import PeachConfig

        config = PeachConfig(self.root,self.root / "config.toml",present=True,
                             locations={"local":(r"R:\a",r"S:\a",r"P:\c"),"115":(r"Z:\b",)},
                             library_names={r"R:\a":"Mix",r"S:\a":"Mix",r"Z:\b":"Mix",r"P:\c":"Other"})
        def read(engine):
            with patch.object(settings_file,"active",return_value=config), \
                    patch.object(native_stream,"extension",return_value=engine):
                return media_libraries.libraries(config),routes_api.media_library_list(None,{})
        expected = read(None)
        engine=Mock(wraps=self.native)
        actual = read(engine)
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual[1]["libraries"]),2)
        self.assertEqual(sorted(x["folders"] for x in actual[1]["libraries"]),[1,3])
        for entry in actual[1]["libraries"]:
            self.assertTrue(all(set(root)=={"location","root_id"} for root in entry["roots"]))
        engine.library_groups.assert_called()
        engine.library_index.assert_called()


class OriginalCatalog(unittest.TestCase):
    @windows_ledger_roots
    def test_sort_scroll_find_alias_and_reopen_preserves_distinct_files(self):
        from datetime import date, timedelta
        from support.native_stream import playback_sample

        server, movie = playback_sample(self)
        with closing(sqlite3.connect(server.db)) as db:
            db.execute("UPDATE asset SET first_seen='2025-01-01T00:00:00Z' WHERE id=1")
            rows = []
            for number in range(2,132):
                filename = f"Sample Movie {number:03}.mp4"
                # 原网格停留时会预览鼠标下的任一条目，所有合成文件都要可读。
                (movie.parent / filename).hardlink_to(movie)
                stamp = date(2025,1,1) + timedelta(days=number - 1)
                rows.append((number,str(movie.parent / filename),filename,f"{stamp}T00:00:00Z"))
            db.executemany("INSERT INTO asset(id,location,path,name,medium,first_seen,duration,width,height,size) "
                           "VALUES(?,'local',?,?,'video',?,120,640,360,900000)",rows)
            db.execute("INSERT INTO entity(id,kind,canonical_name,normalized_name,created_at,updated_at) "
                       "VALUES(1,'performer','Mira Example','mira example','now','now')")
            db.execute("INSERT INTO entity_alias(entity_id,alias,normalized_alias,source,confidence) "
                       "VALUES(1,'小米','小米','test',1)")
            db.execute("INSERT INTO asset_entity(asset_id,entity_id,role,source,confidence) "
                       "VALUES(1,1,'performer','test',1)")
            db.commit()
        server.visit("catalog", released=movie)
        with closing(sqlite3.connect(server.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM asset").fetchone()[0],131)
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
