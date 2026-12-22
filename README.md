# Minecraft Servers

Modded Minecraft servers in Docker, each made from a Modrinth or CurseForge instance and
run with one script, `./docker.sh`: a live console, clean shutdowns, daily and shutdown
backups, crash restarts and mod sync from the launcher. (The two original servers also
still run with the legacy `run.sh` scripts in `legacy/`.)

## What you need

On Linux:

- **Docker** with the Compose plugin, and your user allowed to use it:
  `sudo usermod -aG docker $USER`, then log out and back in. Check with
  `docker compose version`.
- **Python 3.11 or newer** (`python3 --version`); nothing to install with pip.
- **git**, **bash**, and the usual tools (`tar`, `flock`, `find`): already on most
  distributions.
- **The Modrinth App or CurseForge**, with the instance (modpack) you want to host
  installed. Other launchers work too: give the instance folder and its versions by hand.
- An internet connection when making a server (it downloads the server jar and asks
  Modrinth which mods are client-only).

Only needed to change the code here: pre-commit and the linters it runs (see the top of
`.pre-commit-config.yaml`).

## Quick setup

```sh
git clone <this repo> Minecraft-Servers
cd Minecraft-Servers

# Make a server from an instance, by its name in the launcher (or a path to its folder).
./docker.sh new my-server "My Modpack"

# Check its settings: RAM (default 8G), ports, ADMIN_NAME (who players should tell
# about a failed backup).
nano docker/servers/my-server/server.conf

# Start it: you see the live log and can type server commands. Ctrl+C stops it with a
# backup; Ctrl+D leaves it running in the background.
./docker.sh my-server up
```

`new` reads the instance's Minecraft version and loader (Fabric, Forge, NeoForge or
vanilla), downloads the right server jar from the official source, picks the Java
version and free ports, and copies the mods and configs (leaving out client-only mods).
Options: `--no-mods`, `--ram 6G`, and `--mc-version`/`--loader`/`--loader-version` for
instances it can't read. If something fails, it removes what it made.

Players on the same PC join at `localhost:<GAME_PORT>` (shown by `new`, and in
`server.conf`). For other computers on your network, set `BIND_ADDRESS=0.0.0.0` in
`server.conf` and join at this PC's address; from the internet you also need to forward
that port on your router. If a mod still breaks the server because it is client-only,
add it to `SYNC_EXCLUDE` in `server.conf` and delete it from `data/mods/`.

