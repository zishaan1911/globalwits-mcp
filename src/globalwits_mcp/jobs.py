"""In-process background job registry for long-running GTIS6.0 work (reports, interactive login).

MCP clients time out requests after ~60s, while a multi-country Playwright run can take many
minutes. Tools therefore start a job, return its id at once, and callers poll `snapshot()`.

All portal-touching jobs share one lock, so two runs never drive the GlobalWits session at the
same time (parallel browsers on one account are the quickest way to trip code=50020 rate limits).
The lock also holds across processes (the MCP server in Antigravity and the web/scheduler service),
through an OS file lock on .state/portal.lock. A report asked for by email goes first: a long run
pauses between two requests, lets it finish, and then continues.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
import contextlib
from contextvars import ContextVar
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import time
from typing import Any
import uuid

ProgressFn = Callable[[str], None]
JobFn = Callable[[ProgressFn], Awaitable[dict[str, Any]]]

MAX_LOG_LINES = 200
MAX_FINISHED_JOBS = 25
ACTIVE_STATUSES = ("queued", "running")

_JOBS: dict[str, dict[str, Any]] = {}
_TASKS: dict[str, asyncio.Task[Any]] = {}
_PORTAL_LOCK: asyncio.Lock | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _portal_lock() -> asyncio.Lock:
    # Created lazily so it binds to the server's running event loop.
    global _PORTAL_LOCK
    if _PORTAL_LOCK is None:
        _PORTAL_LOCK = asyncio.Lock()
    return _PORTAL_LOCK


def _try_lock_file(fd: int) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_file(fd: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


# An urgent run refreshes its note while it waits, so one left behind by a crash is soon ignored.
URGENT_NOTE_MAX_AGE_S = 30.0


class _Turn:
    """This task's hold on the portal."""

    def __init__(self, fd: int, state_dir: Path, progress: ProgressFn | None, poll_s: float, urgent: bool) -> None:
        self.fd = fd
        self.state_dir = state_dir
        self.progress = progress
        self.poll_s = poll_s
        self.urgent = urgent

    def someone_urgent_waits(self) -> bool:
        for note in self.state_dir.glob("portal.urgent-*"):
            with contextlib.suppress(OSError):  # removed in the meantime
                if time.time() - note.stat().st_mtime < URGENT_NOTE_MAX_AGE_S:
                    return True
        return False

    async def acquire(self) -> None:
        while not _try_lock_file(self.fd):
            await asyncio.sleep(self.poll_s)


_TURN: ContextVar[_Turn | None] = ContextVar("portal_turn", default=None)
_URGENT: ContextVar[bool] = ContextVar("portal_urgent", default=False)


@contextlib.contextmanager
def urgent() -> Iterator[None]:
    """Portal runs started inside this block go before long runs that are already under way."""
    token = _URGENT.set(True)
    try:
        yield
    finally:
        _URGENT.reset(token)


@contextlib.asynccontextmanager
async def portal_file_lock(progress: ProgressFn | None = None, poll_s: float = 3.0) -> AsyncIterator[None]:
    """Hold .state/portal.lock while driving the portal, waiting for another process if needed.

    Does nothing when this task already holds it. The OS releases the lock if the holding process
    dies, so a crash never leaves it stuck.
    """
    from globalwits_mcp.config import get_settings

    if _TURN.get() is not None:
        yield
        return
    state_dir: Path = get_settings().state_dir
    fd = os.open(state_dir / "portal.lock", os.O_RDWR | os.O_CREAT, 0o600)
    turn = _Turn(fd, state_dir, progress, poll_s, _URGENT.get())
    try:
        if not _try_lock_file(fd):
            if progress:
                progress("Waiting for a GlobalWits run in another window or the scheduler to finish...")
            if turn.urgent:
                note = state_dir / f"portal.urgent-{uuid.uuid4().hex}"
                try:
                    while True:
                        note.touch()
                        if _try_lock_file(fd):
                            break
                        await asyncio.sleep(poll_s)
                finally:
                    note.unlink(missing_ok=True)
            else:
                await turn.acquire()
        token = _TURN.set(turn)
        try:
            yield
        finally:
            _TURN.reset(token)
            _unlock_file(fd)
    finally:
        os.close(fd)


