"""gui/: reading status, RCON, the actions it runs, and the web API's guards.

Run with: python3 -I -m unittest discover -s tests -p 'test_*.py'   (or tests/run.sh)
Everything runs against throwaway folders, a fake docker.sh and a fake RCON server on
127.0.0.1: no containers, and the real servers are not touched.
"""

from __future__ import annotations

import contextlib
import http.client
import importlib
import io
import json
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from unittest import mock
from urllib.request import urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
# Loaded by name, once the path is set, so type checkers can't see its contents.
gui: Any = importlib.import_module("gui")
for _name in ("reading", "rcon", "status", "jobs", "outside", "phone", "web"):
    importlib.import_module(f"gui.{_name}")

FAKE_DOCKER_SH = """#!/usr/bin/env bash
printf 'args: %s\\n' "$*"
if [[ "${2:-}" == down ]]; then
    # As docker.sh does it: a foreground sleep, so Ctrl+C reaches it too.
    cancelled=false
    echo "1 player(s) online: warned them, stopping in 10 seconds (Ctrl+C to cancel)..."
    trap 'cancelled=true' INT
    sleep 10
    trap - INT
    if [[ "$cancelled" == true ]]; then
        echo "Shutdown cancelled"
        exit 0
    fi
    echo "Stopping"
fi
if [[ "${2:-}" == sync ]]; then
    read -r answer
    echo "answer=$answer"
fi
if [[ "${2:-}" == console ]]; then
    echo "reply to: $3"
fi
if [[ "${2:-}" == backup ]]; then
    exit 3
fi
if [[ "${2:-}" == logs ]]; then
    echo "[12:00:00] Done (3.2s)!"
    echo "line two"
fi
"""


def wait_for(check: Any, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.05)


