#!/usr/bin/env bash
# The one way to run the Docker servers in docker/servers/<name>/ (run it from anywhere).
#
#   ./docker.sh new <name> <instance> [--no-mods] [--ram 8G]
#         Make a new server from a Modrinth or CurseForge instance (a name or a folder):
#         server.conf, the server jar and the instance's mods. See scripts/new-server.py.
#   ./docker.sh gui [--port 8765]
#         A web page for all the servers at http://localhost:8765: status, players, CPU and
#         RAM, backups, log and console, and the actions below. See gui/app.py.
#   ./docker.sh gui --setup-phone
#         Let your own phone open that page from anywhere, over Tailscale (a private VPN).
#   ./docker.sh dns
#         Keep the shared DNS name pointing at this network (scripts/dns-updater.sh).
#   ./docker.sh {gui|dns} --install-service
#   ./docker.sh {gui|dns} --remove-service
#         Run it in the background, now and at every boot; or stop doing that.
#   ./docker.sh <name> up [-d] [--no-restart]
#         Start. Without -d, stay attached: the live log, and type server commands. Ctrl+C
#         or "stop" shuts down with a backup; Ctrl+D or closing the window detaches and
#         leaves the server running. -d starts it in the background. --no-restart: don't
#         restart it after a crash (by default Docker restarts it up to 3 times).
#   ./docker.sh <name> down [--now] [--no-backup]
#         Warn players 10 seconds ahead (only if anyone is on; a second Ctrl+C cancels),
#         stop cleanly, then make a full backup. --now skips the warning.
#   ./docker.sh <name> restart [--now]    down, then start again in the background
#   ./docker.sh <name> backup             live backup now; players stay on
#   ./docker.sh <name> restore BACKUP [--no-backup] [--start]
#         Put a backup back (BACKUP: a file name in its backups/ folder). A running server is
#         stopped first (with the warning) and backed up; a stopped one is backed up unless
#         --no-backup. These backups are <name>-<time>-prerestore.tar.gz (newest 5 kept).
#         data/ then becomes exactly what the backup holds, except what backups leave out
#         on purpose (mod jars, logs, cache; Distant Horizons for live backups), which stays
#         as it is now. It is unpacked beside data/ first, so a damaged backup changes
#         nothing. Starts the server again if it was running, or with --start.
#   ./docker.sh <name> logs               follow the log (Ctrl+C only stops watching)
#   ./docker.sh <name> console [COMMAND]  type server commands (no log), or send one
#   ./docker.sh <name> attach             the "up" view for a server already running
#   ./docker.sh <name> status             running?, players online, latest backups
#   ./docker.sh <name> sync [--dry-run]   update mods/configs from the launcher profile
#                                         (scripts/sync-mods.py; only while stopped)
#
# Each server is a folder docker/servers/<name>/ with its settings in server.conf (see
# docker/server.conf.example), its files in data/ and its backups in backups/. All
# servers share docker/compose.yaml and the tooling next to it; nothing else is per server.
#
# Backups all go in the server's backups/ folder, named by kind; the newest KEEP_BACKUPS
# (10) of each kind are kept, pruned only right after a good backup of that kind:
#   <name>-<time>-auto.tar.gz      live, every 24h of uptime (without Distant Horizons)
#   <name>-<time>-manual.tar.gz    live, from "backup" (without Distant Horizons)
#   <name>-<time>-shutdown.tar.gz  full, from down/restart/Ctrl+C, made while the server is off
#   <name>-<time>-prerestore.tar.gz  full, made by restore just before it (newest 5 kept)
# One at a time per server: up, down, restart, restore and sync refuse to start while
# another of them is working on it, so nothing starts the server in the middle of a backup
# or restore.
# A crash never triggers a backup: no shutdown backup is made if the server was not running
# or did not stop cleanly, and "restart" then leaves it down so you can look first.
set -uo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
commands='up|down|restart|backup|restore|logs|console|attach|status|sync'

