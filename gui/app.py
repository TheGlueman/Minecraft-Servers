#!/usr/bin/env python3
"""A web page for the Docker servers: status, players, CPU and RAM, backups, log, console.

    ./docker.sh gui [--port 8765]

Open http://localhost:8765 while it runs; Ctrl+C stops it (servers and any action already
running carry on). It listens on 127.0.0.1 only and has no login, so only this PC can use it;
--setup-phone also lets in your own Tailscale account, through Tailscale's proxy on this PC.
--install-service (see scripts/background.sh) keeps it running in the background.

Everything that changes a server (start, stop, restart, backup, sync, new, console commands)
runs docker.sh, so the page behaves exactly like the command line. Only the status is read
directly: the containers from Docker, players over RCON, sizes from the folders.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import fcntl
import importlib.util
import json
import mimetypes
import os
import queue
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_PORT = 8765
POLL_SECONDS = 5
# The check from the internet: run on its own every hour for a running server open to
# the network, and when asked.
OUTSIDE_SECONDS = 3600
# Who may open the page over Tailscale: written by --setup-phone. Outside the repo, since it
# holds the account's email address.
REMOTE_FILE = Path.home() / ".config" / "minecraft-servers" / "gui-remote.json"
# One lock file per server, held by the action running on it.
LOCKS_DIR = Path.home() / ".local" / "state" / "minecraft-servers" / "page-locks"
STATUS_SERVICE = "https://api.mcsrvstat.us/3/"
PUBLIC_IP_SERVICE = "https://api.ipify.org"
DNS_ENV = Path.home() / ".config" / "minecraft-servers" / "dns.env"
# How often a live log with nothing new checks that the page is still open.
PING_SECONDS = 15
# An hour of graph points at one every POLL_SECONDS.
HISTORY_POINTS = 3600 // POLL_SECONDS
# World sizes are slow to add up for big worlds, so only every few minutes.
SIZE_SECONDS = 300
CONF_FIELDS = [
    "NAME",
    "MC_VERSION",
    "JAR_FILE",
    "RAM_ALLOCATION",
    "GAME_PORT",
    "RCON_PORT",
    "BIND_ADDRESS",
    "PROFILE_DIR",
]
BACKUP_KINDS = ("auto", "manual", "shutdown", "prerestore")
BACKUP_NAME = re.compile(r"-(\d{8}-\d{6})-(auto|manual|shutdown|prerestore)\.tar\.gz$")
# Live backups: made while the server runs, so without Distant Horizons' databases.
LIVE_KINDS = ("auto", "manual")
SERVER_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")
# Minecraft's own colour codes (section sign and one character).
MC_COLOURS = re.compile(r"§.")
# The line docker.sh down/restart prints while it waits 10 seconds for the players.
WARNING_LINE = "(Ctrl+C to cancel)"
# Cancel is offered for less than the warning's 10 seconds: once docker.sh's wait is over
# it no longer catches Ctrl+C, and one then would stop it in the middle of the shutdown.
CANCEL_SECONDS = 8


def clean(text: str) -> str:
    return MC_COLOURS.sub("", ANSI.sub("", text))


# --------------------------------------------------------------------------- reading


def conf_values(conf: Path) -> dict[str, str]:
    """The server.conf's variables, read by sourcing it in Bash (as docker.sh does)."""
    script = 'source "$1" >/dev/null || exit 1; shift; for v; do printf "%s\\0" "${!v:-}"; done'
    try:
        result = subprocess.run(
            ["bash", "-c", script, "bash", str(conf), *CONF_FIELDS],
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode != 0:
        return {}
    return dict(zip(CONF_FIELDS, result.stdout.decode().split("\0"), strict=False))


def loader_of(jar: str, conf_text: str) -> str:
    """Fabric, Forge, NeoForge or Vanilla, from the jar's name or the conf's first comment."""
    lowered = jar.lower()
    for name in ("neoforge", "fabric", "forge", "quilt"):
        if name in lowered:
            return {"neoforge": "NeoForge"}.get(name, name.capitalize())
    match = re.search(r"\(Minecraft [^,]+, (\w+)", conf_text)
    if match:
        found = match[1].lower()
        return {"neoforge": "NeoForge"}.get(found, found.capitalize())
    return "Vanilla" if lowered in ("server.jar", "") or "minecraft_server" in lowered else "?"


def parse_list(reply: str) -> tuple[int | None, int | None, list[str]]:
    """Players online, the maximum and their names, from the reply to "list".

    Newer servers: "There are 1 of a max of 8 players online: Alex"; 1.7.10:
    "There are 1/20 players online:" with the names after it.
    """
    reply = clean(reply)
    match = re.search(r"There are (\d+)(?: of a max of |/)(\d+) players online:?(.*)", reply, re.S)
    if not match:
        return None, None, []
    names = [n.strip() for n in re.split(r"[,\n]", match[3]) if n.strip()]
    return int(match[1]), int(match[2]), names


def parse_bytes(text: str) -> int | None:
    """'6.886GiB' (as docker stats prints it) in bytes."""
    match = re.match(r"\s*([\d.]+)\s*([kKMGT]?i?B)", text)
    if not match:
        return None
    units = {"B": 1, "kB": 1e3, "KiB": 1024, "MB": 1e6, "MiB": 1024**2, "GB": 1e9, "GiB": 1024**3}
    units |= {"KB": 1e3, "TB": 1e12, "TiB": 1024**4}
    return int(float(match[1]) * units.get(match[2], 1))


def ram_bytes(size: str) -> int | None:
    """RAM_ALLOCATION ('6G', '6144M') in bytes."""
    match = re.match(r"^(\d+)([MG])$", size.strip())
    if not match:
        return None
    return int(match[1]) * 1024 ** (3 if match[2] == "G" else 2)


def folder_size(path: Path) -> int | None:
    if not path.exists():
        return None
    try:
        result = subprocess.run(
            ["du", "-sb", "--", str(path)], capture_output=True, text=True, check=False, timeout=120
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        return int(result.stdout.split()[0])
    except (IndexError, ValueError):
        return None


def level_name(data: Path) -> str:
    with contextlib.suppress(OSError):
        for line in (data / "server.properties").read_text(errors="replace").splitlines():
            if line.startswith("level-name="):
                return line.partition("=")[2].strip() or "world"
    return "world"


def list_backups(folder: Path) -> dict[str, Any]:
    """Per kind: how many, and the newest one's name, time and size; and every file."""
    found: dict[str, list[tuple[str, Path]]] = {kind: [] for kind in BACKUP_KINDS}
    with contextlib.suppress(OSError):
        for path in folder.iterdir():
            match = BACKUP_NAME.search(path.name)
            if match and path.is_file():
                found[match[2]].append((match[1], path))
    result: dict[str, Any] = {}
    total = 0
    for kind, files in found.items():
        sizes = {}
        for _, path in files:
            with contextlib.suppress(OSError):
                sizes[path] = path.stat().st_size
        total += sum(sizes.values())
        newest = max(files, default=None)
        result[kind] = {
            "count": len(files),
            "newest": newest[1].name if newest else None,
            "newest_time": (
                datetime.strptime(newest[0], "%Y%m%d-%H%M%S").isoformat() if newest else None
            ),
            "newest_size": sizes.get(newest[1]) if newest else None,
        }
    result["total_size"] = total
    every = sorted(
        ((stamp, kind, path) for kind, files in found.items() for stamp, path in files),
        reverse=True,
    )
    result["files"] = []
    for stamp, kind, path in every:
        size = None
        with contextlib.suppress(OSError):
            size = path.stat().st_size
        result["files"].append(
            {
                "name": path.name,
                "kind": kind,
                "time": datetime.strptime(stamp, "%Y%m%d-%H%M%S").isoformat(),
                "size": size,
                "live": kind in LIVE_KINDS,
            }
        )
    return result


def read_rcon_password(name: str) -> str | None:
    env = Path.home() / ".config/minecraft-servers" / f"{name}-rcon.env"
    with contextlib.suppress(OSError):
        for line in env.read_text().splitlines():
            if line.startswith("RCON_PASSWORD="):
                return line.partition("=")[2].strip()
    return None


class Rcon:
    """An RCON connection to 127.0.0.1:PORT that stays open between commands.

    Each new connection puts two lines in the server's log ("RCON Client started" and
    "shutting down"), so asking for the player list every few seconds must reuse one.
    """

    def __init__(self, port: int, password: str, timeout: float = 3) -> None:
        self.port = port
        self.password = password
        self.timeout = timeout
        self.sock: socket.socket | None = None
        self.next_id = 1
        self.lock = threading.Lock()

    def close(self) -> None:
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.close()
            self.sock = None

    def _send(self, kind: int, body: str) -> int:
        assert self.sock is not None
        request_id = self.next_id
        self.next_id = self.next_id % 1_000_000 + 1
        payload = struct.pack("<ii", request_id, kind) + body.encode() + b"\0\0"
        self.sock.sendall(struct.pack("<i", len(payload)) + payload)
        return request_id

    def _exactly(self, count: int) -> bytes:
        assert self.sock is not None
        data = b""
        while len(data) < count:
            chunk = self.sock.recv(count - len(data))
            if not chunk:
                raise ConnectionError("RCON connection closed")
            data += chunk
        return data

    def _receive(self) -> tuple[int, str]:
        (length,) = struct.unpack("<i", self._exactly(4))
        if not 10 <= length <= 1 << 20:
            raise ConnectionError(f"bad RCON packet length {length}")
        packet = self._exactly(length)
        request_id, _ = struct.unpack("<ii", packet[:8])
        return request_id, packet[8:-2].decode(errors="replace")

    def _connect(self) -> None:
        self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=self.timeout)
        self._send(3, self.password)
        request_id, _ = self._receive()
        if request_id == -1:
            self.close()
            raise PermissionError("RCON password refused")

    def command(self, command: str) -> str:
        """Send one command and return the reply; reconnects once if the link broke."""
        with self.lock:
            for attempt in (1, 2):
                try:
                    if self.sock is None:
                        self._connect()
                    sent = self._send(2, command)
                    while True:
                        request_id, body = self._receive()
                        if request_id == sent:
                            return body
                except (OSError, struct.error):
                    self.close()
                    if attempt == 2:
                        raise
            raise AssertionError("unreachable")


def run_json(command: list[str], timeout: float = 20) -> list[dict[str, Any]]:
    """Run a docker command that prints one JSON object per line (or one JSON array)."""
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=timeout
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    text = result.stdout.strip()
    if not text:
        return []
    if text.startswith("["):
        with contextlib.suppress(ValueError):
            return json.loads(text)
        return []
    rows = []
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            rows.append(json.loads(line))
    return rows


def docker_state(inspect: dict[str, Any] | None) -> str:
    """stopped, starting, running, unhealthy, restarting or crashed."""
    if not inspect:
        return "stopped"
    state = inspect.get("State", {})
    status = state.get("Status")
    if status == "restarting":
        return "restarting"
    if status == "running":
        health = (state.get("Health") or {}).get("Status")
        return {"starting": "starting", "unhealthy": "unhealthy"}.get(health, "running")
    if status in ("exited", "dead") and state.get("ExitCode", 0) not in (0, 143):
        return "crashed"
    return "stopped"


def parse_time(text: str | None) -> float | None:
    if not text or text.startswith("0001-"):
        return None
    # Docker gives nanoseconds; Python takes microseconds.
    text = re.sub(r"(\.\d{6})\d*", r"\1", text).replace("Z", "+00:00")
    with contextlib.suppress(ValueError):
        return datetime.fromisoformat(text).timestamp()
    return None


class CpuMeter:
    """The whole PC's CPU use, from /proc/stat between two readings."""

    def __init__(self) -> None:
        self.last: tuple[int, int] | None = None

    def read(self) -> float | None:
        try:
            fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        except (OSError, IndexError):
            return None
        values = [int(v) for v in fields]
        idle, total = values[3] + values[4], sum(values)
        last, self.last = self.last, (idle, total)
        if last is None or total == last[1]:
            return None
        return 100 * (1 - (idle - last[0]) / (total - last[1]))


def memory_info() -> dict[str, int]:
    info = {}
    with contextlib.suppress(OSError):
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, value = line.partition(":")
            info[key] = int(value.split()[0]) * 1024
    return {
        "ram_total": info.get("MemTotal", 0),
        "ram_used": info.get("MemTotal", 0) - info.get("MemAvailable", 0),
        "swap_total": info.get("SwapTotal", 0),
        "swap_used": info.get("SwapTotal", 0) - info.get("SwapFree", 0),
    }


def lan_address() -> str | None:
    """This PC's address on the local network (no packet is sent)."""
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("192.0.2.1", 9))
        return sock.getsockname()[0]
    return None