class FakeRcon:
    """A tiny RCON server: password "pw"; answers "list" and counts connections."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        self.clients: list[socket.socket] = []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self) -> None:
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            self.clients.append(client)
            threading.Thread(target=self.handle, args=(client,), daemon=True).start()

    @staticmethod
    def packet(request_id: int, kind: int, body: str) -> bytes:
        payload = struct.pack("<ii", request_id, kind) + body.encode() + b"\0\0"
        return struct.pack("<i", len(payload)) + payload

    def handle(self, client: socket.socket) -> None:
        with client:
            try:
                while True:
                    head = client.recv(4)
                    if len(head) < 4:
                        return
                    (length,) = struct.unpack("<i", head)
                    data = b""
                    while len(data) < length:
                        data += client.recv(length - len(data))
                    request_id, kind = struct.unpack("<ii", data[:8])
                    body = data[8:-2].decode()
                    if kind == 3:
                        client.sendall(self.packet(request_id if body == "pw" else -1, 2, ""))
                    elif body == "list":
                        client.sendall(
                            self.packet(
                                request_id, 0, "There are 2 of a max of 8 players online: Alex, Sam"
                            )
                        )
                    else:
                        client.sendall(self.packet(request_id, 0, f"echo {body}"))
            except OSError:
                return

    def drop_clients(self) -> None:
        for client in self.clients:
            client.close()
        self.clients.clear()

    def close(self) -> None:
        self.drop_clients()
        # shutdown() first: on Linux close() alone leaves the port open while another
        # thread is waiting in accept().
        with contextlib.suppress(OSError):
            self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()


class TestParsing(unittest.TestCase):
    def test_list_replies(self) -> None:
        cases = {
            "There are 0 of a max of 20 players online: ": (0, 20, []),
            "There are 2 of a max of 8 players online: Alex, Sam": (2, 8, ["Alex", "Sam"]),
            "There are 1/20 players online:\nRedo3169": (1, 20, ["Redo3169"]),
            "§6There are §c1§6/§c20§6 players online:\n§fAlex": (1, 20, ["Alex"]),
            "Unknown command": (None, None, []),
        }
        for reply, expected in cases.items():
            with self.subTest(reply=reply):
                self.assertEqual(gui.reading.parse_list(reply), expected)

    def test_sizes(self) -> None:
        self.assertEqual(gui.reading.parse_bytes("6.886GiB / 31.26GiB"), int(6.886 * 1024**3))
        self.assertEqual(gui.reading.parse_bytes("512MiB / 1GiB"), 512 * 1024**2)
        self.assertEqual(gui.reading.parse_bytes("12kB"), 12000)
        self.assertIsNone(gui.reading.parse_bytes("--"))
        self.assertEqual(gui.reading.ram_bytes("6G"), 6 * 1024**3)
        self.assertEqual(gui.reading.ram_bytes("6144M"), 6144 * 1024**2)
        self.assertIsNone(gui.reading.ram_bytes("6 gigs"))

    def test_loader(self) -> None:
        self.assertEqual(
            gui.reading.loader_of("fabric-server-mc.26.3-loader.0.19.5.jar", ""), "Fabric"
        )
        self.assertEqual(
            gui.reading.loader_of("forge-1.7.10-10.13.4.1614-universal.jar", ""), "Forge"
        )
        self.assertEqual(
            gui.reading.loader_of("server.jar", "# Pack (Minecraft 1.21.1, neoforge 21.1.5).\n"),
            "NeoForge",
        )
        self.assertEqual(
            gui.reading.loader_of("server.jar", "# Pack (Minecraft 1.21.1, vanilla).\n"), "Vanilla"
        )
        self.assertEqual(gui.reading.loader_of("server.jar", ""), "Vanilla")

    def test_docker_state(self) -> None:
        def inspect(status: str, exit_code: int = 0, health: str | None = None) -> dict:
            state: dict[str, Any] = {"Status": status, "ExitCode": exit_code}
            if health:
                state["Health"] = {"Status": health}
            return {"State": state}

        self.assertEqual(gui.reading.docker_state(None), "stopped")
        self.assertEqual(
            gui.reading.docker_state(inspect("running", health="starting")), "starting"
        )
        self.assertEqual(gui.reading.docker_state(inspect("running", health="healthy")), "running")
        self.assertEqual(
            gui.reading.docker_state(inspect("running", health="unhealthy")), "unhealthy"
        )
        self.assertEqual(gui.reading.docker_state(inspect("restarting")), "restarting")
        self.assertEqual(gui.reading.docker_state(inspect("exited", 0)), "stopped")
        self.assertEqual(gui.reading.docker_state(inspect("exited", 143)), "stopped")
        self.assertEqual(gui.reading.docker_state(inspect("exited", 1)), "crashed")

    def test_times_and_text(self) -> None:
        self.assertAlmostEqual(
            gui.reading.parse_time("2026-12-19T16:49:39.098181569Z"), 1797698979.098181, places=3
        )
        self.assertIsNone(gui.reading.parse_time("0001-01-01T00:00:00Z"))
        self.assertEqual(gui.reading.clean("\x1b[32mDone\x1b[0m §aok\r"), "Done ok")

    def test_backups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for name, size in [
                ("s-20261101-010000-shutdown.tar.gz", 10),
                ("s-20261102-010000-shutdown.tar.gz", 20),
                ("s-20261103-010000-manual.tar.gz", 5),
                ("s-20261104-010000-shutdown.tar.gz.partial", 99),
                ("notes.txt", 1),
            ]:
                (folder / name).write_bytes(b"x" * size)
            found = gui.reading.list_backups(folder)
        self.assertEqual(found["shutdown"]["count"], 2)
        self.assertEqual(found["shutdown"]["newest"], "s-20261102-010000-shutdown.tar.gz")
        self.assertEqual(found["shutdown"]["newest_time"], "2026-11-02T01:00:00")
        self.assertEqual(found["shutdown"]["newest_size"], 20)
        self.assertEqual(found["manual"]["count"], 1)
        self.assertEqual(
            found["auto"], {"count": 0, "newest": None, "newest_time": None, "newest_size": None}
        )
        self.assertEqual(found["total_size"], 35)
        # Every backup, newest first, live ones marked (they have no Distant Horizons data).
        self.assertEqual(
            [(f["name"], f["live"], f["size"]) for f in found["files"]],
            [
                ("s-20261103-010000-manual.tar.gz", True, 5),
                ("s-20261102-010000-shutdown.tar.gz", False, 20),
                ("s-20261101-010000-shutdown.tar.gz", False, 10),
            ],
        )

    def test_dns_hostname(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / "dns.env"
            env.write_text("DNS_UPDATE_URL=https://x/?secret\nDNS_HOSTNAME='play.example.org'\n")
            self.assertEqual(gui.outside.dns_hostname(env), "play.example.org")
            env.write_text("DNS_HOSTNAME=$(rm -rf ~)\n")
            self.assertIsNone(gui.outside.dns_hostname(env))
            self.assertIsNone(gui.outside.dns_hostname(Path(tmp) / "missing.env"))

    def test_conf_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "server.conf"
            conf.write_text('NAME=a\nRAM_ALLOCATION=6G\nPROFILE_DIR="$HOME/x"\nJAVA_ARGS=(-Xfoo)\n')
            values = gui.reading.conf_values(conf)
        self.assertEqual(values["NAME"], "a")
        self.assertEqual(values["RAM_ALLOCATION"], "6G")
        self.assertEqual(values["PROFILE_DIR"], f"{Path.home()}/x")
        self.assertEqual(values["BIND_ADDRESS"], "")


FAKE_TAILSCALE = """#!/usr/bin/env bash
echo "$*" >>"$FAKE/calls"
case "$*" in
    "status --json") cat "$FAKE/status" ;;
    "serve status --json") cat "$FAKE/serve" ;;
    *) exit "$(cat "$FAKE/exit")" ;;
