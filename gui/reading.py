"""Reading one thing at a time: a server.conf, folder sizes, backups, Docker, this PC.

Nothing here keeps state or changes a server; status.py puts the pieces together.
"""

from __future__ import annotations

import contextlib
import json
import re
import socket
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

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
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")
# Minecraft's own colour codes (section sign and one character).
MC_COLOURS = re.compile(r"§.")


def clean(text: str) -> str:
    return MC_COLOURS.sub("", ANSI.sub("", text))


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