usage() {
    local names=() f
    for f in "$repo_root"/docker/servers/*/server.conf; do
        [[ -f "$f" ]] && names+=("$(basename -- "$(dirname -- "$f")")")
    done
    local IFS='|'
    printf 'Usage: %s {%s} {%s} [options]\n' "$0" "${names[*]:-name}" "$commands"
    printf '       %s new <name> <instance> [--no-mods] [--ram 8G]\n' "$0"
    printf '       %s gui [--port 8765] [--install-service|--remove-service|--setup-phone]\n' "$0"
    printf '       %s dns [--install-service|--remove-service]\n' "$0"
    printf 'See the comments at the top of %s for what each command does.\n' "$0"
}

if [[ "${1:-}" == new ]]; then
    shift
    exec python3 -I "$repo_root/scripts/new-server.py" "$@"
fi
if [[ "${1:-}" == gui || "${1:-}" == dns ]]; then
    exec "$repo_root/scripts/background.sh" "$@"
fi
if [[ $# -lt 2 ]]; then
    usage >&2
    exit 2
fi
name=$1
action=$2
shift 2
server_folder="$repo_root/docker/servers/$name"
conf_file="$server_folder/server.conf"
if [[ "$name" == */* || "$name" == .* || ! -f "$conf_file" ]]; then
    printf 'Error: no Docker server named %s (looked for %s)\n' "$name" "$conf_file" >&2
    usage >&2
    exit 2
fi
if [[ "|$commands|" != *"|$action|"* ]]; then
    printf 'Error: unknown command: %s\n' "$action" >&2
    usage >&2
    exit 2
fi

# The server's settings (trusted Bash), passed to the shared docker/compose.yaml as
# environment variables.
# Each server has its own server.conf, so there is no one file for shellcheck to follow.
# shellcheck source=/dev/null
source "$conf_file" || exit 1
for var in NAME JAVA_IMAGE MC_VERSION JAR_FILE RAM_ALLOCATION GAME_PORT RCON_PORT; do
    if [[ -z "${!var:-}" ]]; then
        printf 'Error: %s must be set in %s\n' "$var" "$conf_file" >&2
        exit 1
    fi
done
# NAME looks like a misspelling of name to shellcheck. It is not: NAME comes from server.conf,
# name from the command line, and this checks they match.
# shellcheck disable=SC2153
if [[ "$NAME" != "$name" ]]; then
    printf 'Error: NAME=%s in %s must match its folder name, %s.\n' "$NAME" "$conf_file" "$name" >&2
    exit 1
