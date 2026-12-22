"""Every server's status, and this PC's, read every few seconds and kept for the page."""

from __future__ import annotations

import collections
import contextlib
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gui.rcon import Rcon, read_rcon_password
from gui.reading import (
    CpuMeter,
    conf_values,
    docker_state,
    folder_size,
    lan_address,
    level_name,
    list_backups,
    loader_of,
    memory_info,
    parse_bytes,
    parse_list,
    parse_time,
    ram_bytes,
    run_json,
)

POLL_SECONDS = 5
# An hour of graph points at one every POLL_SECONDS.
HISTORY_POINTS = 3600 // POLL_SECONDS
# World sizes are slow to add up for big worlds, so only every few minutes.
SIZE_SECONDS = 300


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
