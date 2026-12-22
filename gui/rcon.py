"""RCON: the console connection to a server, used for the player list."""

from __future__ import annotations

import contextlib
import socket
import struct
import threading
from pathlib import Path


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
