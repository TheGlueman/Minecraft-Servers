"""--setup-phone: opening the page from your own phone, through Tailscale's proxy."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# Who may open the page over Tailscale: written by --setup-phone. Outside the repo, since it
# holds the account's email address.
REMOTE_FILE = Path.home() / ".config" / "minecraft-servers" / "gui-remote.json"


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
