# Archived servers

The original Emily and HBM Space servers, from before they moved to Docker, and all the
code that runs them directly on this PC with Java. The live servers are
`docker/servers/emily-server/` and `docker/servers/hbm-server/`; they don't use anything
here, and changes on one side never reach the other.

- `Emily-Server/` and `HBM-Space-Server-3/`: each server as it last ran, with its world,
  mods, configs and `backups/` (the only backups from before the move).
- `scripts/`: everything below.

Only the code and each `server.conf` are in git. The rest is on this PC alone, about
47 GB. The small config files are also in the git history, under `legacy/` (last in commit
`665b5f7`).

## Running one

An archived server uses the same port as its Docker one (Emily 25566, HBM 25565), so stop
that first. It runs in your terminal, which is both the log and the console.

| To | Do this |
| --- | --- |
| Start | `./archive/scripts/run.sh emily` (or `hbm`) |
| Run a console command | Type it into that terminal, without a `/` (e.g. `list`, `say hi`) |
| Shut down | Type `stop`, or press Ctrl+C. It saves, stops, then backs up the world |
| Start without a backup at the end | `./archive/scripts/run.sh emily --no-backup` |
| Check Java and the JAR only | `./archive/scripts/run.sh emily --check` |
| Back up a stopped server | `./archive/scripts/backup.sh archive/Emily-Server` |
| Sync mods and configs from the launcher | `./archive/scripts/sync-mods.py emily --dry-run`, then without `--dry-run` |

A crash gets no backup, and old backups are never deleted: clear them by hand.

## server.conf

Trusted Bash that the scripts source: the server's `NAME` (how the scripts find it), Java,
JAR, RAM, extra JVM flags (`JAVA_ARGS=(...)`), backup folders and mod sync settings.