Or do it all from a web page: `./docker.sh gui`, then open <http://localhost:8765>
(see [The server page](#the-server-page)).

All the commands (`down`, `backup`, `restart`, `status`, `sync`, ...) are in
[Docker servers](#docker-servers) below. The `emily-server` and `hbm-server` folders
are this repo's own servers (settings only; worlds aren't in git): delete them from
`docker/servers/` if you don't want them.

## This PC's servers

The originals run with the legacy `run.sh` scripts in `legacy/`; Docker copies of both
run through `./docker.sh`.

| Server | Folder | Loader | Java | Port | Connect with |
| --- | --- | --- | --- | --- | --- |
| Emily | `legacy/Emily-Server/` | Fabric 26.3 | 25 | 25566 | `TFSMinecraft.chickenkiller.com:25566` |
| HBM Space | `legacy/HBM-Space-Server-3/` | Forge 1.7.10 | 8 | 25565 | `TFSMinecraft.chickenkiller.com` |

## Servers started with run.sh (Emily, HBM)

The server runs in your terminal, so that window is both the log and the console.

| To | Do this |
| --- | --- |
| Start | `./legacy/scripts/run.sh emily` (or `hbm`) |
| See the logs | Watch that terminal, or `tail -f legacy/Emily-Server/logs/latest.log` from elsewhere |
| Run a console command | Type it into that terminal, without a `/` (e.g. `list`, `say hi`) |
| Shut down | Type `stop`, or press Ctrl+C. It saves, stops, then backs up the world |
| Back up | Happens on every shutdown you ask for (never after a crash). For a stopped server: `./legacy/scripts/backup.sh legacy/Emily-Server` |

Other options:

```sh
./legacy/scripts/run.sh emily --check       # check Java and the JAR without starting
./legacy/scripts/run.sh emily --no-backup   # don't back up when it stops
./scripts/sync-mods.py emily --dry-run      # what a mod/config sync would change
./scripts/sync-mods.py emily                # sync mods and configs from the client profile
```

See [legacy/README.md](legacy/README.md) for the run.sh scripts and
[scripts/README.md](scripts/README.md) for mod sync and the DNS updater setup.

## Docker servers

Docker copies of both servers use the same ports as the legacy ones, so players join
at the same addresses. Run either the legacy or the Docker copy of a server, never both
(the second one can't get the port). The real `legacy/Emily-Server/` and
`legacy/HBM-Space-Server-3/` are untouched.

| Name | Copy of | Join at (here) | Join at (players) |
| --- | --- | --- | --- |
| `emily-server` | Emily (Fabric 26.3, Java 25) | `localhost:25566` | `TFSMinecraft.chickenkiller.com:25566` |
| `hbm-server` | HBM Space (Forge 1.7.10, Java 8) | `localhost:25565` | `TFSMinecraft.chickenkiller.com` |

Everything goes through `docker.sh` in the repo root: `./docker.sh <name> <command>`.

| To | Do this |
| --- | --- |
| Start | `./docker.sh emily-server up`: shows the live log, and you type server commands into it, like `run.sh` |
| Start in the background | `./docker.sh emily-server up -d` |
| Shut down | Ctrl+C or type `stop` in the `up` view, or `./docker.sh emily-server down`: warns players 10 seconds ahead (only if anyone is on; Ctrl+C again cancels), stops, then makes a full backup |
| Leave it running | Ctrl+D in the `up` view, or just close the window |
| Get back to it | `./docker.sh emily-server attach` |
| See the logs | `./docker.sh emily-server logs` (Ctrl+C only stops watching) |
| Run a console command | Type it in the `up`/`attach` view, or `./docker.sh emily-server console` (commands, no log), or one command: `./docker.sh emily-server console say hi` |
| Back up while running | `./docker.sh emily-server backup` (players stay on) |
| Restart | `./docker.sh emily-server restart`: shut down with a backup, then start in the background |
| Check on it | `./docker.sh emily-server status`: running or not, players, latest backups |
| Update mods and configs | `./docker.sh emily-server sync --dry-run`, then `sync` (only while it is stopped) |
| Put a backup back | `./docker.sh emily-server restore emily-server-20261115-194927-shutdown.tar.gz` (see below) |

Options: `up --no-restart` (don't restart after a crash), `down --now` (skip the
warning), `down --no-backup`.

After a crash Docker restarts the server, up to 3 times. Stopping it yourself never
triggers a restart.

Only one of `up`, `down`, `restart`, `restore` and `sync` works on a server at a time,
whether from a terminal or the server page: a second one says the server is busy and does
nothing.

Backups go in `docker/servers/<name>/backups/`, named by kind, keeping the newest 10
of each kind:

- `…-auto.tar.gz`: live, every 24h of uptime (without Distant Horizons)
- `…-manual.tar.gz`: live, from `backup` (without Distant Horizons)
- `…-shutdown.tar.gz`: full, made while the server is off after a shutdown
- `…-prerestore.tar.gz`: full, made by `restore` just before it (the newest 5 are kept)

Players see backup start/finish/failure messages in chat. A crash never triggers a
backup. No backup has the mod jars, logs or cache.

`restore BACKUP` puts one of these back (give the file name). A running server is
stopped first (players get the 10-second warning) and backed up as it is now, then
started again. A stopped one is backed up too unless you add `--no-backup`, and stays
stopped unless you add `--start`. `data/` then becomes exactly what the backup holds:
anything made since is gone. The mod jars, logs and cache stay as they are now, and so
does Distant Horizons' database for a live backup (it isn't in one), so the far terrain
may show newer land until players go near it. The backup is unpacked beside `data/`
first, so a damaged one changes nothing. Putting the `-prerestore` backup back undoes a
restore.

### The server page

`./docker.sh gui` runs a web page for all the Docker servers at <http://localhost:8765>
(`--port` to change it) until you press Ctrl+C. Stopping the page leaves the servers, and
any action already running, alone.

- **Every server at a glance:** running, starting, crashed or stopped; players online
  and their names; CPU and RAM; uptime; version; address; the last backup.
- **A page per server:** graphs of CPU, RAM and players over the last hour (kept while
  the page runs), world and backup sizes, each kind of backup, and the live log with a
  box for server commands.
- **This PC:** CPU, RAM, swap and free disk at the top.
- **Actions:** start, stop (with a backup, now, or without one), restart, backup now,
  sync mods (shows the plan, then asks before applying it) and new server (pick an
  instance from the launchers). Each one runs `docker.sh`, exactly as on the command
  line, and shows its output live; a shutdown's 10-second warning can be cancelled.
- **Restore…** (on a server's page): pick any backup and put it back, as `restore`
  above. For a stopped server: back up first or not, and start it after or not.
- **On a phone** it switches to one column with bigger buttons, and running actions become
  a bar at the bottom: tap it to open.
- **From the internet:** for a server open to the network (`BIND_ADDRESS=0.0.0.0`),
  whether players can reach it from outside. It asks
  [mcsrvstat.us](https://mcsrvstat.us), a public status service, to connect to the DNS
  name from the DNS updater (`DNS_HOSTNAME` in `~/.config/minecraft-servers/dns.env`),
  or to the public IP if there is none, and warns if that name doesn't point to this
  network's public IP. On a click, and every hour while the server runs and the page is
  open; that sends the address and port to mcsrvstat.us.

It only listens on this PC (127.0.0.1) and has no login, so nothing else on your
network can open it. The one other way in is your own phone, over Tailscale: see below.

#### Keeping it running

`./docker.sh gui` runs the page in the terminal. To keep it in the background, now and
every time the PC starts:

```bash
./docker.sh gui --install-service
```

`--remove-service` stops that again. While the service runs, `./docker.sh gui` only says
so. `./docker.sh dns` (the DNS updater, see [scripts/README.md](scripts/README.md)) takes
the same two options.

It is a systemd user service, `~/.config/systemd/user/minecraft-gui.service`, made from
`scripts/systemd/minecraft-gui.service` with this folder's path filled in. If you move
this folder, remove the service and install it again. After changing `gui/app.py`:
`systemctl --user restart minecraft-gui`. Stopping or restarting it never interrupts a
backup, restore or shutdown it had started; only that action's output is lost from the
page. Its messages: `journalctl --user -u minecraft-gui`.

#### On your phone, from anywhere

[Tailscale](https://tailscale.com) is a private VPN between your own devices. It passes
the page from this PC to your phone; nothing is opened on the router, the home network
or the firewall. It is free for personal use.

On the PC, once:

1. Install Tailscale, start it, and sign in with the link it prints (`mc` is the name
   the PC gets):

   ```bash
   sudo pacman -S tailscale
   sudo systemctl enable --now tailscaled
   sudo tailscale up --hostname=mc --operator=$USER
   ```

2. Share the page with your own account. The first time, this prints a link for turning
   on HTTPS: open it, agree, and it carries on. It ends with the address for the phone.

   ```bash
   ./docker.sh gui --setup-phone
   ```

3. Keep the page running: `./docker.sh gui --install-service`.

On the phone (Android):

1. Install **Tailscale** from the Play Store and open it.
2. Sign in with the **same account** as on the PC, and agree to the VPN connection
   Android asks about. The PC, `mc`, shows in the list.
3. Open the address from step 2 above in Chrome: `https://mc.<your-network>.ts.net`.
4. For an icon on the home screen: Chrome's **⋮** menu, **Add to home screen**, then
   **Install** if it offers that.
5. To have it always ready: Android's **Settings**, **Network & internet**, **VPN**, the
   gear next to Tailscale, **Always-on VPN**. Leave "Block connections without VPN" off.

The PC has to be on and awake. If the page doesn't open:

- Tailscale is off on the phone, or signed in to another account.
- "This Tailscale account or address may not open this page": run `--setup-phone` again
  (also after renaming the PC in Tailscale).
- A 502 error: the page isn't running on the PC.

How it is kept private: only devices on your Tailscale network can reach the address, and
the page also checks that the request comes from your account (saved in
`~/.config/minecraft-servers/gui-remote.json`), so a device you share the PC with doesn't
get in. The phone can do everything the PC can, so keep its screen lock on, and if you
lose it, remove it at <https://login.tailscale.com/admin/machines>. The name
`mc.<your-network>.ts.net` is listed in public certificate logs; it only shows that the
name exists. To undo it all: `tailscale serve --https=443 off`, and delete that file.

### How a Docker server is put together

Each server is just a folder, `docker/servers/<name>/`, holding:

- `server.conf`: its settings: Java image, Minecraft version, jar, RAM, Java flags,
  ports, mod sync settings, and optionally the address the game port listens on
  (`BIND_ADDRESS`, default `127.0.0.1`) and who to tell about a failed backup
  (`ADMIN_NAME`) (in git)
- `data/`: its files: world, mods, configs, jar and `server.properties` (only the
  small hand-edited files are in git)
- `backups/`: its world backups, and the mods/config copies `sync` makes before
  changing anything (not in git). Only the backup container can see this folder.

Everything else is shared by all of them: `docker/compose.yaml` (how every server
runs), `docker/backup-hooks/` (chat messages and pruning) and `docker/console.py`
(the `up`/`attach` view). The RCON password for each server is created on first use
in `~/.config/minecraft-servers/<name>-rcon.env`.

To add a server: `./docker.sh new <name> <instance>` (see [Quick setup](#quick-setup)).
By hand: copy `docker/server.conf.example` to `docker/servers/<name>/server.conf` and
fill it in, put the server's files in `docker/servers/<name>/data/`, then
`./docker.sh <name> up`.

## Layout

```bash
Minecraft-Servers/
├── docker.sh             runs the Docker servers: up, down, backup, logs, console... (see its top)
├── gui/                  the server page (./docker.sh gui): app.py and static/ (the page)
├── scripts/              shared by both setups: sync-mods.py, DNS updater + systemd unit,
│                         secret-filter.sh (keeps secrets in server.properties out of git)
├── tests/                tests/run.sh: checks for docker.sh, the backup hooks and sync-mods
├── docker/
│   ├── compose.yaml      how every Docker server runs (one file for all of them)
│   ├── server.conf.example  template for a new Docker server's settings
│   ├── backup-hooks/     chat announcements and pruning for Docker backups
│   ├── console.py        the live log + command console behind docker.sh up/attach
│   └── servers/          one folder per server: server.conf, data/, backups/
│       ├── emily-server/
│       └── hbm-server/
└── legacy/               the original servers and the run.sh scripts that run them
    ├── scripts/          run.sh, server.sh, backup.sh, lib/servers.sh
    ├── Emily-Server/
    │   ├── server.conf   Java path, JAR, RAM, extra JVM flags, backup settings
    │   ├── server.properties
    │   ├── config/       mod configs
    │   ├── mods/         mod jars (not in git; see mods.txt)
    │   ├── world/        (not in git)
    │   └── backups/      world backups, cleared by hand (not in git)
    └── HBM-Space-Server-3/  same layout, plus server-scripts/: backup.sh and
                          DNS-updater.sh wrappers that call the scripts above,
                          and the old sync_server_mods.py (to be archived)
```

## Tests

Run these after changing any of the scripts:

```sh
tests/run.sh          # fast: backup pruning and hooks, docker.sh checks, the secrets filter,
                      # sync-mods, new-server, the server page and the background services
                      # (seconds)
tests/run.sh --e2e    # also runs a throwaway copy of emily-server through up, backup,
                      # restart, restore, down and crashes (a few minutes; emily-server
                      # must be stopped)
```

None of them touch the real servers or their backups.

## What's in git

Only small text files you edit by hand: the scripts, each server's
`server.conf`, `server.properties`, `config/`, `mods.txt`, `eula.txt`,
`whitelist.json` and `ops.json`. Worlds, backups, logs, crash reports, jars and
libraries are ignored; `.gitignore` lists what is allowed rather than what is
excluded, so nothing large gets added by accident.

Every `server.properties` is stored with its passwords and secrets blank
(`rcon.password`, `management-server-secret`,
`management-server-tls-keystore-password`); the files on disk keep their values. A git
filter does this (see `.gitattributes` and `scripts/secret-filter.sh`). `docker.sh` sets
it up on its first run; in a fresh clone you can also run
`scripts/secret-filter.sh --install`. Until then, pre-commit refuses to commit a
`server.properties` that still has a secret in it.

`mods.txt` records which mod files a server has, so mod updates show up in the
history. `sync-mods.py` rewrites it after every sync.

Keep the repo private: `ops.json` and `whitelist.json` contain player names and
UUIDs. The DNS update token lives in `~/.config/minecraft-servers/dns.env`,
outside this folder.

## Adding a run.sh server (legacy)

New servers go in Docker: see [Quick setup](#quick-setup). For another run.sh server:

1. Create its folder with a `server.conf` (copy an existing one and change `NAME=`).
2. Add a block for it in `.gitignore`.