esac
"""


class TestSetupPhone(unittest.TestCase):
    """--setup-phone, with a fake tailscale command."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        script = self.folder / "tailscale"
        script.write_text(FAKE_TAILSCALE)
        script.chmod(0o755)
        path = f"{self.folder}:{os.environ['PATH']}"
        env = mock.patch.dict(os.environ, {"PATH": path, "FAKE": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.remote = self.folder / "config" / "gui-remote.json"
        self.signed_in("Running")
        (self.folder / "serve").write_text("{}")
        (self.folder / "exit").write_text("0")

    def signed_in(self, state: str) -> None:
        status = {
            "BackendState": state,
            "Self": {"DNSName": "mc.example.ts.net.", "UserID": 7},
            "User": {"7": {"LoginName": "me@example.org"}, "8": {"LoginName": "x@example.org"}},
        }
        (self.folder / "status").write_text(json.dumps(status))

    def served(self, target: str) -> None:
        handlers = {"Handlers": {"/": {"Proxy": target}}}
        (self.folder / "serve").write_text(json.dumps({"Web": {"mc.example.ts.net:443": handlers}}))

    def run_setup(self, port: int = 8765) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = gui.phone.setup_phone(port, self.remote)
        return code, out.getvalue()

    def test_sets_it_up(self) -> None:
        code, out = self.run_setup()
        self.assertEqual(code, 0)
        self.assertIn("https://mc.example.ts.net", out)
        calls = (self.folder / "calls").read_text().splitlines()
        self.assertEqual(calls[-1], "serve --bg --https=443 http://127.0.0.1:8765")
        self.assertEqual(
            json.loads(self.remote.read_text()),
            {"host": "mc.example.ts.net", "login": "me@example.org"},
        )
        self.assertEqual(self.remote.stat().st_mode & 0o777, 0o600)
        # Again, and on another port, once it is ours.
        self.served("http://127.0.0.1:8765")
        self.assertEqual(self.run_setup(8766)[0], 0)

    def test_not_signed_in(self) -> None:
        self.signed_in("NeedsLogin")
        code, out = self.run_setup()
        self.assertEqual(code, 1)
        self.assertIn("tailscale up", out)
        self.assertFalse(self.remote.exists())

    def test_leaves_something_else_alone(self) -> None:
        self.served("http://127.0.0.1:3000")
        code, out = self.run_setup()
        self.assertEqual(code, 1)
        self.assertIn("something else", out)
        self.assertNotIn("--bg", (self.folder / "calls").read_text())

    def test_serve_refused(self) -> None:
        (self.folder / "exit").write_text("1")
        self.assertEqual(self.run_setup()[0], 1)
        self.assertFalse(self.remote.exists())


class TestCollector(unittest.TestCase):
    def test_a_failed_conf_read_is_tried_again(self) -> None:
        repo = FakeRepo()
        try:
            conf = repo.root / "docker" / "servers" / "test-one" / "server.conf"
            good = conf.read_text()
            conf.write_text("exit 1\n")
            collector = gui.status.Collector(repo.root)
            collector.find_servers()
            self.assertEqual(collector.servers["test-one"].conf, {})
            conf.write_text(good)
            # Same mtime as the failed read is possible on a fast filesystem; the retry
            # must not depend on it changing.
            collector.find_servers()
            self.assertEqual(collector.servers["test-one"].conf["MC_VERSION"], "26.3")
        finally:
            repo.cleanup()


class TestOutside(unittest.TestCase):
    """The check from the internet, with the web services and DNS faked."""

    def setUp(self) -> None:
        self.saved = {n: getattr(gui.outside, n) for n in ("fetch", "resolve", "dns_hostname")}
        self.asked: list[str] = []
        self.reply: dict[str, Any] = {
            "online": True,
            "version": "1.7.10",
            "players": {"online": 2, "max": 20},
        }
        self.dns = ["203.0.113.5"]

        def fetch(url: str, timeout: float = 20) -> str:
            self.asked.append(url)
            if url == gui.outside.PUBLIC_IP_SERVICE:
                return "203.0.113.5\n"
            return json.dumps(self.reply)

        gui.outside.fetch = fetch
        gui.outside.resolve = lambda host: self.dns
        gui.outside.dns_hostname = lambda path=None: "play.example.org"

    def tearDown(self) -> None:
        for name, value in self.saved.items():
            setattr(gui.outside, name, value)

    def test_reachable(self) -> None:
        result = gui.outside.check_outside(25565)
        self.assertEqual(self.asked[-1], gui.outside.STATUS_SERVICE + "play.example.org:25565")
        self.assertTrue(result["online"])
        self.assertEqual(
            (result["version"], result["players"], result["max_players"]), ("1.7.10", 2, 20)
        )
        self.assertFalse(result["dns_mismatch"])

    def test_not_reachable_and_dns_behind(self) -> None:
        self.reply = {"online": False, "debug": {"cachehit": True, "cachetime": 1000}}
        self.dns = ["198.51.100.1"]
        result = gui.outside.check_outside(25565)
        self.assertFalse(result["online"])
        self.assertTrue(result["dns_mismatch"])
        self.assertEqual(result["measured"], 1000)

    def test_no_dns_name_tests_the_public_ip(self) -> None:
        gui.outside.dns_hostname = lambda path=None: None
        result = gui.outside.check_outside(25566)
        self.assertEqual(result["address"], "203.0.113.5:25566")
        self.assertNotIn("dns_mismatch", result)

    def test_service_down(self) -> None:
        def broken(url: str, timeout: float = 20) -> str:
            raise OSError("no route")

        gui.outside.fetch = broken
        result = gui.outside.check_outside(25565)
        self.assertIn("could not be asked", result["error"])
        gui.outside.dns_hostname = lambda path=None: None
        self.assertIn("public IP", gui.outside.check_outside(25565)["error"])

    def test_due_once_an_hour(self) -> None:
        outside = gui.outside.Outside()
        self.assertTrue(outside.due("a"))
        self.assertTrue(outside.start("a", 25565))
        wait_for(lambda: not outside.view("a")["checking"])
        self.assertTrue(outside.view("a")["last"]["online"])
        self.assertFalse(outside.due("a"))
        outside.results["a"]["checked"] -= gui.outside.OUTSIDE_SECONDS
        self.assertTrue(outside.due("a"))


class TestRcon(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FakeRcon()

    def tearDown(self) -> None:
        self.server.close()

    def test_one_connection_for_many_commands(self) -> None:
        client = gui.rcon.Rcon(self.server.port, "pw")
        self.assertEqual(
            client.command("list"), "There are 2 of a max of 8 players online: Alex, Sam"
        )
        self.assertEqual(client.command("say hi"), "echo say hi")
        self.assertEqual(self.server.connections, 1)
        client.close()

    def test_reconnects_when_the_link_drops(self) -> None:
        client = gui.rcon.Rcon(self.server.port, "pw")
        client.command("list")
        self.server.drop_clients()
        self.assertEqual(client.command("say again"), "echo say again")
        self.assertEqual(self.server.connections, 2)
        client.close()

    def test_wrong_password(self) -> None:
        client = gui.rcon.Rcon(self.server.port, "nope")
        with self.assertRaises(PermissionError):
            client.command("list")

    def test_nothing_listening(self) -> None:
        port = self.server.port
        self.server.close()
        with self.assertRaises(OSError):
            gui.rcon.Rcon(port, "pw", timeout=1).command("list")


class FakeRepo:
    """A throwaway repo: docker/servers/test-one/server.conf and a fake docker.sh."""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        server = self.root / "docker" / "servers" / "test-one"
        (server / "data").mkdir(parents=True)
        (server / "backups").mkdir()
        (server / "server.conf").write_text(
            "NAME=test-one\nMC_VERSION=26.3\nJAR_FILE=fabric-server.jar\nRAM_ALLOCATION=2G\n"
            "GAME_PORT=25590\nRCON_PORT=25591\n"
        )
        script = self.root / "docker.sh"
        script.write_text(FAKE_DOCKER_SH)
        script.chmod(0o755)

    def cleanup(self) -> None:
        self.tmp.cleanup()


class TestJobs(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FakeRepo()
        self.done = threading.Event()
        self.jobs = gui.jobs.Jobs(
            self.repo.root / "docker.sh", self.done.set, self.repo.root / "locks"
        )

    def tearDown(self) -> None:
        self.repo.cleanup()

    def finished(self, job: Any) -> Any:
        wait_for(lambda: self.jobs.get(job.id).returncode is not None)
        return self.jobs.get(job.id)

    def test_runs_docker_sh_and_keeps_its_output(self) -> None:
        job = self.finished(self.jobs.start("test-one", "Start", ["test-one", "up", "-d"]))
        self.assertEqual(job.returncode, 0)
        self.assertEqual(job.lines, ["args: test-one up -d"])
        self.assertTrue(self.done.is_set())
        self.assertEqual(job.view(1)["lines"], [])

    def test_failure_code_is_kept(self) -> None:
        job = self.finished(self.jobs.start("test-one", "Backup", ["test-one", "backup"]))
        self.assertEqual(job.returncode, 3)

    def test_sync_answer_goes_to_stdin(self) -> None:
        job = self.finished(self.jobs.start("test-one", "Sync", ["test-one", "sync"], stdin="y\n"))
        self.assertIn("answer=y", job.lines)

    def test_one_action_at_a_time_per_server(self) -> None:
        job = self.jobs.start("test-one", "Stop", ["test-one", "down"])
        wait_for(lambda: self.jobs.get(job.id).cancellable)
        with self.assertRaises(gui.jobs.BusyError):
            self.jobs.start("test-one", "Start", ["test-one", "up", "-d"])
        other = self.finished(self.jobs.start("other", "Start", ["other", "up", "-d"]))
        self.assertEqual(other.returncode, 0)
        self.assertTrue(self.jobs.cancel(job.id))
        self.finished(job)

    def test_cancel_only_during_the_warning(self) -> None:
        job = self.jobs.start("test-one", "Stop", ["test-one", "down"])
        wait_for(lambda: self.jobs.get(job.id).cancellable)
        self.assertTrue(self.jobs.cancel(job.id))
        job = self.finished(job)
        self.assertIn("Shutdown cancelled", job.lines)
        self.assertNotIn("Stopping", job.lines)
        self.assertFalse(self.jobs.cancel(job.id))

    def test_cancel_closes_before_the_warning_ends(self) -> None:
        old = gui.jobs.CANCEL_SECONDS
        gui.jobs.CANCEL_SECONDS = 0.3
        try:
            job = self.jobs.start("test-one", "Stop", ["test-one", "down"])
            wait_for(lambda: self.jobs.get(job.id).cancellable)
            time.sleep(0.5)
            self.assertFalse(self.jobs.get(job.id).cancellable)
            self.assertFalse(self.jobs.cancel(job.id))
        finally:
            gui.jobs.CANCEL_SECONDS = old
            with contextlib.suppress(ProcessLookupError):
                os.killpg(job.process.pid, signal.SIGKILL)
            self.finished(job)

    def test_an_action_outlives_the_page(self) -> None:
        """A page killed mid-action: the action finishes, and a new page sees it is busy."""
        marker = self.repo.root / "finished"
        (self.repo.root / "docker.sh").write_text(
            f"#!/bin/bash\nexec 9>/dev/null\nfor i in 1 2 3 4; do echo $i; sleep 0.3; done\n"
            f"touch '{marker}'\n"
        )
        page = (
            "import os, sys, time\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
            "from gui.jobs import Jobs\nroot = Path(sys.argv[2])\n"
            "jobs = Jobs(root / 'docker.sh', print, root / 'locks')\n"
            "job = jobs.start('test-one', 'Restore', ['test-one'])\n"
            "while not job.lines: time.sleep(0.01)\nos._exit(0)\n"
        )
        subprocess.run(
            [sys.executable, "-B", "-c", page, str(REPO_ROOT), str(self.repo.root)], check=True
        )
        self.assertFalse(marker.exists())
        with self.assertRaisesRegex(gui.jobs.BusyError, "before the page was restarted"):
            self.jobs.start("test-one", "Start", ["test-one"])
        self.assertIsNone(self.jobs.busy("test-one"))
        wait_for(marker.exists)
        time.sleep(0.1)
        self.finished(self.jobs.start("test-one", "Start", ["test-one"]))

    def test_a_job_that_cannot_start_frees_the_server(self) -> None:
        (self.repo.root / "docker.sh").chmod(0o644)
        with self.assertRaises(OSError):
            self.jobs.start("test-one", "Start", ["test-one", "up", "-d"])
        (self.repo.root / "docker.sh").chmod(0o755)
        self.assertIsNone(self.jobs.busy("test-one"))
        self.finished(self.jobs.start("test-one", "Start", ["test-one", "up", "-d"]))

    def test_no_cancel_outside_the_warning(self) -> None:
        job = self.finished(self.jobs.start("test-one", "Start", ["test-one", "up", "-d"]))
        self.assertFalse(self.jobs.cancel(job.id))
        self.assertFalse(self.jobs.cancel("no-such-job"))


class TestWeb(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = FakeRepo()

        # A subclass per test, given its app once the port (picked by the system) is known.
        class Handler(gui.web.Handler):
            pass

        # gui is imported by name (typed Any), so say what the class is.
        handler = cast("type[BaseHTTPRequestHandler]", Handler)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        app = gui.web.App(self.repo.root, self.port, self.repo.root / "locks")
        app.collector.find_servers()
        Handler.app = app
        self.app = app
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.repo.cleanup()

    def request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        sent = {"Host": f"localhost:{self.port}", **(headers or {})}
        if method == "POST":
            sent.setdefault("X-Minecraft-GUI", "1")
            sent["Content-Type"] = "application/json"
        connection.request(method, path, json.dumps(body or {}) if method == "POST" else None, sent)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        try:
            return response.status, json.loads(data)
        except ValueError:
            return response.status, data.decode("utf-8", "replace")

    def test_page_and_files(self) -> None:
        status, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("<title>Minecraft Servers</title>", body)
        self.assertEqual(self.request("GET", "/static/..%2fapp.py")[0], 404)
        self.assertEqual(self.request("GET", "/static/../app.py")[0], 404)
        self.assertEqual(self.request("GET", "/nope")[0], 404)

    def test_the_page_can_load_every_script(self) -> None:
        """Browsers refuse a module that is missing or not sent as JavaScript."""
        _, page = self.request("GET", "/")
        waiting = re.findall(r'<script type="module" src="/static/([^"]+)"', page)
        self.assertEqual(waiting, ["app.js"])
        loaded = set()
        while waiting:
            name = waiting.pop()
            if name in loaded:
                continue
            loaded.add(name)
            with urlopen(f"http://localhost:{self.port}/static/{name}", timeout=10) as response:
                self.assertIn("text/javascript", response.headers["Content-Type"])
                script = response.read().decode()
            waiting += re.findall(r'from "\./([^"]+)"', script)
        files = {p.name for p in (REPO_ROOT / "gui" / "static").glob("*.js")}
        self.assertEqual(loaded, files)

    def test_only_localhost_names(self) -> None:
        status, _ = self.request("GET", "/api/state", headers={"Host": f"evil.example:{self.port}"})
        self.assertEqual(status, 403)
        self.assertEqual(
            self.request("GET", "/api/state", headers={"Host": f"127.0.0.1:{self.port}"})[0], 200
        )

    def allow_phone(self) -> dict[str, str]:
        """As --setup-phone leaves it; returns what Tailscale's proxy sends for that account."""
        self.app.remote_file = self.repo.root / "gui-remote.json"
        self.app.remote_file.write_text('{"host": "mc.example.ts.net", "login": "me@example.org"}')
        return {
            "Host": "mc.example.ts.net",
            "X-Forwarded-For": "100.64.0.2",
            "Tailscale-User-Login": "me@example.org",
        }

    def test_phone_over_tailscale(self) -> None:
        phone = self.allow_phone()
        self.assertEqual(self.request("GET", "/", headers=phone)[0], 200)
        self.assertEqual(self.request("GET", "/api/state", headers=phone)[0], 200)
        origin = {**phone, "Origin": "https://mc.example.ts.net"}
        start = {"action": "start"}
        self.assertEqual(self.request("POST", "/api/action/test-one", start, origin)[0], 200)
        for bad in ("https://evil.example", "http://mc.example.ts.net", "http://localhost:8765"):
            headers = {**phone, "Origin": bad}
            self.assertEqual(self.request("POST", "/api/action/test-one", start, headers)[0], 403)
        # The PC itself still gets in as before.
        self.assertEqual(self.request("GET", "/api/state")[0], 200)

    def test_only_your_tailscale_account(self) -> None:
        phone = self.allow_phone()
        local = f"localhost:{self.port}"
        nobody = {k: v for k, v in phone.items() if k != "Tailscale-User-Login"}
        for headers in (
            {**phone, "Tailscale-User-Login": "friend@example.org"},
            nobody,
            # The Host is the sender's own claim: saying "localhost" must not skip the check.
            {**phone, "Tailscale-User-Login": "friend@example.org", "Host": local},
            {**nobody, "Host": local},
            {**phone, "Host": "other.example.ts.net"},
        ):
            self.assertEqual(self.request("GET", "/api/state", headers=headers)[0], 403, headers)
        # Not set up (or a damaged file): nobody.
        self.app.remote_file.write_text("{")
        self.assertEqual(self.request("GET", "/", headers=phone)[0], 403)
        self.app.remote_file.unlink()
        self.assertEqual(self.request("GET", "/", headers=phone)[0], 403)

    def test_installable(self) -> None:
        status, manifest = self.request("GET", "/static/manifest.webmanifest")
        self.assertEqual(status, 200)
        for icon in manifest["icons"]:
            self.assertEqual(self.request("GET", icon["src"])[0], 200)

    def test_no_api_for_other_websites(self) -> None:
        cross = {"Sec-Fetch-Site": "cross-site"}
        self.assertEqual(self.request("GET", "/api/state", headers=cross)[0], 403)
        self.assertEqual(self.request("GET", "/api/log/test-one", headers=cross)[0], 403)
        self.assertEqual(
            self.request("GET", "/api/state", headers={"Sec-Fetch-Site": "same-origin"})[0], 200
        )

    def test_a_link_on_another_website_opens_the_page(self) -> None:
        link = {
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        }
        self.assertEqual(self.request("GET", "/", headers=link)[0], 200)
        # Only the page itself, and only in a tab of its own.
        self.assertEqual(self.request("GET", "/api/log/test-one", headers=link)[0], 403)
        self.assertEqual(self.request("POST", "/", headers=link)[0], 403)
        frame = {**link, "Sec-Fetch-Dest": "iframe"}
        self.assertEqual(self.request("GET", "/", headers=frame)[0], 403)
        fetched = {**link, "Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Dest": "empty"}
        self.assertEqual(self.request("GET", "/", headers=fetched)[0], 403)

    def test_log_stream(self) -> None:
        status, body = self.request("GET", "/api/log/test-one")
        self.assertEqual(status, 200)
        self.assertIn('data: "[12:00:00] Done (3.2s)!"', body)
        self.assertIn('data: "line two"', body)
        self.assertTrue(body.rstrip().endswith("event: end\ndata: {}"))
        wait_for(lambda: not self.app.log_processes)

    def test_bad_numbers(self) -> None:
        status, job = self.request("POST", "/api/action/test-one", {"action": "start"})
        self.assertEqual(status, 200)
        self.assertEqual(self.request("GET", f"/api/job/{job['id']}?after=abc")[0], 200)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.putrequest("POST", "/api/action/test-one", skip_host=True)
        connection.putheader("Host", f"localhost:{self.port}")
        connection.putheader("X-Minecraft-GUI", "1")
        connection.putheader("Content-Length", "x")
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 400)
        connection.close()
        wait_for(lambda: self.app.jobs.busy("test-one") is None)

    def test_changes_only_from_the_page(self) -> None:
        path = "/api/action/test-one"
        self.assertEqual(
            self.request("POST", path, {"action": "start"}, {"X-Minecraft-GUI": ""})[0], 403
        )
        status, _ = self.request(
            "POST", path, {"action": "start"}, {"Origin": "http://evil.example"}
        )
        self.assertEqual(status, 403)
        status, _ = self.request(
            "POST", path, {"action": "start"}, {"Origin": f"http://localhost:{self.port}"}
        )
        self.assertEqual(status, 200)

    def test_action_runs_docker_sh(self) -> None:
        status, job = self.request("POST", "/api/action/test-one", {"action": "start"})
        self.assertEqual(status, 200)
        wait_for(lambda: self.request("GET", f"/api/job/{job['id']}")[1]["done"])
        _, view = self.request("GET", f"/api/job/{job['id']}")
        self.assertEqual(view["lines"], ["args: test-one up -d"])
        self.assertEqual(view["returncode"], 0)

    def test_restore(self) -> None:
        backups = self.repo.root / "docker" / "servers" / "test-one" / "backups"
        (backups / "test-one-20261101-010000-shutdown.tar.gz").write_bytes(b"x")
        status, job = self.request(
            "POST",
            "/api/action/test-one",
            {
                "action": "restore",
                "backup": "test-one-20261101-010000-shutdown.tar.gz",
                "start": True,
            },
        )
        self.assertEqual(status, 200)
        wait_for(lambda: self.request("GET", f"/api/job/{job['id']}")[1]["done"])
        _, view = self.request("GET", f"/api/job/{job['id']}")
        self.assertEqual(
            view["lines"],
            ["args: test-one restore test-one-20261101-010000-shutdown.tar.gz --start"],
        )
        status, job = self.request(
            "POST",
            "/api/action/test-one",
            {
                "action": "restore",
                "backup": "test-one-20261101-010000-shutdown.tar.gz",
                "no_backup": True,
            },
        )
        wait_for(lambda: self.request("GET", f"/api/job/{job['id']}")[1]["done"])
        self.assertEqual(
            self.request("GET", f"/api/job/{job['id']}")[1]["lines"],
            ["args: test-one restore test-one-20261101-010000-shutdown.tar.gz --no-backup"],
        )
        # Only a backup that is there, by its exact name.
        for bad in ["test-one-20261102-010000-shutdown.tar.gz", "../x.tar.gz", "--start", ""]:
            status, _ = self.request(
                "POST", "/api/action/test-one", {"action": "restore", "backup": bad}
            )
            self.assertEqual(status, 400, bad)

    def test_outside_only_for_public_servers(self) -> None:
        self.app.collector.collect()
        _, state = self.request("GET", "/api/state")
        server = state["servers"][0]
        self.assertFalse(server["public"])
        self.assertEqual(server["outside"], {"checking": False, "last": None})
        self.assertEqual(self.request("POST", "/api/outside/test-one")[0], 400)

    def test_bad_requests(self) -> None:
        self.assertEqual(
            self.request("POST", "/api/action/test-one", {"action": "explode"})[0], 400
        )
        self.assertEqual(self.request("POST", "/api/action/nope", {"action": "start"})[0], 404)
        self.assertEqual(self.request("GET", "/api/job/nope")[0], 404)
        self.assertEqual(self.request("GET", "/api/history/nope")[0], 404)
        self.assertEqual(self.request("POST", "/api/command/test-one", {"command": ""})[0], 400)
        self.assertEqual(self.request("POST", "/api/command/test-one", {"command": "a\nb"})[0], 400)

    def test_console_command(self) -> None:
        status, result = self.request("POST", "/api/command/test-one", {"command": "/say hi"})
        self.assertEqual(status, 200)
        self.assertIn("reply to: say hi", result["output"])
        self.assertTrue(result["ok"])

    def test_console_stop_is_a_full_shutdown(self) -> None:
        status, job = self.request("POST", "/api/command/test-one", {"command": "stop"})
        self.assertEqual(status, 200)
        self.assertEqual(job["title"], "Stop (with backup)")
        wait_for(lambda: self.app.jobs.get(job["id"]).cancellable)
        self.assertEqual(self.request("POST", "/api/command/test-one", {"command": "list"})[0], 409)
        self.assertEqual(self.request("POST", "/api/action/test-one", {"action": "start"})[0], 409)
        self.assertEqual(
            self.request("POST", f"/api/cancel/{job['id']}", {})[1], {"cancelled": True}
        )
        wait_for(lambda: self.app.jobs.get(job["id"]).returncode is not None)

    def test_new_server_checks(self) -> None:
        good = {"name": "my-server", "instance": "/some/instance", "ram": "8G"}
        self.assertEqual(self.request("POST", "/api/new", {**good, "name": "My Server"})[0], 400)
        self.assertEqual(self.request("POST", "/api/new", {**good, "name": "../x"})[0], 400)
        self.assertEqual(self.request("POST", "/api/new", {**good, "instance": ""})[0], 400)
        self.assertEqual(self.request("POST", "/api/new", {**good, "ram": "lots"})[0], 400)
        status, job = self.request("POST", "/api/new", {**good, "no_mods": True})
        self.assertEqual(status, 200)
        wait_for(lambda: self.app.jobs.get(job["id"]).returncode is not None)
        self.assertEqual(
            self.app.jobs.get(job["id"]).lines,
            ["args: new my-server /some/instance --ram 8G --no-mods"],
        )


if __name__ == "__main__":
    unittest.main()
