"""Running docker.sh for the page: one action at a time per server, with its output kept."""

from __future__ import annotations

import contextlib
import fcntl
import os
import secrets
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gui.reading import clean

# One lock file per server, held by the action running on it.
LOCKS_DIR = Path.home() / ".local" / "state" / "minecraft-servers" / "page-locks"
# The line docker.sh down/restart prints while it waits 10 seconds for the players.
WARNING_LINE = "(Ctrl+C to cancel)"
# Cancel is offered for less than the warning's 10 seconds: once docker.sh's wait is over
# it no longer catches Ctrl+C, and one then would stop it in the middle of the shutdown.
CANCEL_SECONDS = 8


class BusyError(Exception):
    """The server already has an action running."""


@dataclass
class Job:
    """One docker.sh run, with its output kept for the page."""

    id: str
    server: str
    title: str
    command: list[str]
    lines: list[str] = field(default_factory=list)
    returncode: int | None = None
    warned_at: float | None = None
    process: subprocess.Popen | None = None
    started: float = field(default_factory=time.time)

    @property
    def cancellable(self) -> bool:
        """In the shutdown warning, with time to spare before docker.sh goes on."""
        return (
            self.returncode is None
            and self.warned_at is not None
            and time.monotonic() - self.warned_at < CANCEL_SECONDS
        )

    def view(self, after: int = 0) -> dict[str, Any]:
        return {
            "id": self.id,
            "server": self.server,
            "title": self.title,
            "lines": self.lines[after:],
            "next": len(self.lines),
            "done": self.returncode is not None,
            "returncode": self.returncode,
            "cancellable": self.cancellable,
            "started": self.started,
        }


class Jobs:
    """Runs docker.sh for the page: one action at a time per server.

    An action outlives the page (a restart of its service, Ctrl+C), so nothing it needs may
    belong to the page. Its output goes to a file, not a pipe, whose end would kill it at
    its next line. It also holds the server's lock file open itself, so a restarted page
    still knows the server is busy.
    """

    def __init__(self, docker_sh: Path, on_done: Any, locks_dir: Path) -> None:
        self.docker_sh = docker_sh
        self.locks_dir = locks_dir
        self.on_done = on_done
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def busy(self, server: str) -> Job | None:
        with self.lock:
            return next(
                (j for j in self.jobs.values() if j.server == server and j.returncode is None), None
            )

    def start(self, server: str, title: str, args: list[str], stdin: str | None = None) -> Job:
        with self.lock:
            running = next(
                (j for j in self.jobs.values() if j.server == server and j.returncode is None), None
            )
            if running:
                raise BusyError(f"{server} is busy: {running.title}")
            job = Job(secrets.token_hex(6), server, title, [str(self.docker_sh), *args])
            self.jobs[job.id] = job
            # Keep the last 50 finished jobs.
            finished = [j for j in self.jobs.values() if j.returncode is not None]
            for old in sorted(finished, key=lambda j: j.started)[:-50]:
                del self.jobs[old.id]
        try:
            output = self._launch(job, stdin)
        except (OSError, BusyError):
            # Never started: it must not leave the server marked busy.
            with self.lock:
                del self.jobs[job.id]
            raise
        threading.Thread(target=self._follow, args=(job, output), daemon=True).start()
        return job

    def _take_lock(self, server: str) -> int:
        """The server's lock, as a file descriptor for the action to inherit."""
        self.locks_dir.mkdir(parents=True, exist_ok=True)
        with (self.locks_dir / f"{server}.lock").open("w") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BusyError(
                    f"{server} is busy: an action from before the page was restarted is still going"
                ) from None
            # A high number: docker.sh uses low ones (9) for its own files.
            return fcntl.fcntl(file, fcntl.F_DUPFD_CLOEXEC, 100)

    def _launch(self, job: Job, stdin: str | None) -> Any:
        """Start the action; returns its output file, to read from."""
        lock = self._take_lock(job.server)
        try:
            # The files have no name on disk, so they are gone once nobody uses them.
            with tempfile.TemporaryFile() as answers, tempfile.NamedTemporaryFile() as written:
                answers.write((stdin or "").encode())
                answers.seek(0)
                # Opened apart from the one it writes to: each has its own position.
                # Not in a "with": _follow() reads it, and closes it, after this returns.
                output = Path(written.name).open(  # noqa: SIM115
                    encoding="utf-8", errors="replace", newline="\n"
                )
                try:
                    job.process = subprocess.Popen(
                        job.command,
                        stdin=answers,
                        stdout=written,
                        stderr=subprocess.STDOUT,
                        # Its own session: Ctrl+C on the page must not reach it.
                        start_new_session=True,
                        pass_fds=[lock],
                    )
                except OSError:
                    output.close()
                    raise
                return output
        finally:
            os.close(lock)  # the action has its own copy

    def _follow(self, job: Job, output: Any) -> None:
        process = job.process
        assert process is not None
        rest = ""
        with output:
            while True:
                # Asked before reading, so its last lines are never missed.
                ended = process.poll() is not None
                *lines, rest = (rest + output.read()).split("\n")
                if ended and rest:
                    lines.append(rest)
                for raw in lines:
                    line = clean(raw)
                    with self.lock:
                        job.lines.append(line)
                        # The 10-second warning is the only safe moment to cancel a shutdown;
                        # Ctrl+C at any other point could cut a backup short.
                        job.warned_at = time.monotonic() if WARNING_LINE in line else None
                if ended:
                    break
                time.sleep(0.1)
        with self.lock:
            job.returncode = process.returncode
            job.warned_at = None
        self.on_done()

    def cancel(self, job_id: str) -> bool:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None or not job.cancellable or job.process is None:
                return False
            # Like Ctrl+C in a terminal: docker.sh's trap cancels the shutdown.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(job.process.pid, signal.SIGINT)
            job.warned_at = None
            return True

    def get(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)

    def recent(self) -> list[dict[str, Any]]:
        with self.lock:
            return [
                {k: v for k, v in j.view().items() if k != "lines"}
                for j in sorted(self.jobs.values(), key=lambda j: j.started)
            ]