fi
# Optional: the address the game port listens on (0.0.0.0 for every network) and who players
# are told to contact when a backup fails. Both end up in commands, so only plain values pass.
BIND_ADDRESS=${BIND_ADDRESS:-127.0.0.1}
bind_ok=false
if [[ "$BIND_ADDRESS" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]]; then
    bind_ok=true
    for octet in "${BASH_REMATCH[@]:1}"; do
        ((10#$octet <= 255)) || bind_ok=false
    done
fi
if [[ "$bind_ok" != true ]]; then
    printf 'Error: BIND_ADDRESS=%s in %s must be an IPv4 address, like 127.0.0.1 or 0.0.0.0.\n' \
        "$BIND_ADDRESS" "$conf_file" >&2
    exit 1
fi
ADMIN_NAME=${ADMIN_NAME:-the server admin}
if [[ ! "$ADMIN_NAME" =~ ^[A-Za-z0-9\ _.\'-]+$ ]]; then
    printf "Error: ADMIN_NAME=%s in %s may only use letters, digits, spaces and . _ ' -\n" \
        "$ADMIN_NAME" "$conf_file" >&2
    exit 1
fi
[[ -v JAVA_ARGS ]] || JAVA_ARGS=()
SERVER_NAME=$NAME
JVM_OPTS="${JAVA_ARGS[*]}"
# The port the server listens on inside the container: its own server.properties decides.
SERVER_PORT=$(sed -n 's/^server-port=\([0-9][0-9]*\).*/\1/p' "$server_folder/data/server.properties" 2>/dev/null | tail -n 1)
SERVER_PORT=${SERVER_PORT:-25565}
# The shared tooling (backup hooks), which compose.yaml mounts from here.
DOCKER_DIR="$repo_root/docker"
# The server runs as you, so the files it writes in data/ are yours.
HOST_UID=$(id -u)
HOST_GID=$(id -g)
export SERVER_NAME JAVA_IMAGE MC_VERSION JAR_FILE RAM_ALLOCATION JVM_OPTS SERVER_PORT GAME_PORT RCON_PORT \
    BIND_ADDRESS ADMIN_NAME DOCKER_DIR HOST_UID HOST_GID

# Keep the secrets in server.properties out of git (sets up the git filter once).
# (Not in the tests' copies of the tooling, which have no scripts/.)
if [[ -x "$repo_root/scripts/secret-filter.sh" ]]; then
    "$repo_root/scripts/secret-filter.sh" --install || true
fi

# RCON password for this server, made on first use (outside git, readable only by you).
rcon_env="$HOME/.config/minecraft-servers/$NAME-rcon.env"
if [[ ! -f "$rcon_env" ]]; then
    if [[ ! -d "$(dirname -- "$rcon_env")" ]]; then
        mkdir -p -- "$(dirname -- "$rcon_env")" && chmod 700 -- "$(dirname -- "$rcon_env")" || exit 1
    fi
    (umask 077 && printf 'RCON_PASSWORD=%s\n' "$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')" >"$rcon_env") || exit 1
    printf 'Made an RCON password for %s in %s\n' "$NAME" "$rcon_env"
fi

if [[ ! -d "$server_folder/data" ]]; then
    printf 'Error: %s has no data/ folder with the server files in it.\n' "$server_folder" >&2
    exit 1
fi
# Make the backup folder ourselves: if Docker had to create it for the mount it would be
# owned by root, and so would the backups and the lock file in it.
mkdir -p -- "$server_folder/backups" || exit 1

compose() {
    docker compose -f "$repo_root/docker/compose.yaml" --project-directory "$server_folder" \
        -p "$NAME" "$@"
}

source "$repo_root/docker/backup-hooks/chat.sh"
# say COLOUR TEXT: coloured chat message to everyone.
say() {
    compose exec -T mc rcon-cli tellraw @a "$(tellraw_json Server "$1" "$2")" >/dev/null 2>&1
}

# healthy: the server itself answers (Docker's health status can be stale, e.g. just after
# a restart, so ask the server).
healthy() { compose exec -T mc mc-health >/dev/null 2>&1; }
# wait_healthy SECONDS: wait until the server answers, giving up after SECONDS or as soon as
# the container is no longer running. Fails if it never answered.
wait_healthy() {
    local deadline=$((SECONDS + $1))
    until healthy; do
        if ((SECONDS >= deadline)) || ! running_id >/dev/null; then
            return 1
        fi
        sleep 3
    done
}

# Number of players online; prints nothing if the server can't be asked.
players_online() {
    local reply
    reply=$(compose exec -T mc rcon-cli list 2>/dev/null) || return
    [[ "$reply" =~ There\ are\ ([0-9]+) ]] && printf '%s\n' "${BASH_REMATCH[1]}"
}

# The mc container's id if it is running, else nothing (and a non-zero status).
running_id() {
    local id
    id=$(compose ps -q mc 2>/dev/null) && [[ -n "$id" ]] \
        && [[ "$(docker inspect -f '{{.State.Running}}' "$id" 2>/dev/null)" == true ]] \
        && printf '%s\n' "$id"
}

# lock_server: from here until this script ends (or unlock_server), no other docker.sh may
# start, stop, restore or sync this server. Fails, saying so, if one is doing that now. The
# commands this runs hold the lock too, so it lasts as long as they do.
server_locked=false
lock_server() {
    [[ "$server_locked" == true ]] && return 0
    exec 8<>"$server_folder/.action.lock" || return 1
    if ! flock -n 8; then
        exec 8>&-
        printf 'Error: %s is busy: it is being started, stopped, backed up, restored or synced\n' "$name" >&2
        printf 'from another window or the server page. Try again when that is done.\n' >&2
        return 1
    fi
    server_locked=true
}
unlock_server() {
    exec 8>&-
    server_locked=false
}

bad_option() {
    printf 'Error: unknown option for %s: %s\n' "$action" "$1" >&2
    exit 2
}

# Sets data_dir, backup_dir, keep and excludes from the Compose settings themselves, so
# they work whether or not the containers are running and never drift from them.
read_config() {
    {
        IFS= read -r data_dir
        IFS= read -r backup_dir
        IFS= read -r keep
        IFS= read -r excludes
    } < <(compose config --format json | python3 -I -c '
import json, sys
services = json.load(sys.stdin)["services"]
def source(service, target):
    return next(v["source"] for v in services[service]["volumes"] if v["target"] == target)
env = services["backups"].get("environment", {})
print(source("mc", "/data"))
print(source("backups", "/backups"))
print(env.get("KEEP_BACKUPS") or 10)
print(env.get("EXCLUDES", ""))
')
    if [[ -z "${data_dir:-}" || -z "${backup_dir:-}" ]]; then
        printf 'Error: could not read the data or backup folder of %s.\n' "$name" >&2
        exit 1
    fi
    # mc-backup holds this lock while it copies.
    lock="$backup_dir/.mc-backup-lock"
}

# full_backup KIND: back up the stopped server's data/ to backups/<name>-<time>-KIND.tar.gz:
# everything but the live excludes, Distant Horizons included (nothing is running, so its
# databases are safe to copy). Needs read_config. Sets backup_archive. Fails if it failed.
full_backup() {
    local kind=$1 tar_excludes=() patterns pattern partial
    IFS=',' read -ra patterns <<<"${excludes:-}"
    for pattern in "${patterns[@]}"; do
        [[ -n "$pattern" && "$pattern" != DistantHorizons* ]] && tar_excludes+=("--exclude=$pattern")
    done
    backup_archive="$backup_dir/$name-$(date +%Y%m%d-%H%M%S)-$kind.tar.gz"
    partial="$backup_archive.partial"
    trap 'rm -f -- "$partial"; exit 130' INT TERM
    printf 'Full backup to %s...\n' "$backup_archive"
    if tar -czf "$partial" -C "$data_dir" "${tar_excludes[@]}" . \
        && mv -- "$partial" "$backup_archive"; then
        trap - INT TERM
        printf 'Backup done: %s (%s)\n' "$backup_archive" "$(du -h -- "$backup_archive" | cut -f1)"
        return 0
    fi
    rm -f -- "$partial"
    trap - INT TERM
    printf 'Error: the %s backup failed.\n' "$kind" >&2
    return 1
}

# shutdown {down|restart} NOW NO_BACKUP [KIND]: warn, stop cleanly, full backup (named KIND,
# default shutdown), then remove the containers (down) or start them again (restart).
# Returns 0 when done, 1 on failure, and 2 if a second Ctrl+C cancelled it during the
# warning (the server keeps running).
shutdown() {
    local how=$1 now=$2 no_backup=$3 kind=${4:-shutdown} id
    lock_server || return 1
    if ! id=$(running_id); then
        printf 'Server %s is not running (stopped or crashed). No backup made.\n' "$name"
        if [[ "$how" == down ]]; then
            compose down
            return 0
        fi
        printf 'Not starting it: check "./docker.sh %s logs" first, then use up.\n' "$name" >&2
        return 1
    fi
    read_config
    # Closing the window must not cut a shutdown or its backup short. An ignored signal is
    # also ignored by the commands this runs (docker, tar).
    trap '' HUP
    # Ctrl+C while waiting below gives up on the shutdown; nothing has been stopped yet.
    trap 'printf "\nShutdown cancelled; the server is still running.\n"; exit 130' INT

    # A stop sent while the container is still booting is lost (the image's start-up
    # scripts ignore it) and Docker kills the server after the grace period. So wait
    # until the server answers, up to 5 minutes.
    if ! healthy; then
        printf 'The server is still starting; waiting for it to finish loading before stopping it...\n'
        wait_healthy 300
    fi

    # Take the backup lock first (waiting for a running live backup to finish), so the
    # warning's 10 seconds are true, and keep it until the backups container is stopped, so
    # no live backup can start meanwhile.
    exec 9<>"$lock" || return 1
    if ! flock -n 9; then
        printf 'A live backup is running; waiting for it to finish...\n'
        flock 9
    fi

    trap - INT
    local online cancelled=false
    [[ "$now" == true ]] || online=$(players_online)
    if [[ "$now" != true && "${online:-}" != 0 ]]; then
        if [[ "$kind" == prerestore ]]; then
            say yellow "Stopping in 10 seconds to put an older backup back. You will be disconnected."
        elif [[ "$how" == restart ]]; then
            say yellow "Restarting in 10 seconds for a backup. You will be disconnected; back in about 2 minutes."
        else
            say yellow "Stopping in 10 seconds for a backup. You will be disconnected."
        fi
        printf '%s player(s) online: warned them, stopping in 10 seconds (Ctrl+C to cancel)...\n' \
            "${online:-An unknown number of}"
        trap 'cancelled=true' INT
        sleep 10
        trap - INT
        if [[ "$cancelled" == true ]]; then
            exec 9<&-
            say green "Shutdown cancelled, carry on."
            printf '\nShutdown cancelled; the server is still running.\n'
            return 2
        fi
    fi

    local started_at status clean=true crash_report=
    # Docker gives nanoseconds, which find -newermt may reject; whole seconds are enough.
    started_at=$(date -u -d "$(docker inspect -f '{{.State.StartedAt}}' "$id")" +%Y-%m-%dT%H:%M:%SZ) || return 1
    printf 'Stopping %s (the server saves first; this can take a minute)...\n' "$name"
    compose stop backups
    exec 9<&-
    compose stop mc || return 1

    if [[ "$no_backup" == true ]]; then
        printf 'Stopped. No backup made (--no-backup).\n'
        compose down
        return 0
    fi

    status=$(docker inspect -f '{{.State.ExitCode}}' "$id")
    # Any crash report written since the server started (none if it never wrote one).
    local crash_dir="$data_dir/crash-reports" crash_check_failed=false
    if [[ -d "$crash_dir" ]]; then
        crash_report=$(find "$crash_dir" -type f -newermt "$started_at" -print -quit) \
            || crash_check_failed=true
    fi
    if [[ "$status" != 0 ]]; then
        printf 'Server exited with code %s, not a clean stop. No backup made.\n' "$status" >&2
        clean=false
    elif [[ "$crash_check_failed" == true ]]; then
        printf 'Could not check for crash reports, so no backup made.\n' >&2
        clean=false
    elif [[ -n "$crash_report" ]]; then
        # A server can crash, write a crash report and still exit 0.
        printf 'Server wrote a crash report while running (%s). No backup made.\n' "$crash_report" >&2
        clean=false
    fi
    if [[ "$clean" != true ]]; then
        if [[ "$how" == restart ]]; then
            printf 'Not restarting: check "./docker.sh %s logs" before starting it again.\n' "$name" >&2
        else
            compose down
        fi
        return 1
    fi

    local backup_ok=false
    printf 'Server stopped. '
    if full_backup "$kind"; then
        backup_ok=true
        # Pre-restore backups are pruned by restore itself, once the restore is done: the
        # backup being put back may be the oldest of them.
        if [[ "$kind" == shutdown ]]; then
            "$repo_root/docker/backup-hooks/prune.sh" "$backup_dir" "$keep" shutdown \
                || printf 'Warning: pruning old shutdown backups failed.\n' >&2
        fi
    fi

    if [[ "$how" == down ]]; then
        if [[ "$backup_ok" != true ]]; then
            printf 'The server is stopped; the containers were left in place.\n' >&2
            return 1
        fi
        compose down
        return 0
    fi

    # restart: start the same containers again (keeps the restart policy they were created with).
    printf 'Starting %s again...\n' "$name"
    compose start || return 1
    if [[ "$backup_ok" != true ]]; then
        # Tell the players once the server answers, up to 5 minutes.
        printf 'Waiting for the server to load to announce the failed backup...\n'
        wait_healthy 300 || printf 'The server is not answering, so players may not hear about it.\n' >&2
        say red "The shutdown backup FAILED. The world was not backed up. Tell $ADMIN_NAME."
        return 1
    fi
    printf 'Started in the background: ./docker.sh %s attach to watch it.\n' "$name"
    return 0
}

# keep_unbacked NEW: copy into the unpacked backup NEW what backups leave out on purpose
# (the live excludes: mod jars, logs, cache, Distant Horizons...) from the current data/,
# wherever the backup has nothing of its own in its place. Needs read_config.
keep_unbacked() {
    local new=$1 patterns pattern find_args=() path rel keep=()
    IFS=',' read -ra patterns <<<"${excludes:-}"
    for pattern in "${patterns[@]}"; do
        # Temporary files are left out of backups, but are not worth keeping either.
        [[ -n "$pattern" && "$pattern" != '*.tmp' ]] || continue
        ((${#find_args[@]})) && find_args+=(-o)
        find_args+=(-name "$pattern")
    done
    ((${#find_args[@]})) || return 0
    while IFS= read -r -d '' path; do
        rel=${path#"$data_dir"/}
        [[ -e "$new/$rel" || -L "$new/$rel" ]] && continue
        # SQLite's side files (unsaved changes, after a crash) belong to one exact version of
        # their database: beside the backup's older one they would corrupt it.
        [[ "$rel" == *-@(wal|shm|journal) && -e "$new/${rel%-*}" ]] && continue
        keep+=("$rel")
    done < <(find "$data_dir" -mindepth 1 \( "${find_args[@]}" \) -prune -print0)
    # Copied only once all are chosen, so a database copied here still gets its side files.
    for rel in "${keep[@]}"; do
        mkdir -p -- "$(dirname -- "$new/$rel")" \
            && cp -a --reflink=auto -- "$data_dir/$rel" "$new/$rel" || return 1
    done
}

# restore_backup ARCHIVE NO_BACKUP START: back up the current state, put ARCHIVE back, and
# start the server if it was running (or START). Returns 0 when done, 1 on failure, and 2
# if the shutdown was cancelled during the warning (nothing changed).
restore_backup() {
    local archive=$1 no_backup=$2 start=$3 was_running=false rc
    # Beside data/, on the same disk, so the swap is two quick renames.
    local new_dir old_dir
    lock_server || return 1
    new_dir="$(dirname -- "$data_dir")/.restore-new"
    old_dir="$(dirname -- "$data_dir")/.restore-old"
    if [[ -e "$old_dir" ]]; then
        printf 'Error: %s is left from a restore that did not finish. If data/ looks right,\n' "$old_dir" >&2
        printf 'delete it; if data/ is missing, it is the server folder from before: rename it to data.\n' >&2
        return 1
    fi
    if running_id >/dev/null; then
        was_running=true
        [[ "$no_backup" == true ]] \
            && printf 'It is running, so it is backed up anyway (--no-backup is only for a stopped server).\n'
        printf 'Stopping %s, with a backup of how it is now, before restoring...\n' "$name"
        shutdown down false false prerestore
        rc=$?
        if ((rc == 2)); then
            printf 'Restore cancelled; nothing was changed.\n'
            return 2
        fi
        if ((rc != 0)); then
            printf 'Not restoring: the server did not stop cleanly with a backup. Nothing was restored.\n' >&2
            return 1
        fi
    else
        # Not running, but its containers may still be there (after a crash): stop them, so
        # Docker's crash restart can't start it mid-restore and no live backup runs.
        compose stop >/dev/null 2>&1
        if [[ "$no_backup" == true ]]; then
            printf 'No backup of how it is now (--no-backup).\n'
        else
            printf 'Backing up how %s is now, before restoring. ' "$name"
            full_backup prerestore || {
                printf 'Not restoring without that backup. Nothing was changed.\n' >&2
                return 1
            }
        fi
    fi

    # Closing the window must not cut the restore short.
    trap '' HUP
    rm -rf -- "$new_dir"
    trap 'rm -rf -- "$new_dir"; printf "\nRestore cancelled while unpacking; data/ was not changed.\n"; exit 130' INT TERM
    mkdir -- "$new_dir" || return 1
    printf 'Unpacking %s (%s)...\n' "$(basename -- "$archive")" "$(du -h -- "$archive" | cut -f1)"
    if ! tar -xzf "$archive" -C "$new_dir"; then
        rm -rf -- "$new_dir"
        trap - INT TERM
        printf 'Error: the backup could not be unpacked (is it damaged?). data/ was not changed.\n' >&2
        return 1
    fi
    printf 'Keeping the mod jars and the other files backups leave out, from the current data/...\n'
    if ! keep_unbacked "$new_dir"; then
        rm -rf -- "$new_dir"
        trap - INT TERM
        printf 'Error: could not copy the current mods and other kept files. data/ was not changed.\n' >&2
        return 1
    fi
    # The swap: two renames on the same disk, so quick; not to be interrupted between them.
    trap '' INT TERM
    if ! mv -- "$data_dir" "$old_dir"; then
        rm -rf -- "$new_dir"
        trap - INT TERM
        printf 'Error: could not move data/ aside. data/ was not changed.\n' >&2
        return 1
    fi
    if ! mv -- "$new_dir" "$data_dir"; then
        mv -- "$old_dir" "$data_dir"
        trap - INT TERM
        printf 'Error: could not move the restored folder into place; data/ is as it was.\n' >&2
        return 1
    fi
    trap - INT TERM
    rm -rf -- "$old_dir"
    printf 'Restored %s into %s.\n' "$(basename -- "$archive")" "$data_dir"
    "$repo_root/docker/backup-hooks/prune.sh" "$backup_dir" 5 prerestore \
        || printf 'Warning: pruning old pre-restore backups failed.\n' >&2

    if [[ "$was_running" == true || "$start" == true ]]; then
        printf 'Starting %s...\n' "$name"
        compose up -d || return 1
        printf 'Started in the background: ./docker.sh %s attach to watch it.\n' "$name"
    else
        printf 'Not started (it was stopped): ./docker.sh %s up when you want it.\n' "$name"
    fi
    return 0
}

# attach_console LOGS: run the console (log: all|tail|none) until you detach or shut down.
attach_console() {
    local logs=$1 id rc
    while :; do
        # Closing the window detaches; the console handles that and the server keeps running.
        trap 'exit 0' HUP
        id=$(running_id) || {
            printf 'Error: server %s is not running.\n' "$name" >&2
            return 1
        }
        python3 -I "$repo_root/docker/console.py" "$id" "$logs"
        rc=$?
        case $rc in
            0)
                printf '\nDetached; the server is still running (./docker.sh %s attach to come back).\n' "$name"
                return 0
                ;;
            10)
                printf '\n'
                # Busy (another window or the page is stopping it, say): stay in the console.
                if lock_server; then
                    shutdown down false false
                    rc=$?
                    ((rc == 2)) || return "$rc"
                    unlock_server
                fi
                # Cancelled or busy: back to the console, showing only recent log lines.
                [[ "$logs" == all ]] && logs='tail'
                ;;
            11)
                printf '\nThe server was stopped outside this window. If that was docker.sh down or\n'
                printf 'restart, it made its own backup; otherwise no backup was made.\n'
                return 0
                ;;
            12)
                printf '\nThe server crashed and Docker is not restarting it. No backup made.\n' >&2
                printf 'Check "./docker.sh %s logs", then start it again with up.\n' "$name" >&2
                return 1
                ;;
            *)
                return "$rc"
                ;;
        esac
    done
}

case "$action" in
    up)
        detach=false
        for opt in "$@"; do
            case "$opt" in
                -d | --detach) detach=true ;;
                --no-restart) export AUTO_RESTART=no ;;
                *) bad_option "$opt" ;;
            esac
        done
        if running_id >/dev/null; then
            printf 'Server %s is already running.\n' "$name"
            [[ -v AUTO_RESTART ]] && printf '(--no-restart only applies when starting it.)\n'
            [[ "$detach" == true ]] && exit 0
            attach_console tail
            exit $?
        fi
        lock_server || exit 1
        # Something else already has the game port, for example the archived copy of this
        # server. Say so rather than let Docker fail obscurely.
        if (: <>"/dev/tcp/127.0.0.1/$GAME_PORT") 2>/dev/null; then
            printf 'Error: port %s is already in use on this PC, so %s cannot start.\n' \
                "$GAME_PORT" "$name" >&2
            printf 'Is another server, or the archived copy of this one, running?\n' >&2
            exit 1
        fi
        compose up -d || exit 1
        unlock_server
        if [[ "$detach" == true ]]; then
            printf 'Started in the background: ./docker.sh %s attach to watch it.\n' "$name"
            exit 0
        fi
        attach_console all
        exit $?
        ;;
    down | restart)
        now=false
        no_backup=false
        for opt in "$@"; do
            case "$opt" in
                --now) now=true ;;
                --no-backup)
                    [[ "$action" == down ]] || bad_option "$opt"
                    no_backup=true
                    ;;
                *) bad_option "$opt" ;;
            esac
        done
        shutdown "$action" "$now" "$no_backup"
        rc=$?
        ((rc == 2)) && rc=0
        exit "$rc"
        ;;
    backup)
        (($# == 0)) || bad_option "$1"
        running_id >/dev/null || {
            printf 'Error: server %s is not running.\n' "$name" >&2
            exit 1
        }
        read_config
        # The backup takes the lock itself; wait for a running one first, because its
        # readiness check turns saving back on, which would disturb a copy in progress.
        if ! flock -n "$lock" true; then
            printf 'A live backup is running; waiting for it to finish...\n'
            flock "$lock" true
        fi
        printf 'Making a live backup of %s into %s...\n' "$name" "$backup_dir"
        manual_backups() { find "$backup_dir/" -maxdepth 1 -name '*-manual.tar.gz' | sort; }
        before=$(manual_backups)
        compose exec -T -e BACKUP_KIND=manual backups backup now || exit $?
        # The image exits 0 even when the backup failed, so look for the new file.
        if [[ -z "$(comm -13 <(printf '%s\n' "$before") <(manual_backups))" ]]; then
            printf 'Error: the backup FAILED, so there is no new backup. The reason is above.\n' >&2
            exit 1
        fi
        exit 0
        ;;
    restore)
        backup='' no_backup=false start=false
        for opt in "$@"; do
            case "$opt" in
                --no-backup) no_backup=true ;;
                --start) start=true ;;
                -*) bad_option "$opt" ;;
                *)
                    [[ -z "$backup" ]] || bad_option "$opt"
                    backup=$opt
                    ;;
            esac
        done
        if [[ -z "$backup" ]]; then
            printf 'Error: say which backup: ./docker.sh %s restore <file in backups/>\n' "$name" >&2
            printf '(./docker.sh %s status lists the newest of each kind.)\n' "$name" >&2
            exit 2
        fi
        # Only this server's own backups, by file name.
        if [[ ! "$backup" =~ ^"$name"-[0-9]{8}-[0-9]{6}-(auto|manual|shutdown|prerestore)\.tar\.gz$ ]]; then
            printf 'Error: %s is not one of %s'"'"'s backups: give a file name from its backups/\n' "$backup" "$name" >&2
            printf 'folder (%s-<date>-<time>-<kind>.tar.gz).\n' "$name" >&2
            exit 2
        fi
        read_config
        if [[ ! -f "$backup_dir/$backup" ]]; then
            printf 'Error: no backup %s in %s.\n' "$backup" "$backup_dir" >&2
            exit 1
        fi
        restore_backup "$backup_dir/$backup" "$no_backup" "$start"
        rc=$?
        ((rc == 2)) && rc=0
        exit "$rc"
        ;;
    logs)
        (($# == 0)) || bad_option "$1"
        compose logs -f --tail 100 --no-log-prefix mc
        ;;
    console)
        if (($# == 0)); then
            attach_console none
            exit $?
        fi
        running_id >/dev/null || {
            printf 'Error: server %s is not running.\n' "$name" >&2
            exit 1
        }
        command="$*"
        command=${command#/}
        if [[ "${command,,}" == stop ]]; then
            shutdown down false false
            rc=$?
            ((rc == 2)) && rc=0
            exit "$rc"
        fi
        compose exec -T mc rcon-cli "$command"
        exit $?
        ;;
    attach)
        (($# == 0)) || bad_option "$1"
        attach_console tail
        exit $?
        ;;
    sync)
        for opt in "$@"; do [[ "$opt" == --dry-run ]] || bad_option "$opt"; done
        # Only showing the plan changes nothing, so it needs no lock.
        (($#)) || lock_server || exit 1
        exec python3 -I "$repo_root/scripts/sync-mods.py" "$NAME" "$@"
        ;;
    status)
        (($# == 0)) || bad_option "$1"
        read_config
        if id=$(running_id); then
            printf '%s: running since %s, %s restart(s) after crashes\n' "$name" \
                "$(date -d "$(docker inspect -f '{{.State.StartedAt}}' "$id")" '+%Y-%m-%d %H:%M')" \
                "$(docker inspect -f '{{.RestartCount}}' "$id")"
            printf 'Players online: %s\n' "$(players_online || true)"
        else
            printf '%s: not running\n' "$name"
        fi
        shopt -s nullglob
        for kind in auto manual shutdown prerestore; do
            files=("$backup_dir"/*-"$kind".tar.gz)
            if ((${#files[@]} == 0)); then
                printf '%-10s backups: none\n' "$kind"
                continue
            fi
            # Parsing ls is safe here: the backup names are made by our own scripts and have
            # no spaces or newlines, and ls -t is the simplest way to get the newest.
            # shellcheck disable=SC2012
            newest=$(ls -t -- "${files[@]}" | head -n 1)
            printf '%-10s backups: %2d, newest %s (%s)\n' "$kind" "${#files[@]}" \
                "$(basename -- "$newest")" "$(du -h -- "$newest" | cut -f1)"
        done
        ;;
esac
