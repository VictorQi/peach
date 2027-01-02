"""按原调度入口核对待办、关停和服务重启，不访问真实目录。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock, patch

from peach import job_recovery, native_stream, task_control
from peach.follow_scheduler import FollowUpdateScheduler
from peach.push_discovery import DiscoveryQueue
from peach.task_runs import TaskRunStore
from support.ledger import fresh_ledger
from support.native_stream import playback_module


class DiscoveryTests(TestCase):
    def exercise(self, module, root):
        events = []
        journal = root / "pending.json"
        sizes = iter([20, None, OSError(), 24, 24])

        def probe(location, path):
            size = next(sizes)
            if size is None:
                queue.submit(location, path, 3)
            if isinstance(size, OSError):
                raise size
            return size

        def ingest(*args):
            events.append(args)
            return True

        def build():
            return DiscoveryQueue(ingest, probe, debounce=1, settle=1, max_pending=1, journal=journal)

        with patch.object(native_stream, "extension", return_value=module):
            queue = build()
            self.assertTrue(queue.submit("local", "new.mp4", 0, move_from="old.mp4"))
            self.assertFalse(queue.submit("local", "extra.mp4", 0))
            self.assertEqual(queue.tick(1), 0)
            self.assertEqual(queue.tick(2), 0)
            self.assertEqual(queue.due_at(), 4)
            queue.flush()
            queue = build()
            self.assertEqual(queue.restore(100), 1)
            self.assertEqual([queue.tick(now) for now in range(100, 105)], [0, 0, 0, 1, 0])
            self.assertEqual(events, [("local", "new.mp4", "old.mp4")])
            queue.flush()
            self.assertEqual(build().restore(200), 0)
            self.assertFalse(journal.exists())
            return events, queue.counters

    def test_a_new_event_supersedes_a_probe_already_in_flight(self):
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            expected = self.exercise(None, Path(first))
            module = Mock(wraps=playback_module())
            self.assertEqual(self.exercise(module, Path(second)), expected)
            self.assertTrue(module.scheduler_due.called)
            self.assertTrue(module.scheduler_probe.called)

    def test_repeated_ticks_cannot_claim_the_same_pending_file(self):
        entered, release = Event(), Event()
        calls = []

        def probe(_location, _path):
            calls.append(1)
            if len(calls) == 2:
                entered.set()
                release.wait(5)
            return 20

        ingest = Mock(return_value=True)
        queue = DiscoveryQueue(ingest, probe, debounce=0, settle=1)
        queue.submit("local", "sample.mp4", 0)
        queue.tick(0)
        worker = Thread(target=queue.tick, args=(1,))
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(queue.tick(1), 0)
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        ingest.assert_called_once_with("local", "sample.mp4")


class RestartTests(TestCase):
    def exercise(self, module, root):
        db = fresh_ledger(root)
        store = TaskRunStore(db)
        with patch.object(native_stream, "extension", return_value=module):
            handlers = {}
            observed = []
            for state in ("succeeded", "failed", "cancelled", "cancel", "waiting"):
                key = "job-" + state
                run = store.start("probe", trigger="manual")
                job_recovery.save(db, key, key, {"step": state}, run_id=run.id, waiting=True)
                if state == "cancel":
                    task_control.request(store, run.id, "cancel")
                elif state != "waiting":
                    store.finish(run.id, state)
                handlers[key] = lambda body: observed.append(body["step"])
            self.assertEqual(job_recovery.resume(db, handlers), ["job-waiting"])
            self.assertEqual(observed, ["waiting"])
            self.assertEqual(job_recovery.resume(db, handlers), [])
            return [job_recovery.read(db, key)["status"] for key in handlers]

    def test_cancelled_or_already_finished_tasks_do_not_restart(self):
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            expected = self.exercise(None, Path(first))
            module = Mock(wraps=playback_module())
            self.assertEqual(self.exercise(module, Path(second)), expected)
            self.assertEqual(expected, ["complete", "failed", "cancelled", "cancelled", "complete"])
            self.assertTrue(module.scheduler_recovery.called)

    def test_stale_timer_is_ignored_after_stop(self):
        module = Mock(wraps=playback_module())
        check = Mock(return_value={"checked": 1, "results": [{"ok": True}]})
        with TemporaryDirectory() as root, patch.object(native_stream, "extension", return_value=module):
            scheduler = FollowUpdateScheduler(Path(root), check, available=True)
            scheduler.start()
            try:
                generation = scheduler._generation
                scheduler.start()
                scheduler._fire(generation)
                self.assertEqual(check.call_count, 1)
            finally:
                scheduler.stop()
            scheduler._fire(generation)
            self.assertEqual(check.call_count, 1)
            self.assertTrue(module.scheduler_fire.called)
