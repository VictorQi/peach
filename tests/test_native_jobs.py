"""任务中心使用两份独立账本。暂停意图、进程确认和任务结算分别观察。"""
from contextlib import closing, contextmanager
import json
import sqlite3
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from peach import job_recovery, native_stream, task_control, task_runs, web_tasks
from peach.routes_api import task_run_control, task_run_detail
from peach.task_runs import TaskRunStore
from peach.web_state import WebContract
from support.conditions import windows_ledger_roots
from support.ledger import fresh_ledger
from support.native_stream import playback_module


def contract(root):
    root.mkdir()
    db = fresh_ledger(root)
    return WebContract(db, candidate_root=root / "generated", follow_state_root=root / "state", snapshot_root=root / "images")


class TaskContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = playback_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.before = contract(self.root / "before")
        self.after = contract(self.root / "after")

    def compare(self, run):
        with patch.object(native_stream, "extension", return_value=None):
            expected = run(self.before)
        native = Mock(wraps=self.module)
        with patch.object(native_stream, "extension", return_value=native):
            self.assertEqual(run(self.after), expected)
        return expected, native

    def test_recovery_sees_the_run_hidden_behind_a_full_page_of_followups(self):
        store = self.after.task_runs
        stale = store.start("old", trigger="startup", mutex_key="old")
        with store.database.write_transaction(notify=False) as db:
            db.executemany("INSERT INTO task_run(task_key,trigger,status,host,followup_key,parent_run_id,root_run_id) "
                           "VALUES('child','manual','pending',?,?,?,?)",
                           [(store.host, str(i), stale.id, stale.id) for i in range(501)])
        self.assertEqual(len(store.query(status="active", limit=1000)), 500)
        self.assertEqual(store.recover_interrupted(), [stale.id])
        self.assertEqual(store.recover_interrupted(), [])
        self.assertEqual(len(store.active_descendants(stale.id)), 501)
        self.assertIsNotNone(store.start("old", trigger="manual", mutex_key="old", conflict="raise"))

    def test_restart_keeps_the_matching_checkpoint_and_foreign_lease(self):
        def recover(c):
            store = c.task_runs
            db = store.database.db_path
            first = store.start("scan", trigger="manual", mutex_key="scan")
            other = TaskRunStore(db, host="remote").start("remote", trigger="manual")
            stale = store.start("left-over", trigger="cli")
            job_recovery.save(db, "scan", "same", {}, run_id=first.id)
            job_recovery.checkpoint(db, "scan", "same", {"done": 11})
            restarted = TaskRunStore(db)
            self.assertEqual(restarted.recover_interrupted(), [stale.id])
            self.assertEqual(restarted.get(first.id).status, "pending")
            self.assertEqual(restarted.get(other.id).status, "running")
            self.assertEqual(restarted.recover_interrupted(), [])
            token = job_recovery.current_run.set(first.id)
            try:
                resumed = restarted.start("scan", trigger="manual", mutex_key="scan", conflict="raise")
            finally:
                job_recovery.current_run.reset(token)
            return resumed.id, resumed.status, job_recovery.read(db, "scan")["checkpoint"], restarted.get(stale.id).status

        result, native = self.compare(recover)
        self.assertEqual(result, (1, "running", {"done": 11}, "interrupted"))
        self.assertTrue(native.task_recovery.called)
        self.assertTrue(native.task_transition.called)

    def test_result_poll_cannot_show_a_running_scan_and_its_terminal_version(self):
        store = self.after.task_runs
        database = store.database
        run = store.start("library-processing", trigger="manual")
        with closing(sqlite3.connect(database.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        open_read = database.read_connection
        finished = []

        @contextmanager
        def read():
            with open_read() as db:
                def trace(sql):
                    if sql.lstrip().upper().startswith("SELECT") and "library-processing" in sql and not finished:
                        finished.append(store.finish(run.id, "succeeded"))
                db.set_trace_callback(trace)
                yield db

        with patch.object(database, "read_connection", read):
            running, version = web_tasks._task_updates(self.after)
        self.assertEqual(finished, [True])
        self.assertEqual(([row["run_id"] for row in running], version), ([run.id], "0"))
        self.assertEqual(web_tasks._task_updates(self.after), ([], str(run.id)))

    def test_invalid_run_ids_are_not_sqlite_errors_or_control_file_writes(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(web_contract=self.after)))
        with patch.object(self.after.followups, "wake") as wake, patch.object(task_control, "atomic_write_text") as write:
            for run_id in (0, -1, 2**63, -(2**63) - 1):
                with self.subTest(run_id=run_id):
                    self.assertEqual(task_run_detail(request, run_id, {}).status_code, 404)
                    self.assertEqual(task_run_control(request, run_id, {"action": "pause"}, {}).status_code, 404)
            write.assert_not_called()
            wake.assert_not_called()

    def test_control_observation_and_cancellation_have_one_owner(self):
        def lifecycle(c):
            store = c.task_runs
            db = store.database.db_path
            root = task_control._root(db)
            run = store.start("parent", trigger="manual")
            child = store.enqueue_followups(run.id, [("child:1", "leaf", "A"), ("child:1", "leaf", "B")])
            self.assertEqual((child["duplicates"], len(child["queued"])), (1, 1))
            cid = child["queued"][0]
            states = []
            task_control.request(store, run.id, "pause")
            command = task_control.intent(db, run.id)
            task_control.request(store, run.id, "pause")
            self.assertEqual(task_control.intent(db, run.id), command)
            self.assertIsNone(store.claim_followup(["leaf"]))
            states.append(task_control.projection(store, store.get(cid))["state"])
            observed = root / f"{run.id}.observed.json"
            for version in ("stale", command["id"]):
                observed.write_text(json.dumps({"command": version, "state": "paused"}), encoding="utf-8")
                states.append(task_control.projection(store, run)["state"])
            task_control.request(store, run.id, "set_speed", mode="low")
            task_control.request(store, run.id, "resume")
            active = store.claim_followup(["leaf"])
            self.assertEqual(active.id, cid)
            self.assertIsNone(store.claim_followup(["leaf"]))
            self.assertEqual(task_control.projection(store, active)["speed_mode"], "low")
            task_control.request(store, cid, "cancel")
            task_control.request(store, run.id, "pause")
            task_control.request(store, run.id, "resume")
            states.append(task_control.projection(store, active)["state"])
            with self.assertRaises(ValueError):
                task_control.request(store, cid, "resume")
            self.assertTrue(store.finish(cid, "cancelled"))
            self.assertFalse(store.finish(cid, "succeeded"))
            self.assertTrue(store.finish(run.id, "succeeded"))
            self.assertFalse(store.progress(run.id, current=999, throttle=0))
            return states, store.get(cid).status, store.get(run.id).status, web_tasks._task_updates(c)

        result, native = self.compare(lifecycle)
        self.assertEqual(result, (["paused", "pausing", "paused", "cancelling"], "cancelled", "succeeded", ([], "0")))
        for name in ("task_intent", "task_projection", "task_command", "task_transition", "task_queue", "task_updates"):
            self.assertTrue(getattr(native, name).called, name)

    def test_command_sequences_keep_cancellation_above_newer_parent_events(self):
        rng = random.Random(49201)
        samples = [[{"id": str(i), "at": rng.randint(0, 12) + 2**60,
                     "action": rng.choice(("resume", "pause", "cancel"))} for i in range(3)] for _ in range(1024)]

        def choose(sample):
            return task_control._intent(0, (1, 2, 2, None), lambda name: sample[int(name.split(".")[0])])

        def replay(_):
            return [choose(sample) for sample in samples]

        result, native = self.compare(replay)
        self.assertEqual(native.task_intent.call_count, len(samples))
        for records, selected in zip(samples, result):
            self.assertEqual(selected, max(records, key=lambda row: (row["action"] == "cancel", row["at"])))

    def test_claim_queue_keeps_limits_order_and_cancellation_after_a_restart(self):
        def lifecycle(c):
            store = c.task_runs
            parent = store.start("parent", trigger="manual")
            proposals = [(f" clip-{i} ", "child" if i else "first", str(i)) for i in range(70)]
            summary = store.enqueue_followups(parent.id, [*proposals, ("clip-2", "child", ""), (" ", "child", "")])
            self.assertEqual(len(summary["queued"]), task_runs.MAX_FOLLOWUPS)
            self.assertEqual(summary["truncated"], 6)
            self.assertEqual(summary["duplicates"], 2)
            self.assertEqual(store.enqueue_followups(parent.id, proposals[:1])["duplicates"], 1)
            claimed = store.claim_followup(["first", "child"], first=["child"])
            self.assertEqual(claimed.id, 3)
            grandchild = store.enqueue_followups(claimed.id, [("next", "grandchild", "")])["queued"][0]
            self.assertEqual(store.enqueue_followups(grandchild, proposals)["depth_exceeded"], len(proposals))
            new = TaskRunStore(store.database.db_path)
            self.assertEqual(new.requeue_followups(), [claimed.id])
            self.assertEqual(new.requeue_followups(), [])
            task_control.request(new, claimed.id, "cancel")
            self.assertEqual(new.get(grandchild).status, "cancelled")
            self.assertEqual(new.get(claimed.id).status, "cancelled")
            self.assertEqual(new.claim_followup(["child"]).id, 4)
            with new.database.read_connection() as db:
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                return summary, list(map(tuple, db.execute(
                    "SELECT id,status,parent_run_id,root_run_id,followup_key,followup_depth FROM task_run ORDER BY id")))

        _, native = self.compare(lifecycle)
        self.assertTrue(native.task_queue.called)

    def test_stale_progress_cannot_replace_a_checkpoint_while_waiting_for_restart(self):
        store = self.after.task_runs
        run = store.start("scan", trigger="manual")
        self.assertTrue(store.progress(run.id, current=5, total=20))
        store.suspend(run.id)
        self.assertFalse(store.progress(run.id, current=19, throttle=0))
        self.assertFalse(store.heartbeat(run.id, throttle=0))
        saved = store.get(run.id)
        self.assertEqual((saved.status, saved.progress_current), ("pending", 5))
        self.assertTrue(store.finish(run.id, "cancelled"))

    def test_pending_cancel_failure_can_be_retried_without_resurrecting_work(self):
        store = self.after.task_runs
        parent = store.start("root", trigger="manual")
        child = store.enqueue_followups(parent.id, [("child", "leaf", "")])["queued"][0]
        with patch.object(store, "finish", side_effect=sqlite3.OperationalError("busy")), self.assertRaises(sqlite3.OperationalError):
            task_control.request(store, child, "cancel")
        self.assertEqual(task_control.intent(store.database.db_path, child)["action"], "cancel")
        task_control.request(store, child, "cancel")
        self.assertEqual(store.get(child).status, "cancelled")
        self.assertIsNone(store.claim_followup(["leaf"]))


    def test_finishing_between_history_and_active_reads_never_hides_a_task(self):
        c = self.after
        store = c.task_runs
        with closing(sqlite3.connect(store.database.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        run = store.start("scan", trigger="manual")
        history = web_tasks._recent_page

        def settle(*args):
            page = history(*args)
            self.assertTrue(store.finish(run.id, "succeeded"))
            return page

        with patch.object(web_tasks, "_recent_page", settle):
            before = web_tasks.q_tasks(c, {})
        after = web_tasks.q_tasks(c, {})
        for snapshot, section in [(before, "running"), (after, "finished")]:
            self.assertEqual([row["id"] for row in snapshot[section]], [run.id])
            self.assertEqual(len(snapshot["running"]) + len(snapshot["finished"]), 1)
        self.assertEqual((before["finished_total"], after["finished_total"]), (0, 1))

    def test_unrelated_database_constraint_is_not_a_mutex_conflict_or_duplicate(self):
        store = self.after.task_runs
        parent = store.start("parent", trigger="manual")
        with store.database.write_transaction(notify=False) as db:
            db.execute("CREATE TRIGGER refuse_sample BEFORE INSERT ON task_run WHEN NEW.task_key='bad' "
                       "BEGIN SELECT RAISE(ABORT,'sample failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            store.start("bad", trigger="manual", mutex_key="unused", conflict="raise")
        with self.assertRaises(sqlite3.IntegrityError):
            store.enqueue_followups(parent.id, [("one", "good", ""), ("two", "bad", "")])
        self.assertEqual(store.children(parent.id), [])
        self.assertIsNone(store.get(parent.id).root_run_id)

    def test_claim_and_continue_use_the_existing_ledger_and_only_one_lease(self):
        def run(c):
            store = c.task_runs
            parent = store.start("parent", trigger="manual", mutex_key="parent")
            self.assertIsNone(store.start("parent", trigger="scheduled", mutex_key="parent"))
            queue = store.enqueue_followups(parent.id, [("same", "child", "")])
            original = store.claim_followup(["child"])
            self.assertEqual(queue["queued"], [original.id])
            self.assertTrue(store.finish(original.id, "succeeded"))
            another = store.continue_followup(original)
            self.assertIsNotNone(another)
            self.assertIsNone(store.continue_followup(original))
            copied = store.claim_followup(["child"])
            self.assertEqual((copied.id, copied.parent_run_id, copied.followup_depth), (another, parent.id, 1))
            self.assertTrue(store.finish(copied.id, "succeeded"))
            self.assertTrue(store.finish(parent.id, "succeeded"))
            return [(r.id, r.status, r.followup_key, r.result_summary) for r in store.query()]

        _, native = self.compare(run)
        self.assertTrue(native.task_insert.called)
        self.assertTrue(native.task_claim.called)
        self.assertTrue(native.task_followup.called)

    def test_abandoned_worker_cannot_drop_the_checkpoint_when_it_yields(self):
        store = self.after.task_runs
        run = store.start("parent", trigger="manual")
        pending = store.enqueue_followups(run.id, [("batch:1", "child", "")])["queued"][0]
        original = store.claim_followup(["child"])
        handle = task_runs.TaskRunHandle(store, original.id)
        handle.checkpoint(completed=[1, 3])
        store.suspend(original.id, paused_for_update=False)
        self.assertEqual(store.claim_followup(["child"]).id, pending)
        restarted = TaskRunStore(store.database.db_path)
        self.assertEqual(task_runs.TaskRunHandle(restarted, pending).saved, {"completed": [1, 3]})

    def test_bounded_backoff_rejects_bad_attempts_and_honors_the_longer_delay(self):
        from peach import task_retry
        rng = random.Random(9871)
        cases = [(rng.choice([0., 1., 90., 2400.]), rng.randrange(7)) for _ in range(256)]

        def times(_):
            return [task_retry.retry_delay(task_retry.RetryableTaskError("errors.jobs.failed", after=delay), attempt)
                    for delay, attempt in cases]

        result, native = self.compare(times)
        for (delay, attempt), outgoing in zip(cases, result):
            self.assertEqual(outgoing, max(task_retry.RETRY_DELAYS[attempt], delay) if attempt < 3 else None)
        self.assertTrue(native.task_retry.called)
        for invalid in (-1, -4, 1.5, False):
            self.assertIsNone(task_retry.retry_delay(TimeoutError(), invalid))
        for delay in (float("nan"), float("inf"), -1):
            self.assertIsNone(task_retry.retry_delay(task_retry.RetryableTaskError("errors.jobs.failed", after=delay), 0))

    def test_background_work_windows_match_across_midnight(self):
        from datetime import datetime
        from peach import background_work
        windows = [{"start": "23:10", "end": "01:02"}, {"start": "02:00", "end": "08:00"}]

        def minutes(_):
            return [[background_work.window_open(w, now=datetime(2026, 1, 1, i // 60, i % 60))
                     for i in range(1440)] for w in windows]

        result, native = self.compare(minutes)
        self.assertEqual(list(map(sum, result)), [112, 360])
        self.assertEqual(native.task_window.call_count, 2880)
        for start in ("01:02", "0:3", "24:00", "02:60", "00:00:00", "１３:４０", [], 1):
            with self.assertRaises(ValueError):
                background_work.idle_preferences({"window": {"start": start, "end": "01:02"}})


class TaskCenterBrowser(unittest.TestCase):
    @windows_ledger_roots
    def test_pause_shutdown_and_resume_one_round_from_the_original_page(self):
        import threading
        from peach.jobs import BackgroundJob
        from support.native_stream import playback_sample

        server, movie = playback_sample(self)
        store = TaskRunStore(server.db)
        first = BackgroundJob("native-checkpoint", runs=store, task_key="feed-check")
        entered = threading.Event()

        def initial(job_id):
            first.checkpoint(job_id, completed_sources=[1], checked=1, total=3, added=1)
            entered.set()
            control = task_control.CURRENT.get()
            while not control.stopping.wait(.1):
                control.checkpoint()
            control.checkpoint()

        original = first.start(initial, recovery={"all": True}, initial={"checked": 0, "total": 3})
        run_id = original["run_id"]
        worker = first.thread
        try:
            self.assertTrue(entered.wait(10))
            server.visit("pause-job", run_id=run_id, released=movie)
            self.assertEqual(task_control.projection(store, store.get(run_id))["state"], "paused")
        finally:
            first.stop(timeout=10)
        self.assertFalse(worker.is_alive())
        restarted = TaskRunStore(server.db)
        self.assertEqual(restarted.get(run_id).status, "pending")
        self.assertEqual(restarted.recover_interrupted(), [])
        second = BackgroundJob("native-checkpoint", runs=restarted, task_key="feed-check")
        completed, observed = [], []

        def process(job_id):
            state = second.snapshot()
            observed.append((job_id, state["run_id"], state["checked"]))
            for source in (1, 2, 3):
                if source not in state["completed_sources"]:
                    completed.append(source)
            second.update(job_id, checked=3, status="complete")

        def resume(body):
            return second.start(process, restart=True, recovery=body, initial={"checked": 0, "total": 0})

        self.assertEqual(job_recovery.resume(server.db, {"feed-check": resume}), ["feed-check"])
        try:
            self.assertEqual(observed, [])
            server.visit("resume-job", run_id=run_id, released=movie)
            second.thread.join(10)
            self.assertFalse(second.thread.is_alive())
        finally:
            second.stop(timeout=10)
        self.assertEqual(completed, [2, 3])
        self.assertEqual(observed, [(original["job_id"], run_id, 1)])
        self.assertEqual(job_recovery.resume(server.db, {"feed-check": resume}), [])
        self.assertEqual([(r.id, r.status) for r in restarted.query(task_key="feed-check")], [(run_id, "succeeded")])
        self.assertNotIn((str(server.db.resolve()), run_id), task_control._LIVE)