# --------------------------------------------------------------------------- status


@dataclass
class Server:
    name: str
    folder: Path
    conf: dict[str, str] = field(default_factory=dict)
    conf_mtime: float = 0
    loader: str = "?"
    history: collections.deque = field(
        default_factory=lambda: collections.deque(maxlen=HISTORY_POINTS)
    )
    world_size: int | None = None
    data_size: int | None = None
    sizes_at: float = 0
    status: dict[str, Any] = field(default_factory=dict)
    rcon: Rcon | None = None

    def rcon_for(self, port: int, password: str) -> Rcon:
        if self.rcon is None or (self.rcon.port, self.rcon.password) != (port, password):
            self.drop_rcon()
            self.rcon = Rcon(port, password)
        return self.rcon

    def drop_rcon(self) -> None:
        if self.rcon is not None:
            self.rcon.close()
            self.rcon = None


class Collector:
    """Reads every server's status every POLL_SECONDS, in its own thread."""

    def __init__(self, repo_root: Path) -> None:
        self.servers_dir = repo_root / "docker" / "servers"
        self.servers: dict[str, Server] = {}
        self.pc: dict[str, Any] = {}
        self.pc_history: collections.deque = collections.deque(maxlen=HISTORY_POINTS)
        self.cpu = CpuMeter()
        self.cores = os.cpu_count() or 1
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.lan = lan_address()

    def refresh_soon(self) -> None:
        self.wake.set()

    def loop(self) -> None:
        while True:
            try:
                self.collect()
            except Exception as error:  # keep going: one bad reading must not stop the page
                print(f"Status update failed: {error!r}", file=sys.stderr)
            self.wake.wait(POLL_SECONDS)
            self.wake.clear()

    def find_servers(self) -> None:
        found = {}
        for conf in sorted(self.servers_dir.glob("*/server.conf")):
            name = conf.parent.name
            server = self.servers.get(name) or Server(name, conf.parent)
            with contextlib.suppress(OSError):
                mtime = conf.stat().st_mtime
                if mtime != server.conf_mtime:
                    values = conf_values(conf)
                    if values:
                        # Only a good read is kept; a failed one is tried again next time.
                        server.conf = values
                        server.conf_mtime = mtime
                        server.loader = loader_of(values.get("JAR_FILE", ""), conf.read_text())
            found[name] = server
        self.servers = found

    def containers(self) -> dict[tuple[str, str], dict[str, Any]]:
        """(project, service) -> docker inspect, for every Compose container."""
        try:
            ids = subprocess.run(
                ["docker", "ps", "-a", "-q", "--filter", "label=com.docker.compose.project"],
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            ).stdout.split()
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if not ids:
            return {}
        found = {}
        for item in run_json(["docker", "inspect", *ids]):
            labels = item.get("Config", {}).get("Labels") or {}
            key = (
                str(labels.get("com.docker.compose.project", "")),
                str(labels.get("com.docker.compose.service", "")),
            )
            found[key] = item
        return found

    def stats(self) -> dict[str, dict[str, Any]]:
        """Container id -> docker stats (CPU and memory), for running containers."""
        found = {}
        for row in run_json(["docker", "stats", "--no-stream", "--format", "{{json .}}"]):
            found[row.get("ID", "")] = row
        return found

    def collect(self) -> None:
        self.find_servers()
        containers = self.containers()
        stats = (
            self.stats() if any(docker_state(c) != "stopped" for c in containers.values()) else {}
        )
        now = time.time()
        # Asked each time: a page started at boot may be up before the network is.
        self.lan = lan_address()
        for server in list(self.servers.values()):
            self.collect_server(server, containers.get((server.name, "mc")), stats, now)
        pc_cpu = self.cpu.read()
        usage = shutil.disk_usage(self.servers_dir)
        pc = {
            "cpu": pc_cpu,
            "cores": self.cores,
            **memory_info(),
            "disk_total": usage.total,
            "disk_free": usage.free,
            "lan": self.lan,
        }
        with self.lock:
            self.pc = pc
            self.pc_history.append(
                [int(now), round(pc_cpu, 1) if pc_cpu is not None else None, pc["ram_used"]]
            )

    def collect_server(
        self,
        server: Server,
        inspect: dict[str, Any] | None,
        stats: dict[str, dict[str, Any]],
        now: float,
    ) -> None:
        conf = server.conf
        state = docker_state(inspect)
        data = server.folder / "data"
        cpu = mem = None
        if inspect and state not in ("stopped", "crashed"):
            row = next((r for i, r in stats.items() if i and inspect["Id"].startswith(i)), None)
            if row:
                with contextlib.suppress(ValueError):
                    cpu = float(row.get("CPUPerc", "").rstrip("%")) / self.cores
                mem = parse_bytes(row.get("MemUsage", ""))
        online = maximum = None
        names: list[str] = []
        rcon_error = None
        if state in ("running", "unhealthy", "starting"):
            password = read_rcon_password(server.name)
            try:
                port = int(conf.get("RCON_PORT", ""))
                if password:
                    online, maximum, names = parse_list(
                        server.rcon_for(port, password).command("list")
                    )
            except (OSError, ValueError, struct.error) as error:
                rcon_error = str(error) or error.__class__.__name__
        else:
            server.drop_rcon()
        if now - server.sizes_at > SIZE_SECONDS or (not server.sizes_at):
            server.sizes_at = now
            server.world_size = folder_size(data / level_name(data))
            server.data_size = folder_size(data)
        state_info = (inspect or {}).get("State", {})
        started = parse_time(state_info.get("StartedAt")) if state != "stopped" else None
        status = {
            "name": server.name,
            "state": state,
            "mc_version": conf.get("MC_VERSION", "?"),
            "loader": server.loader,
            "ram_allocation": conf.get("RAM_ALLOCATION", "?"),
            "ram_allocation_bytes": ram_bytes(conf.get("RAM_ALLOCATION", "")),
            "game_port": conf.get("GAME_PORT"),
            "bind_address": conf.get("BIND_ADDRESS") or "127.0.0.1",
            "has_profile": bool(conf.get("PROFILE_DIR")),
            "started": started,
            "restarts": (inspect or {}).get("RestartCount", 0),
            "exit_code": state_info.get("ExitCode") if state in ("stopped", "crashed") else None,
            "cpu": round(cpu, 1) if cpu is not None else None,
            "mem": mem,
            "players": online,
            "max_players": maximum,
            "player_names": names,
            "rcon_error": rcon_error,
            "world_size": server.world_size,
            "data_size": server.data_size,
            "backups": list_backups(server.folder / "backups"),
        }
        with self.lock:
            server.status = status
            if state != "stopped" or (server.history and server.history[-1][1] is not None):
                server.history.append([int(now), status["cpu"], mem, online])

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "pc": dict(self.pc),
                "servers": [dict(s.status) for s in self.servers.values() if s.status],
            }

    def history(self, name: str) -> dict[str, Any] | None:
        with self.lock:
            server = self.servers.get(name)
            if server is None:
                return None
            return {"points": list(server.history), "pc": list(self.pc_history)}


