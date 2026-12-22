"""The check from the internet: whether players can reach a server from outside."""

from __future__ import annotations

import contextlib
import json
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from gui.status import Collector

# The check from the internet: run on its own every hour for a running server open to
# the network, and when asked.
OUTSIDE_SECONDS = 3600
STATUS_SERVICE = "https://api.mcsrvstat.us/3/"
PUBLIC_IP_SERVICE = "https://api.ipify.org"
DNS_ENV = Path.home() / ".config" / "minecraft-servers" / "dns.env"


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


def outside_loop(collector: Collector, outside: Outside) -> None:
    """Every few minutes: check from the internet any running public server not checked
    within the hour."""
    while True:
        time.sleep(60)
        for status in collector.snapshot()["servers"]:
            if status["state"] in ("running", "unhealthy") and is_public(status):
                with contextlib.suppress(TypeError, ValueError):
                    port = int(status["game_port"])
                    if outside.due(status["name"]):
                        outside.start(status["name"], port)