async def give_way() -> None:
    """Between two portal requests: let a waiting email request go first, then take the portal back."""
    turn = _TURN.get()
    if turn is None or turn.urgent or not turn.someone_urgent_waits():
        return
    if turn.progress:
        turn.progress("Paused: an email request goes first")
    _unlock_file(turn.fd)
    while turn.someone_urgent_waits():
        await asyncio.sleep(turn.poll_s)
    await turn.acquire()
    if turn.progress:
        turn.progress("Email request done, continuing")


def _prune_finished() -> None:
    finished = [j for j in _JOBS.values() if j["status"] not in ACTIVE_STATUSES]
    finished.sort(key=lambda j: j.get("finished_at") or j["created_at"])
    for job in finished[: max(0, len(finished) - MAX_FINISHED_JOBS)]:
        _JOBS.pop(job["job_id"], None)


def start_job(kind: str, label: str, fn: JobFn, *, uses_portal: bool = True) -> dict[str, Any]:
    """Schedule `fn` in the background and return the new job's snapshot immediately."""
    _prune_finished()
    job_id = uuid.uuid4().hex[:12]
    job: dict[str, Any] = {
        "job_id": job_id,
        "kind": kind,
        "label": label,
        "status": "queued",
        "progress": "Queued",
        "log": [],
        "created_at": _now(),
        "started_at": None,
        "finished_at": None,
        "result": None,
        "error": None,
        "error_code": None,
        "action_required": None,
    }
    _JOBS[job_id] = job

    def progress(msg: str) -> None:
        job["progress"] = msg
        job["log"].append({"at": _now(), "msg": msg})
        if len(job["log"]) > MAX_LOG_LINES:
            del job["log"][: len(job["log"]) - MAX_LOG_LINES]

    async def runner() -> None:
        try:
            if uses_portal:
                lock = _portal_lock()
                if lock.locked():
                    progress("Waiting for the previous GlobalWits job to finish...")
                async with lock, portal_file_lock(progress):
                    await _execute()
            else:
                await _execute()
        except asyncio.CancelledError:
            job["status"] = "cancelled"
            job["error"] = "Cancelled by user."
            progress("Cancelled")
        except Exception as exc:  # surface any failure to the poller rather than losing it
            job["status"] = "failed"
            job["error"] = f"{type(exc).__name__}: {exc}"
            progress(f"Failed: {exc}")
        finally:
            job["finished_at"] = _now()
            _TASKS.pop(job_id, None)

    async def _execute() -> None:
        job["status"] = "running"
        job["started_at"] = _now()
        progress(f"Started: {label}")
        result = await fn(progress)
        job["result"] = result
        if isinstance(result, dict) and result.get("ok") is False:
            job["status"] = "failed"
            job["error"] = result.get("message") or result.get("error_code") or "Job failed"
            job["error_code"] = result.get("error_code")
            job["action_required"] = result.get("action_required")
            progress(f"Failed: {job['error']}")
        else:
            job["status"] = "completed"
            progress("Completed")

    _TASKS[job_id] = asyncio.create_task(runner())
    return snapshot(job_id, include_log=False)


def snapshot(job_id: str, include_log: bool = True, log_since: int = 0) -> dict[str, Any]:
    job = _JOBS.get(job_id)
    if not job:
        return {"ok": False, "error_code": "JOB_NOT_FOUND", "message": f"Unknown job_id: {job_id}"}
    out = {k: v for k, v in job.items() if k != "log"}
    out["log_size"] = len(job["log"])
    if include_log:
        out["log"] = job["log"][max(0, log_since):]
    return {"ok": True, **out}


def list_jobs(active_only: bool = False) -> list[dict[str, Any]]:
    jobs = sorted(_JOBS.values(), key=lambda j: j["created_at"], reverse=True)
    if active_only:
        jobs = [j for j in jobs if j["status"] in ACTIVE_STATUSES]
    return [{k: v for k, v in j.items() if k not in ("log", "result")} for j in jobs]


def cancel_job(job_id: str) -> dict[str, Any]:
    task = _TASKS.get(job_id)
    if task and not task.done():
        task.cancel()
        return {"ok": True, "job_id": job_id, "message": "Cancellation requested."}
    return {"ok": False, "error_code": "NOT_RUNNING", "message": f"Job {job_id} is not running."}
