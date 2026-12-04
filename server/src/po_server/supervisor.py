"""Supervises the single worker process (ADR-005): start, restart on crash, per-task timeout, cancellation.

Killing the whole worker process is the only reliable way to stop native PDF/OCR code that hangs, so a timeout
or a cancel of a running task stops the worker, closes the task and starts a fresh worker.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from datetime import UTC, datetime

from po_server import store
from po_server.db import connect
from po_server.settings import Settings

log = logging.getLogger("po_server.supervisor")


class Supervisor:
    def __init__(self, settings: Settings, check_s: float = 1.0):
        self.settings = settings
        self.check_s = check_s
        self.proc: subprocess.Popen | None = None
        self.restarts = 0
        self.broken: str | None = None  # set when the worker keeps dying; restarts stop until the server restarts
        self._recent: list[float] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- lifecycle -------------------------------------------------------------------------------------------

    def start(self) -> None:
        con = connect(self.settings.db_path)
        recovered = store.recover_running(con)
        if recovered:
            log.warning("recovered %d task(s) left running by a previous run", len(recovered))
        con.close()
        self._spawn()
        self._thread = threading.Thread(target=self._watch, name="po-supervisor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(10)
        self._kill()

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # -- internals -------------------------------------------------------------------------------------------

    def _spawn(self) -> None:
        env = {**_env_for(self.settings)}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen([sys.executable, "-m", "po_server.worker"], env=env, creationflags=flags)
        log.info("worker started, pid %s", self.proc.pid)

    def _kill(self) -> None:
        if self.proc is None:
            return
        kill_tree(self.proc)

    def _restart(self, why: str) -> None:
        import time

        self._kill()
        t = time.monotonic()
        self._recent = [x for x in self._recent if t - x < 60] + [t]
        if len(self._recent) > 5:
            self.broken = f"worker restarted {len(self._recent)} times in 60 s; last reason: {why}"
            log.error("not restarting worker: %s", self.broken)
            return
        log.warning("restarting worker: %s", why)
        self.restarts += 1
        self._spawn()

    def _watch(self) -> None:
        con = connect(self.settings.db_path)
        while not self._stop.wait(self.check_s):
            try:
                self.check(con)
            except Exception:
                log.exception("supervisor check failed")
        con.close()

    def check(self, con) -> None:
        running = con.execute("SELECT id, started_at, cancel_requested, worker_pid FROM processing_tasks "
                              "WHERE status = 'running'").fetchall()
        for t in running:
            if t["cancel_requested"]:
                self._kill()
                store.finish_task(con, t["id"], "cancelled", "cancelled by user")
                self._restart(f"task {t['id']} cancelled")
                return
            age = (datetime.now(UTC) - datetime.fromisoformat(t["started_at"])).total_seconds()
            if age > self.settings.task_timeout_s:
                self._kill()
                store.finish_task(con, t["id"], "failed", f"timed out after {self.settings.task_timeout_s:.0f} s")
                self._restart(f"task {t['id']} timed out")
                return
        if not self.alive and self.broken is None:
            code = self.proc.returncode if self.proc else None
            for t in running:  # there is only one worker, so any running task was its task
                store.finish_task(con, t["id"], "failed", f"worker exited with code {code}")
            self._restart(f"worker exited with code {code}")


def _env_for(settings: Settings) -> dict[str, str]:
    """The worker reads the same settings from the environment."""
    import os

    env = dict(os.environ)
    for k, v in settings.model_dump().items():
        if v is not None:
            env[f"PO_{k.upper()}"] = str(v)
    return env


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a process and its children. On Windows a venv's python.exe is a launcher that runs the real
    interpreter as a *child*, so killing only ``proc`` would leave the worker running."""
    if proc.poll() is None and sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(15)
    except subprocess.TimeoutExpired:
        log.error("worker %s did not exit after kill", proc.pid)

