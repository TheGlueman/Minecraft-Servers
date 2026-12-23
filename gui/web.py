"""The page's web server: its files, the API behind it, and who may use them."""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import mimetypes
import os
import queue
import re
import signal
import subprocess
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from gui.jobs import LOCKS_DIR, BusyError, Jobs
from gui.outside import Outside, is_public, outside_loop
from gui.phone import REMOTE_FILE, setup_phone
from gui.reading import clean, list_backups
from gui.status import Collector

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_PORT = 8765
# How often a live log with nothing new checks that the page is still open.
PING_SECONDS = 15
SERVER_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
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
        A link to the page itself, tapped in a chat or an email, is fine.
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
        if (
            self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none")
            and not self.link_to_page()
        ):
            self.error(HTTPStatus.FORBIDDEN, "Requests must come from the page itself.")
            return False
        return True

    def link_to_page(self) -> bool:
        """Whether this opens the page itself in a tab (not in a frame on another website)."""
        return (
            self.command == "GET"
            and urlsplit(self.path).path == "/"
            and self.headers.get("Sec-Fetch-Mode") == "navigate"
            and self.headers.get("Sec-Fetch-Dest") == "document"
        )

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


def stop_page(_signal: int, _frame: Any) -> None:
    raise KeyboardInterrupt


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="./docker.sh gui",
        description="A web page for the Docker servers: status, players, CPU and RAM, backups, "
        "log, console.",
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
    threading.Thread(target=outside_loop, args=(app.collector, app.outside), daemon=True).start()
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
