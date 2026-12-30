"""来源字段只使用临时目录和不可用的示例内容，不访问站点或浏览器登录。"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

from peach import native_stream, web_follow as view
from peach.follow_secrets import CredentialError
from peach.user_messages import UserValueError
from peach.web_contract import WebContract, dispatch_api_get, dispatch_api_post
from support.conditions import desktop_playback
from support.ledger import fresh_ledger
from support.native_stream import playback_module, playback_sample


NAME = "rule34xxx"
MARK = "TEMPORARY-NONFUNCTIONAL"


def inspect(app, provider=NAME):
    response = dispatch_api_get(app, "/api/follow/credentials", {})
    if MARK in json.dumps(response):
        raise AssertionError("private value in source description")
    return next(row for row in response["providers"] if row["provider"] == provider)


def apply_fields(app, fields, provider=NAME, **extra):
    response = dispatch_api_post(app, "/api/follow/credential", {"provider": provider, "values": fields, **extra})
    if MARK in json.dumps(response):
        raise AssertionError("private value in source receipt")
    return response


class SourceFields(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.spy = Mock(wraps=self.module)

    def compare(self, run):
        outcomes = []
        for engine in (None, self.spy):
            with tempfile.TemporaryDirectory() as name, patch.object(native_stream, "extension", return_value=engine):
                root = Path(name).resolve()
                shared = root / "shared"
                shared.mkdir()
                app = WebContract(
                    fresh_ledger(root),
                    cover_root=root / "covers",
                    candidate_root=root / "generated",
                    follow_secrets_root=root / "example",
                    follow_state_root=root / "state",
                    follow_shared_root=shared,
                    follow_sources_root=root / "sources",
                )
                app.followups.stop()
                try:
                    store = view._credential_store(app)
                    self.assertTrue(store.path_for(NAME).resolve().is_relative_to(root))
                    self.assertTrue(store.shared_path_for(NAME).resolve().is_relative_to(root))
                    with patch.object(view, "build_connector", side_effect=AssertionError("unexpected request")):
                        outcomes.append(run(app, store))
                finally:
                    app.stop_background_jobs()
        self.assertEqual(*outcomes)
        self.assertNotIn(MARK, repr(self.spy.mock_calls))
        self.assertTrue(self.spy.source_field_status.called)

    def test_partial_save_preserves_the_fields_at_each_location_and_never_copies_login_state(self):
        def scenario(app, store):
            initial = inspect(app)
            self.assertFalse(initial["present"])
            self.assertEqual(initial["missing"], ["user_id", "api_key"])
            complete = apply_fields(app, dict(user_id="owner-local", api_key=MARK))
            self.assertTrue(complete["synced"])
            shared = store.shared_path_for(NAME)
            shared.write_text(json.dumps(dict(user_id="owner-shared", api_key=MARK)), encoding="utf8")
            before = inspect(app)
            result = apply_fields(app, dict(user_id=" ", api_key="  " + MARK + "-2  "), revision=before["revision"])
            self.assertFalse(result["synced"])
            self.assertEqual(result["note_code"], "labels.webFollow.sharedAccountNote")
            self.assertEqual(result["saved"]["fields"], ["api_key", "user_id"])
            self.assertEqual(inspect(app)["missing"], [])
            self.assertEqual(
                json.loads(store.path_for(NAME).read_text("utf8")), dict(user_id="owner-local", api_key=MARK + "-2")
            )
            self.assertEqual(json.loads(shared.read_text("utf8")), dict(user_id="owner-shared", api_key=MARK))
            with self.assertRaises(UserValueError):
                apply_fields(app, dict(user_id="owner-different"))
            self.assertEqual(store.load(NAME).values["user_id"], "owner-local")
            self.assertFalse(apply_fields(app, {"cookie": MARK}, provider="fanbox")["synced"])
            self.assertFalse(store.shared_path_for("fanbox").exists())
            self.assertEqual(inspect(app, "fanbox")["local_fields"], ["cookie"])
            return result["saved"]

        self.compare(scenario)
        self.assertTrue(self.spy.source_field_edit.called)

    def test_shared_fields_stay_in_the_shared_directory_until_explicitly_filled(self):
        def scenario(app, store):
            shared = store.shared_path_for(NAME)
            shared.parent.mkdir(parents=True)
            shared.write_text(json.dumps(dict(user_id="owner", api_key=MARK)), encoding="utf8")
            before = inspect(app)
            self.assertEqual(before["local_fields"], [])
            apply_fields(app, dict(api_key=MARK + "-next"), revision=before["revision"])
            self.assertEqual(list(json.loads(store.path_for(NAME).read_text("utf8"))), ["api_key"])
            after = inspect(app)
            self.assertEqual(after["shared_fields"], ["user_id"])
            self.assertEqual(after["missing"], [])
            self.assertEqual(store.load(NAME).values["user_id"], "owner")
            return after["shared_fields"]

        self.compare(scenario)

    def test_invalid_values_cannot_convert_a_save_into_removal_or_cancel_an_unrelated_edit(self):
        def scenario(app, store):
            apply_fields(app, dict(user_id="owner", api_key=MARK))
            local = store.path_for(NAME)
            original = local.read_bytes()
            with patch.object(view, "cancel_source_browser_login") as stop:
                for raw in (True, False, None, {}, [], 0, 1, " ", ""):
                    with self.subTest(shape=type(raw).__name__), self.assertRaises(ValueError):
                        apply_fields(app, dict(api_key=raw))
                with self.assertRaises(ValueError):
                    apply_fields(app, dict(extra=MARK))
                stop.assert_not_called()
            self.assertEqual(local.read_bytes(), original)
            self.assertTrue(inspect(app)["present"])
            return True

        self.compare(scenario)

    def test_an_outdated_local_or_shared_version_never_clears_a_newer_choice(self):
        def scenario(app, store):
            apply_fields(app, dict(user_id="owner", api_key=MARK))
            key = inspect(app)["revision"]
            store.save(NAME, dict(user_id="local", api_key=MARK + "-new"))
            with self.assertRaises(UserValueError) as stale:
                apply_fields(app, {}, revision=key)
            self.assertEqual(stale.exception.status_code, 409)
            self.assertEqual(store.load(NAME).values["user_id"], "local")
            key = inspect(app)["revision"]
            store.shared_path_for(NAME).write_text(
                json.dumps(dict(user_id="shared", api_key=MARK + "-offline")), encoding="utf8"
            )
            with self.assertRaises(UserValueError):
                apply_fields(app, dict(user_id="stale"), revision=key)
            self.assertEqual(store.load(NAME).values["user_id"], "local")
            clear = apply_fields(app, {}, revision=inspect(app)["revision"])
            self.assertIsNone(store.load(NAME))
            self.assertTrue(clear["cleared"])
            self.assertEqual(clear["shared_cleared"], "removed")
            return clear["cleared"]

        self.compare(scenario)

    def test_a_new_copy_written_during_the_form_operation_survives(self):
        def scenario(app, store):
            apply_fields(app, dict(user_id="owner", api_key=MARK))
            local = store.path_for(NAME)
            shared = store.shared_path_for(NAME)
            for location in (local, shared):
                for number, change in enumerate(({}, {"api_key": MARK + "-changed"})):
                    before = inspect(app)["revision"]
                    update = json.dumps(dict(user_id="owner", api_key=MARK + "-incoming" + "-" * number))

                    def newer(*args, location=location, update=update):
                        location.write_text(update, encoding="utf-8")

                    other = local if location == shared else shared
                    untouched = other.read_bytes()
                    with (
                        patch.object(view, "cancel_source_browser_login", side_effect=newer),
                        self.assertRaises(UserValueError) as failed,
                    ):
                        apply_fields(app, change, revision=before)
                    self.assertEqual(failed.exception.status_code, 409)
                    self.assertEqual(location.read_text("utf8"), update)
                    self.assertEqual(other.read_bytes(), untouched)
            return inspect(app)["fields"]

        self.compare(scenario)

    def test_a_concurrent_shared_update_after_local_commit_is_preserved(self):
        def scenario(app, store):
            apply_fields(app, dict(user_id="owner", api_key=MARK))
            previous = inspect(app)["revision"]
            shared = store.shared_path_for(NAME)
            saved = store.save_if_unchanged
            newer = {"user_id": "different", "api_key": MARK + "-other"}

            def update(*args):
                result = saved(*args)
                shared.write_text(json.dumps(newer), encoding="utf8")
                return result

            with patch.object(view, "_credential_store", return_value=store), patch.object(
                store, "save_if_unchanged", side_effect=update
            ):
                receipt = apply_fields(app, {"api_key": MARK + "-local"}, revision=previous)
            self.assertEqual(json.loads(shared.read_text("utf8")), newer)
            self.assertEqual(store.load(NAME).values, dict(user_id="owner", api_key=MARK + "-local"))
            self.assertFalse(receipt["synced"])
            self.assertEqual(receipt["note_code"], "labels.webFollow.sharedChangedNote")
            return receipt["saved"]

        self.compare(scenario)

    def test_a_change_during_local_removal_leaves_the_new_shared_copy_in_place(self):
        def scenario(app, store):
            apply_fields(app, dict(user_id="owner", api_key=MARK))
            previous = inspect(app)["revision"]
            shared = store.shared_path_for(NAME)
            newer = {"user_id": "other", "api_key": MARK + "-other"}

            def online():
                shared.write_text(json.dumps(newer), encoding="utf8")
                return True

            with patch.object(view, "_credential_store", return_value=store), patch.object(
                store, "shared_online", side_effect=online
            ):
                receipt = apply_fields(app, {}, revision=previous)
            self.assertFalse(store.path_for(NAME).exists())
            self.assertTrue(shared.is_file())
            self.assertEqual(json.loads(shared.read_text("utf8")), newer)
            self.assertEqual(receipt["shared_cleared"], "changed")
            self.assertEqual(receipt["note_code"], "labels.webFollow.sharedReplacedNote")
            self.assertTrue(receipt["saved"]["present"])
            return receipt["saved"]

        self.compare(scenario)

    def test_only_one_of_two_edits_from_the_same_form_revision_commits(self):
        def scenario(app, store):
            apply_fields(app, dict(user_id="owner", api_key=MARK))
            start = inspect(app)["revision"]
            barrier = Barrier(2)

            def submit(index):
                barrier.wait(timeout=5)
                try:
                    apply_fields(app, dict(api_key=MARK + str(index)), revision=start)
                    return True
                except UserValueError as failed:
                    self.assertEqual(failed.status_code, 409)
                    return False

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(submit, [1, 2]))
            self.assertEqual(sorted(results), [False, True])
            self.assertEqual(
                json.loads(store.path_for(NAME).read_text("utf8")),
                json.loads(store.shared_path_for(NAME).read_text("utf8")),
            )
            return inspect(app)["missing"]

        self.compare(scenario)

    def test_invalid_saved_text_is_not_silently_replaced_by_a_partial_edit(self):
        def scenario(app, store):
            inspect(app)
            path = store.path_for(NAME)
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"{")
            with self.assertRaises(CredentialError):
                apply_fields(app, dict(user_id="owner"))
            self.assertEqual(path.read_bytes(), b"{")
            self.assertTrue(apply_fields(app, {})["cleared"])
            return path.exists()

        self.compare(scenario)


def local_source_images(data):
    from PIL import Image
    from peach import follow_assets

    for provider in follow_assets.SOURCE_ICON_URLS:
        path = follow_assets.cache_path(data / "generated" / follow_assets.ROOT_NAME, "icons", provider)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (48, 48), (92, 142, 121)).save(path, format="PNG")


class SettingsPage(unittest.TestCase):
    @desktop_playback
    def test_modify_only_one_field_cancel_clear_and_explicitly_confirm(self):
        from tests.test_web_e2e import offline_attempts

        server, _ = playback_sample(self, subtitles=False)
        local_source_images(server.data)
        server.visit("follow-fields")
        output = (server.root / "serve.log").read_text("utf8")
        self.assertNotIn("NONFUNCTIONAL-UI", output)
        self.assertFalse(offline_attempts(output, server.proxy))