# --------------------------------------------------------------------------- actions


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


class BusyError(Exception):
    """The server already has an action running."""


# --------------------------------------------------------------------------- the outside check


def dns_hostname(path: Path | None = None) -> str | None:
    """DNS_HOSTNAME from the DNS updater's settings (read as text: the file holds secrets)."""
    try:
        text = (path or DNS_ENV).read_text()
    except OSError:
        return None
    for line in text.splitlines():
        key, _, value = line.strip().partition("=")
        if key.strip() == "DNS_HOSTNAME":
            value = value.strip().strip("'\"")
            if re.fullmatch(r"[A-Za-z0-9.-]+", value):
                return value
    return None


def fetch(url: str, timeout: float = 20) -> str:
    """GET a URL as text (a generic client name: nothing about this PC is sent)."""
    request = Request(url, headers={"User-Agent": "minecraft-servers-page/1"})
    with urlopen(request, timeout=timeout) as response:  # the URLs are this file's constants
        return response.read(1 << 20).decode("utf-8", "replace")


def public_ip() -> str | None:
    with contextlib.suppress(URLError, OSError, ValueError):
        ip = fetch(PUBLIC_IP_SERVICE, 15).strip()
        if re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", ip):
            return ip
    return None


def resolve(host: str) -> list[str]:
    with contextlib.suppress(OSError):
        return sorted({str(a[4][0]) for a in socket.getaddrinfo(host, None, socket.AF_INET)})
    return []


