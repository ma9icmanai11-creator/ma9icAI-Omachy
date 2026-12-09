"""Tests for desktop/tasks.py — background tasks with completion reporting.

subprocess.Popen is mocked so no real command is executed.
"""

from __future__ import annotations

import time
import unittest
from unittest.mock import patch

from desktop.tasks import BackgroundTaskManager, COMPLETED, FAILED, KILLED, RUNNING
from desktop.policy import ConfirmationRequired, SafetyPolicy


class FakeProc:
    def __init__(self, pid, exit_code=None, stdout="", stderr=""):
        self.pid = pid
        self._exit_code = exit_code
        self._stdout = stdout
        self._stderr = stderr
        self.terminated = False
        self.killed = False

    def poll(self):
        return self._exit_code

    def set_exit_code(self, code):
        self._exit_code = code

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return self._exit_code

    def communicate(self, timeout=None):
        return self._stdout, self._stderr


class BackgroundTaskManagerTestCase(unittest.TestCase):
    def setUp(self):
        self.policy = SafetyPolicy()
        self._pids = iter(range(1000, 2000))

    def _make_manager(self):
        return BackgroundTaskManager(policy=self.policy)

    # ------------------------------------------------------------------ #
    # Policy gating
    # ------------------------------------------------------------------ #
    def test_run_requires_confirmation(self):
        m = self._make_manager()
        with self.assertRaises(ConfirmationRequired):
            m.run("echo hello")
        self.assertEqual(m.list(), [])

    def test_run_dry_run_spawns_no_process(self):
        m = BackgroundTaskManager(policy=self.policy, dry_run=True)
        task_id = m.run("echo hello", confirmed=True)
        st = m.status(task_id)
        self.assertEqual(st["status"], RUNNING)
        # dry_run uses a sentinel pid and spawns no real process.
        self.assertEqual(st["pid"], -1)

    # ------------------------------------------------------------------ #
    # Run -> status -> completion
    # ------------------------------------------------------------------ #
    def test_run_returns_task_and_reports_completion(self):
        m = self._make_manager()
        procs = []

        def fake_popen(cmd, **kwargs):
            proc = FakeProc(next(self._pids))  # starts running (no exit code yet)
            procs.append(proc)
            return proc

        with patch("desktop.tasks.subprocess.Popen", side_effect=fake_popen):
            task_id = m.run("echo hello", confirmed=True)

        # Immediately after submission the task is running.
        st = m.status(task_id)
        self.assertIsNotNone(st)
        self.assertEqual(st["status"], RUNNING)
        self.assertEqual(st["command"], "echo hello")

        # The process finishes; the reaper thread reports completion.
        procs[0].set_exit_code(0)
        procs[0]._stdout = "hello out\n"
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st = m.status(task_id)
            if st["status"] == COMPLETED:
                break
            time.sleep(0.05)

        self.assertEqual(st["status"], COMPLETED)
        self.assertEqual(st["exit_code"], 0)
        self.assertIn("hello out", st["stdout"])
        self.assertIsNotNone(st["pid"])
        self.assertIsNotNone(st["finished_at"])

    def test_failed_command_reports_failed(self):
        m = self._make_manager()
        procs = []

        def fake_popen(cmd, **kwargs):
            proc = FakeProc(next(self._pids))  # starts running
            procs.append(proc)
            return proc

        with patch("desktop.tasks.subprocess.Popen", side_effect=fake_popen):
            task_id = m.run("false", confirmed=True)

        procs[0].set_exit_code(1)
        procs[0]._stderr = "boom\n"
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if m.status(task_id)["status"] == FAILED:
                break
            time.sleep(0.05)

        self.assertEqual(m.status(task_id)["status"], FAILED)
        self.assertEqual(m.status(task_id)["exit_code"], 1)
        self.assertIn("boom", m.status(task_id)["stderr"])

    def test_popen_failure_records_failed(self):
        m = self._make_manager()

        def fake_popen(cmd, **kwargs):
            raise OSError("no such command")

        with patch("desktop.tasks.subprocess.Popen", side_effect=fake_popen):
            task_id = m.run("ghost", confirmed=True)

        self.assertEqual(m.status(task_id)["status"], FAILED)
        self.assertIsNotNone(m.status(task_id)["error"])

    def test_list_snapshot(self):
        m = self._make_manager()

        def fake_popen(cmd, **kwargs):
            return FakeProc(next(self._pids))

        with patch("desktop.tasks.subprocess.Popen", side_effect=fake_popen):
            id1 = m.run("one", confirmed=True)
            id2 = m.run("two", confirmed=True)

        tasks = m.list()
        ids = {t["id"] for t in tasks}
        self.assertIn(id1, ids)
        self.assertIn(id2, ids)
        self.assertEqual({t["command"] for t in tasks}, {"one", "two"})

    def test_stop_terminates_running_task(self):
        m = self._make_manager()
        proc = FakeProc(next(self._pids))

        def fake_popen(cmd, **kwargs):
            return proc

        with patch("desktop.tasks.subprocess.Popen", side_effect=fake_popen):
            task_id = m.run("sleep 30", confirmed=True)

        self.assertTrue(m.stop(task_id))
        self.assertTrue(proc.terminated)
        self.assertEqual(m.status(task_id)["status"], KILLED)

    def test_stop_unknown_task_returns_false(self):
        m = self._make_manager()
        self.assertFalse(m.stop("nonexistent-id"))


if __name__ == "__main__":
    unittest.main()
