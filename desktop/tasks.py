"""Background task foundation for Ma9ic Voice.

Runs a command in the background and reports its completion, without blocking
the voice pipeline. Tasks live in memory for the lifetime of the service and
are tracked by id:

* :meth:`run` spawns the command and returns a task id immediately.
* :meth:`status` polls the process and reports queued/running/completed/failed,
  capturing stdout/stderr on completion.
* :meth:`list` returns a snapshot of all tasks.
* :meth:`stop` terminates a running task.

The durable-task design (submit -> inspect -> cancel -> report completion) is
adapted from wombatoperator/omarchy-voice (MIT License), simplified here to a
local in-memory task manager using only the standard library: no task queue
server, no paid service, no model required. Every task is gated by the safety
policy before it starts.
"""

from __future__ import annotations

import shlex
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

from .policy import ConfirmationRequired, SafetyPolicy

QUEUED = "queued"
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
KILLED = "killed"

TERMINAL = {COMPLETED, FAILED, KILLED}


@dataclass
class BackgroundTask:
    id: str
    command: str
    status: str = QUEUED
    pid: Optional[int] = None
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    _proc: Optional[subprocess.Popen] = field(repr=False, default=None)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "command": self.command,
            "status": self.status,
            "pid": self.pid,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
        }


class BackgroundTaskManager:
    """Run background commands and report completion.

    Parameters
    ----------
    policy:
        SafetyPolicy used to gate every command before it starts.
    dry_run:
        If True, tasks are accepted but no process is spawned.
    """

    def __init__(self, policy: SafetyPolicy | None = None, dry_run: bool = False) -> None:
        self.policy = policy or SafetyPolicy()
        self.dry_run = dry_run
        self._tasks: dict[str, BackgroundTask] = {}
        self._lock = threading.Lock()
        self._reaper: Optional[threading.Thread] = None
        self._stop_reaper = threading.Event()

    # ------------------------------------------------------------------ #
    # Task lifecycle
    # ------------------------------------------------------------------ #
    def run(self, command: str, confirmed: bool = False) -> str:
        """Run ``command`` in the background. Requires confirmation.

        Returns the task id immediately; use :meth:`status` to poll.
        """
        self.policy.enforce_command(command, confirmed)
        task_id = uuid.uuid4().hex
        task = BackgroundTask(id=task_id, command=command)
        with self._lock:
            self._tasks[task_id] = task
        if not self.dry_run:
            self._spawn(task)
        else:
            task.status = RUNNING
            task.pid = -1
            task.started_at = time.monotonic()
        self._ensure_reaper()
        return task_id

    def _spawn(self, task: BackgroundTask) -> None:
        try:
            proc = subprocess.Popen(
                shlex.split(task.command),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except (OSError, ValueError) as exc:
            task.status = FAILED
            task.error = str(exc)
            task.finished_at = time.monotonic()
            return
        task.status = RUNNING
        task.pid = proc.pid
        task.started_at = time.monotonic()
        task._proc = proc

    def _ensure_reaper(self) -> None:
        if self._reaper is None or not self._reaper.is_alive():
            self._stop_reaper.clear()
            self._reaper = threading.Thread(target=self._reap_loop, name="ma9ic-tasks", daemon=True)
            self._reaper.start()

    def _reap_loop(self) -> None:
        while not self._stop_reaper.is_set():
            with self._lock:
                tasks = list(self._tasks.values())
            for task in tasks:
                if task.status in TERMINAL or task._proc is None:
                    continue
                exit_code = task._proc.poll()
                if exit_code is None:
                    continue
                # Process finished: capture remaining output.
                try:
                    out, err = task._proc.communicate(timeout=5.0)
                except subprocess.TimeoutExpired:
                    task._proc.kill()
                    out, err = task._proc.communicate()
                task.stdout = out or ""
                task.stderr = err or ""
                task.exit_code = exit_code
                task.finished_at = time.monotonic()
                task.status = COMPLETED if exit_code == 0 else FAILED
                task._proc = None
            self._stop_reaper.wait(0.5)

    def stop(self, task_id: str) -> bool:
        """Terminate a running task. Returns True if a task was stopped."""
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            return False
        proc = task._proc
        if proc is not None and task.status == RUNNING:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
            task.status = KILLED
            task.finished_at = time.monotonic()
            try:
                out, err = proc.communicate()
                task.stdout = out or ""
                task.stderr = err or ""
            except Exception:  # pragma: no cover - defensive
                pass
            return True
        return False

    # ------------------------------------------------------------------ #
    # Inspection
    # ------------------------------------------------------------------ #
    def status(self, task_id: str) -> Optional[dict]:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            return None
        return task.as_dict()

    def list(self) -> list[dict]:
        with self._lock:
            return [task.as_dict() for task in self._tasks.values()]

    def shutdown(self) -> None:
        """Stop the reaper thread; running tasks are left as-is."""
        self._stop_reaper.set()
        if self._reaper is not None and self._reaper.is_alive():
            self._reaper.join(timeout=3.0)