def check_outside(port: int) -> dict[str, Any]:
    """Ask a public status service (from the internet) whether the server answers there.

    The address tested is the DNS updater's name if there is one, else the public IP.
    """
    result: dict[str, Any] = {"checked": time.time(), "port": port}
    ip = public_ip()
    host = dns_hostname()
    result["public_ip"] = ip
    result["hostname"] = host
    if host:
        result["dns_ips"] = resolve(host)
        result["dns_mismatch"] = bool(ip and result["dns_ips"] and ip not in result["dns_ips"])
        result["dns_missing"] = not result["dns_ips"]
    target = host or ip
    if not target:
        result["error"] = "Could not find this network's public IP (is the internet down?)."
        return result
    result["address"] = f"{target}:{port}"
    try:
        reply = json.loads(fetch(STATUS_SERVICE + quote(result["address"], safe=":")))
    except (URLError, OSError, ValueError) as error:
        result["error"] = f"The status service could not be asked: {error}"
        return result
    result["online"] = bool(reply.get("online"))
    players = reply.get("players") or {}
    result["version"] = reply.get("version")
    result["players"] = players.get("online")
    result["max_players"] = players.get("max")
    debug = reply.get("debug") or {}
    if debug.get("cachehit") and debug.get("cachetime"):
        # The service keeps a result a few minutes: say when it was really measured.
        result["measured"] = debug["cachetime"]
    return result


