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

This file only starts it. The code is in the package around it:

    web.py       the web server: the page's files, its API, and who may use them
    status.py    every server's status, read every few seconds
    reading.py   the single readings status.py is made of
    rcon.py      the connection the player list comes over
    jobs.py      running docker.sh, one action at a time per server
    outside.py   the check from the internet
    phone.py     --setup-phone
    static/      the page itself
"""

import importlib
import sys
from pathlib import Path

if __name__ == "__main__":
    # It runs as "python3 -I", which doesn't look for modules in the script's folder.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    sys.exit(importlib.import_module("gui.web").main())