class Outside:
    """The last check from the internet per server, and the checks running now."""

    def __init__(self) -> None:
        self.results: dict[str, dict[str, Any]] = {}
        self.running: set[str] = set()
        self.lock = threading.Lock()

    def start(self, name: str, port: int) -> bool:
        with self.lock:
            if name in self.running:
                return False
            self.running.add(name)
        threading.Thread(target=self._run, args=(name, port), daemon=True).start()
        return True

    def _run(self, name: str, port: int) -> None:
        try:
            result = check_outside(port)
        except Exception as error:  # shown on the page instead of the result
            result = {"checked": time.time(), "port": port, "error": str(error)}
        with self.lock:
            self.results[name] = result
            self.running.discard(name)

    def view(self, name: str) -> dict[str, Any]:
        with self.lock:
            return {"checking": name in self.running, "last": self.results.get(name)}

    def due(self, name: str) -> bool:
        with self.lock:
            last = self.results.get(name)
            return name not in self.running and (
                last is None or time.time() - last["checked"] >= OUTSIDE_SECONDS
            )


def is_public(status: dict[str, Any]) -> bool:
    """Listening on the network (not just this PC)."""
    return status.get("bind_address") not in ("127.0.0.1", "localhost", "::1")


def outside_loop(app: App) -> None:
    """Every few minutes: check from the internet any running public server not checked
    within the hour."""
    while True:
        time.sleep(60)
        for status in app.collector.snapshot()["servers"]:
            if status["state"] in ("running", "unhealthy") and is_public(status):
                with contextlib.suppress(TypeError, ValueError):
                    port = int(status["game_port"])
                    if app.outside.due(status["name"]):
                        app.outside.start(status["name"], port)


ACTIONS = {
    # action: (title, docker.sh arguments after the name)
    "start": ("Start", ["up", "-d"]),
    "stop": ("Stop (with backup)", ["down"]),
    "stop-now": ("Stop now (with backup, no warning)", ["down", "--now"]),
    "stop-no-backup": ("Stop without a backup", ["down", "--no-backup"]),
    "restart": ("Restart (with backup)", ["restart"]),
    "backup": ("Backup now", ["backup"]),
    "sync-plan": ("Sync mods: plan", ["sync", "--dry-run"]),
    "sync-apply": ("Sync mods: apply", ["sync"]),
}


def stop_process(process: subprocess.Popen) -> None:
    """Stop a process started in its own session (all of it: docker.sh and docker)."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=10)


def load_new_server() -> Any:
    """scripts/new-server.py as a module, for its instance list."""
    path = REPO_ROOT / "scripts" / "new-server.py"
    spec = importlib.util.spec_from_file_location("new_server", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("new_server", module)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- web


class App:
    def __init__(self, repo_root: Path, port: int, locks_dir: Path = LOCKS_DIR) -> None:
        self.repo_root = repo_root
        self.port = port
        self.collector = Collector(repo_root)
        self.jobs = Jobs(repo_root / "docker.sh", self.collector.refresh_soon, locks_dir)
        self.outside = Outside()
        self.allowed_hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        self.remote_file = REMOTE_FILE
        # The live logs being watched (docker.sh logs): stopped with the page.
        self.log_processes: set[subprocess.Popen] = set()

    def remote(self) -> tuple[str, str] | None:
        """(address, account) allowed over Tailscale; read each time, so --setup-phone works
        while the page runs."""
        try:
            value = json.loads(self.remote_file.read_text())
            host, login = value["host"], value["login"]
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if isinstance(host, str) and isinstance(login, str) and host and login:
            return host, login
        return None


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "MinecraftServersGUI"

    # "format" shadows a builtin, but it is the base class's parameter name; renaming it
    # would break callers that pass it by keyword.
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    # ---- helpers

    def send_json(self, value: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def error(self, status: HTTPStatus, message: str) -> None:
        self.send_json({"error": message}, status)

    def through_proxy(self) -> bool:
        """Whether this came through Tailscale's proxy (tailscale serve), not from this PC.

        The proxy always adds these headers, and drops any Tailscale- ones the sender made
        up. The Host header proves nothing: it is passed on as the sender wrote it.
        """
        return any(
            key.lower().startswith(("x-forwarded-", "tailscale-")) or key.lower() == "forwarded"
            for key in self.headers
        )

    def remote_ok(self) -> bool:
        """Over Tailscale: only the address and the account --setup-phone saved."""
        remote = self.app.remote()
        return (
            remote is not None
            and self.headers.get("Host", "").lower() == remote[0].lower()
            and self.headers.get_all("Tailscale-User-Login") == [remote[1]]
        )

    def host_ok(self) -> bool:
        """Only this page, opened as localhost or 127.0.0.1, or over your own Tailscale.

        The Host check stops DNS-rebinding tricks; the Sec-Fetch-Site check stops other
        websites open in the browser from loading the API (each log view starts a process).
        """
        if self.through_proxy():
            if not self.remote_ok():
                self.error(
                    HTTPStatus.FORBIDDEN,
                    "This Tailscale account or address may not open this page. On the PC, run: "
                    "./docker.sh gui --setup-phone",
                )
                return False
        elif self.headers.get("Host", "") not in self.app.allowed_hosts:
            self.error(HTTPStatus.FORBIDDEN, f"Open this page as http://localhost:{self.app.port}")
            return False
        if self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none"):
            self.error(HTTPStatus.FORBIDDEN, "Requests must come from the page itself.")
            return False
        return True

    def same_origin(self) -> bool:
        """Changes only from this page: other websites open in the browser can't send them.

        The custom header can't be sent cross-site without a CORS preflight, which this
        server never answers; the Origin check is a second line.
        """
        origin = self.headers.get("Origin")
        remote = self.app.remote()
        if self.through_proxy():
            allowed = {f"https://{remote[0]}"} if remote else set()
        else:
            allowed = {f"http://{h}" for h in self.app.allowed_hosts}
        if self.headers.get("X-Minecraft-GUI") == "1" and (origin is None or origin in allowed):
            return True
        self.error(HTTPStatus.FORBIDDEN, "Requests must come from the page itself.")
        return False

    def read_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if not 0 <= length <= 65536:
            return {}
        try:
            value = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def server_or_404(self, name: str) -> bool:
        if name in self.app.collector.servers:
            return True
        self.error(HTTPStatus.NOT_FOUND, f"No Docker server named {name}")
        return False

    # ---- GET

    def do_GET(self) -> None:
        if not self.host_ok():
            return
        url = urlsplit(self.path)
        parts = [p for p in url.path.split("/") if p]
        query = parse_qs(url.query)
        if not parts or parts == ["index.html"]:
            self.send_file(STATIC_DIR / "index.html")
        elif parts[0] == "static" and len(parts) == 2:
            self.send_file(STATIC_DIR / parts[1])
        elif parts == ["api", "state"]:
            snapshot = self.app.collector.snapshot()
            for status in snapshot["servers"]:
                status["outside"] = self.app.outside.view(status["name"])
                status["public"] = is_public(status)
            self.send_json({**snapshot, "jobs": self.app.jobs.recent()})
        elif parts[:2] == ["api", "history"] and len(parts) == 3:
            history = self.app.collector.history(parts[2])
            if history is None:
                self.error(HTTPStatus.NOT_FOUND, "No such server")
            else:
                self.send_json(history)
        elif parts[:2] == ["api", "job"] and len(parts) == 3:
            job = self.app.jobs.get(parts[2])
            try:
                after = max(0, int((query.get("after") or ["0"])[0] or 0))
            except ValueError:
                after = 0
            if job is None:
                self.error(HTTPStatus.NOT_FOUND, "No such job")
            else:
                self.send_json(job.view(after))
        elif parts[:2] == ["api", "log"] and len(parts) == 3:
            if self.server_or_404(parts[2]):
                self.stream_log(parts[2])
        elif parts == ["api", "instances"]:
            self.send_instances()
        else:
            self.error(HTTPStatus.NOT_FOUND, "Not found")

    def send_file(self, path: Path) -> None:
        if path.parent != STATIC_DIR or not path.is_file():
            self.error(HTTPStatus.NOT_FOUND, "Not found")
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".webmanifest":
            kind = "application/manifest+json"
        self.send_header(
            "Content-Type", f"{kind}; charset=utf-8" if kind.startswith("text/") else kind
        )
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def stream_log(self, name: str) -> None:
        """The server's log, live, as server-sent events (docker.sh logs: the last 100 lines on)."""
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        process = subprocess.Popen(
            [str(self.app.repo_root / "docker.sh"), name, "logs"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        assert process.stdout is not None
        self.app.log_processes.add(process)
        lines: queue.Queue[str | None] = queue.Queue()

        def read(stdout: Any) -> None:
            # ValueError/OSError: the pipe was closed below, once the page went away.
            with contextlib.suppress(ValueError, OSError):
                for raw in stdout:
                    lines.put(raw)
            lines.put(None)

        threading.Thread(target=read, args=(process.stdout,), daemon=True).start()
        try:
            while True:
                try:
                    raw = lines.get(timeout=PING_SECONDS)
                except queue.Empty:
                    # A comment line: nothing for the page, but writing it is how a closed
                    # tab is noticed on a quiet server.
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if raw is None:
                    break
                self.wfile.write(f"data: {json.dumps(clean(raw.rstrip(chr(10))))}\n\n".encode())
                self.wfile.flush()
            # The log ended (the container is gone or stopped): tell the page.
            self.wfile.write(b"event: end\ndata: {}\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            stop_process(process)
            process.stdout.close()
            self.app.log_processes.discard(process)

    def send_instances(self) -> None:
        try:
            module = load_new_server()
            found = module.list_instances()
        except Exception as error:  # the page shows the reason instead of a list
            self.error(HTTPStatus.INTERNAL_SERVER_ERROR, f"Could not list instances: {error}")
            return
        self.send_json(
            [{"name": i.name, "launcher": i.launcher, "path": str(i.path)} for i in found]
        )

    # ---- POST

    def do_POST(self) -> None:
        if not self.host_ok() or not self.same_origin():
            return
        parts = [p for p in urlsplit(self.path).path.split("/") if p]
        body = self.read_body()
        if parts[:2] == ["api", "action"] and len(parts) == 3:
            if self.server_or_404(parts[2]):
                self.do_action(parts[2], str(body.get("action", "")), body)
        elif parts[:2] == ["api", "command"] and len(parts) == 3:
            if self.server_or_404(parts[2]):
                self.do_command(parts[2], str(body.get("command", "")))
        elif parts[:2] == ["api", "outside"] and len(parts) == 3:
            if self.server_or_404(parts[2]):
                self.do_outside(parts[2])
        elif parts[:2] == ["api", "cancel"] and len(parts) == 3:
            self.send_json({"cancelled": self.app.jobs.cancel(parts[2])})
        elif parts == ["api", "new"]:
            self.do_new(body)
        else:
            self.error(HTTPStatus.NOT_FOUND, "Not found")

    def start_job(self, server: str, title: str, args: list[str], stdin: str | None = None) -> None:
        try:
            job = self.app.jobs.start(server, title, args, stdin)
        except BusyError as error:
            self.error(HTTPStatus.CONFLICT, str(error))
            return
        except OSError as error:
            self.error(HTTPStatus.INTERNAL_SERVER_ERROR, f"Could not run docker.sh: {error}")
            return
        self.app.collector.refresh_soon()
        self.send_json(job.view())

    def do_outside(self, name: str) -> None:
        status = next(
            (s for s in self.app.collector.snapshot()["servers"] if s["name"] == name), {}
        )
        if not is_public(status):
            self.error(HTTPStatus.BAD_REQUEST, f"{name} only listens on this PC (BIND_ADDRESS).")
            return
        try:
            port = int(status.get("game_port") or "")
        except ValueError:
            self.error(HTTPStatus.BAD_REQUEST, f"{name} has no GAME_PORT.")
            return
        self.app.outside.start(name, port)
        self.send_json(self.app.outside.view(name))

    def do_restore(self, name: str, body: dict[str, Any]) -> None:
        backup = str(body.get("backup", ""))
        backups = list_backups(self.app.repo_root / "docker" / "servers" / name / "backups")
        if backup not in {f["name"] for f in backups["files"]}:
            self.error(HTTPStatus.BAD_REQUEST, f"No backup {backup!r} for {name}.")
            return
        args = [name, "restore", backup]
        if body.get("no_backup") is True:
            args.append("--no-backup")
        if body.get("start") is True:
            args.append("--start")
        self.start_job(name, f"Restore {backup}", args)

    def do_action(self, name: str, action: str, body: dict[str, Any] | None = None) -> None:
        if action == "restore":
            self.do_restore(name, body or {})
            return
        if action not in ACTIONS:
            self.error(HTTPStatus.BAD_REQUEST, f"Unknown action: {action}")
            return
        title, args = ACTIONS[action]
        # sync asks "Apply this plan? [y/N]"; the page already showed the plan and asked.
        stdin = "y\n" if action == "sync-apply" else None
        self.start_job(name, title, [name, *args], stdin)

    def do_command(self, name: str, command: str) -> None:
        command = command.strip().lstrip("/").strip()
        if not command or "\n" in command:
            self.error(HTTPStatus.BAD_REQUEST, "Type one command.")
            return
        if command.lower() == "stop":
            # docker.sh turns "stop" into a full shutdown with a backup: run it as one.
            self.do_action(name, "stop")
            return
        if self.app.jobs.busy(name):
            self.error(HTTPStatus.CONFLICT, f"{name} is busy with another action.")
            return
        try:
            result = subprocess.run(
                [str(self.app.repo_root / "docker.sh"), name, "console", command],
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            self.error(HTTPStatus.GATEWAY_TIMEOUT, "The server did not answer in 30 seconds.")
            return
        self.send_json(
            {"output": clean(result.stdout + result.stderr).strip(), "ok": result.returncode == 0}
        )

    def do_new(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        instance = str(body.get("instance", "")).strip()
        ram = str(body.get("ram", "8G")).strip().upper()
        if not SERVER_NAME.match(name):
            self.error(
                HTTPStatus.BAD_REQUEST,
                "Name: lowercase letters, digits, - and _ only, starting with a letter or digit.",
            )
            return
        if not instance.startswith("/"):
            self.error(HTTPStatus.BAD_REQUEST, "Pick an instance.")
            return
        if not re.match(r"^[1-9][0-9]*[MG]$", ram):
            self.error(HTTPStatus.BAD_REQUEST, "RAM: a size like 8G or 6144M.")
            return
        args = ["new", name, instance, "--ram", ram]
        if body.get("no_mods"):
            args.append("--no-mods")
        # Keyed by the new name, so the same server can't be made twice at once.
        self.start_job(name, f"New server {name}", args)


def tailscale(*args: str) -> dict[str, Any]:
    """A `tailscale ... --json` answer; {} if it has none."""
    try:
        result = subprocess.run(
            ["tailscale", *args], capture_output=True, text=True, check=False, timeout=20
        )
        value = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}
    return value if isinstance(value, dict) else {}


def setup_phone(port: int, remote_file: Path = REMOTE_FILE) -> int:
    """Have Tailscale pass the page to your own devices, and allow only your account.

    `tailscale serve` gives this PC a private https address and hands requests for it to the
    page on 127.0.0.1. Nothing is opened on the router, the network or the firewall.
    """
    if shutil.which("tailscale") is None:
        print("Tailscale is not installed. Run these, then this again:", file=sys.stderr)
        print("  sudo pacman -S tailscale", file=sys.stderr)
        print("  sudo systemctl enable --now tailscaled", file=sys.stderr)
        print("  sudo tailscale up --hostname=mc --operator=$USER", file=sys.stderr)
        return 1
    status = tailscale("status", "--json")
    me = status.get("Self") or {}
    host = str(me.get("DNSName") or "").rstrip(".")
    user = (status.get("User") or {}).get(str(me.get("UserID"))) or {}
    login = str(user.get("LoginName") or "")
    if status.get("BackendState") != "Running" or not host or "@" not in login:
        print("Tailscale is not signed in on this PC. Run this, then this again:", file=sys.stderr)
        print("  sudo tailscale up --hostname=mc --operator=$USER", file=sys.stderr)
        return 1
    target = f"http://127.0.0.1:{port}"
    web = (tailscale("serve", "status", "--json").get("Web") or {}).get(f"{host}:443") or {}
    current = ((web.get("Handlers") or {}).get("/") or {}).get("Proxy")
    # Ours: this page now, or as an earlier --setup-phone left it (perhaps on another port).
    ours = current == target or (
        remote_file.exists() and str(current).startswith("http://127.0.0.1:")
    )
    if web and not ours:
        print(f"Tailscale already shows something else at https://{host}.", file=sys.stderr)
        print("Look at it with: tailscale serve status", file=sys.stderr)
        return 1
    # Not captured: the first time, it prints a link for turning HTTPS on, and waits.
    if subprocess.run(
        ["tailscale", "serve", "--bg", "--https=443", target], check=False
    ).returncode:
        print("Error: tailscale serve failed (its message is above).", file=sys.stderr)
        print("If it was refused: sudo tailscale set --operator=$USER", file=sys.stderr)
        return 1
    remote_file.parent.mkdir(parents=True, exist_ok=True)
    remote_file.touch(mode=0o600)
    remote_file.write_text(json.dumps({"host": host, "login": login}) + "\n")
    print(f"\nOn your phone, with Tailscale on, open: https://{host}")
    print(f"Only {login} can open it, and only over Tailscale.")
    print("The page must be running: ./docker.sh gui --install-service keeps it on.")
    return 0


def stop_page(_signal: int, _frame: Any) -> None:
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="./docker.sh gui",
        description=__doc__.splitlines()[0],
        epilog="--install-service runs it in the background, now and at every boot; "
        "--remove-service stops that.",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="default 8765")
    parser.add_argument(
        "--setup-phone", action="store_true", help="let your own phone open it, over Tailscale"
    )
    args = parser.parse_args()
    if args.setup_phone:
        return setup_phone(args.port)

    app = App(REPO_ROOT, args.port)
    Handler.app = app
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError as error:
        print(f"Error: can't listen on port {args.port}: {error}", file=sys.stderr)
        print("Is the page already running? Or pick another port with --port.", file=sys.stderr)
        return 1
    httpd.daemon_threads = True
    threading.Thread(target=app.collector.loop, daemon=True).start()
    threading.Thread(target=outside_loop, args=(app,), daemon=True).start()
    # How systemd stops it: end like Ctrl+C, so the log processes are stopped too.
    signal.signal(signal.SIGTERM, stop_page)
    print(f"Server page: http://localhost:{args.port}  (Ctrl+C to stop the page)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped the page. The servers, and any action still running, carry on.")
    finally:
        httpd.server_close()
        for process in list(app.log_processes):
            stop_process(process)
    return 0


if __name__ == "__main__":
    sys.exit(main())
