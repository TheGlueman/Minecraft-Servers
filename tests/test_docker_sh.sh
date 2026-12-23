#!/usr/bin/env bash
# docker.sh argument and server.conf checks, on a throwaway copy of the repo with a fake
# server "selftest-t1" and a fake HOME. No containers are started: the fake docker on PATH only
# records the settings docker.sh passes it. The last checks use the real docker, if
# there is one, to render compose.yaml for selftest-t1 (read-only; nothing is created).
set -uo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/lib.sh"

repo="$tmp/repo"
copy_tooling "$repo" || exit 1
mkdir -p "$repo/docker/servers/selftest-t1/data" "$tmp/home" "$tmp/bin"
conf="$repo/docker/servers/selftest-t1/server.conf"
write_conf() {
    cat >"$conf" <<'EOF'
NAME=selftest-t1
JAVA_IMAGE=itzg/minecraft-server:java25
MC_VERSION=26.3
JAR_FILE=server.jar
RAM_ALLOCATION=2G
JAVA_ARGS=(-XX:+UseZGC -Dfoo=bar)
GAME_PORT=25590
RCON_PORT=25591
EOF
}
write_conf

real_docker=$(command -v docker || true)
cat >"$tmp/bin/docker" <<EOF
#!/usr/bin/env bash
printf 'SERVER_PORT=%s JVM_OPTS=%s SERVER_NAME=%s GAME_PORT=%s BIND_ADDRESS=%s ADMIN_NAME=%s|\n' \
    "\$SERVER_PORT" "\$JVM_OPTS" "\$SERVER_NAME" "\$GAME_PORT" "\$BIND_ADDRESS" "\$ADMIN_NAME" \
    > "$tmp/docker-env"
exit 1
EOF
chmod +x "$tmp/bin/docker"

# ds ARGS...: run the copied docker.sh; sets out (stdout+stderr) and rc.
ds() {
    out=$(HOME="$tmp/home" PATH="$tmp/bin:$PATH" "$repo/docker.sh" "$@" 2>&1)
    rc=$?
}

ds
check "no arguments: usage, exit 2" eq "$rc" 2
check "usage lists the servers" contains "$out" "{selftest-t1}"
ds selftest-t1
check "no command: exit 2" eq "$rc" 2
# The real repo's copy: gui needs gui/app.py, which copy_tooling leaves out.
out=$("$repo_root/docker.sh" gui --help 2>&1)
check "gui --help runs the server page's script" contains "$out" "--port"
ds nope up
check "unknown server: exit 2" eq "$rc" 2
check "unknown server: says so" contains "$out" "no Docker server named nope"
# not-a-server: a folder in docker/servers/ without a server.conf.
mkdir -p "$repo/docker/servers/not-a-server"
for bad in ../selftest-t1 selftest-t1/ .selftest-t1 not-a-server; do
    ds "$bad" status
    check "rejects server name '$bad'" eq "$rc" 2
done
ds selftest-t1 explode
check "unknown command: exit 2" eq "$rc" 2

for opt in "up --bogus" "restart --no-backup" "down --later" "logs x" "attach x" \
    "status x" "backup x" "sync --apply" "restore" "restore --later" \
    "restore ../x.tar.gz" "restore other-20260101-000000-auto.tar.gz" \
    "restore selftest-t1-20260101-000000-weekly.tar.gz" "restore backups/selftest-t1-20260101-000000-auto.tar.gz"; do
    # Unquoted on purpose: "$opt" holds the command and its option, to be split.
    # shellcheck disable=SC2086
    ds selftest-t1 $opt
    check "rejects '$opt' (exit 2)" eq "$rc" 2
done
check "options are checked before Docker is called" test ! -f "$tmp/docker-env"

for var in NAME JAVA_IMAGE MC_VERSION JAR_FILE RAM_ALLOCATION GAME_PORT RCON_PORT; do
    write_conf
    sed -i "/^$var=/d" "$conf"
    ds selftest-t1 status
    check "missing $var: exit 1 with message" eq "$rc:$(contains "$out" "$var must be set" && echo y)" "1:y"
done
write_conf
sed -i 's/^NAME=selftest-t1/NAME=other/' "$conf"
ds selftest-t1 status
check "NAME must match the folder" contains "$out" "must match its folder name"
for bad in "BIND_ADDRESS=localhost" "BIND_ADDRESS='1.2.3.4;x'" "BIND_ADDRESS=1.2.3" \
    "BIND_ADDRESS=192.168.1.256"; do
    write_conf
    printf '%s\n' "$bad" >>"$conf"
    ds selftest-t1 status
    check "rejects $bad" eq "$rc:$(contains "$out" "must be an IPv4 address" && echo y)" "1:y"
done
for bad in "ADMIN_NAME='Lou\"is'" "ADMIN_NAME='a\\b'" "ADMIN_NAME='\$(x)'"; do
    write_conf
    printf '%s\n' "$bad" >>"$conf"
    ds selftest-t1 status
    check "rejects $bad" eq "$rc:$(contains "$out" "ADMIN_NAME=" && echo y)" "1:y"
done
write_conf

rm -rf "$repo/docker/servers/selftest-t1/data"
ds selftest-t1 status
check "no data/ folder: exit 1" eq "$rc" 1
check "no data/ folder: says so" contains "$out" "has no data/ folder"
mkdir -p "$repo/docker/servers/selftest-t1/data"

rcon="$tmp/home/.config/minecraft-servers/selftest-t1-rcon.env"
check "makes an RCON password file" test -f "$rcon"
check "...readable only by you" eq "$(stat -c %a "$rcon")" 600
check "...in a folder only you can open" eq "$(stat -c %a "$(dirname "$rcon")")" 700
check "...with a long random password" grep -qE '^RCON_PASSWORD=[A-Za-z0-9]{20,}$' "$rcon"
before=$(cat "$rcon")
ds selftest-t1 status
check "keeps the same password on later runs" eq "$(cat "$rcon")" "$before"
check "makes backups/ itself (not Docker as root)" test -d "$repo/docker/servers/selftest-t1/backups"

check "passes JAVA_ARGS to Docker as JVM_OPTS" contains "$(cat "$tmp/docker-env")" "JVM_OPTS=-XX:+UseZGC -Dfoo=bar"
check "SERVER_PORT defaults to 25565" contains "$(cat "$tmp/docker-env")" "SERVER_PORT=25565 "
check "BIND_ADDRESS defaults to 127.0.0.1" contains "$(cat "$tmp/docker-env")" "BIND_ADDRESS=127.0.0.1 "
check "ADMIN_NAME has a default" contains "$(cat "$tmp/docker-env")" "ADMIN_NAME=the server admin|"
printf "BIND_ADDRESS=0.0.0.0\nADMIN_NAME=\"O'Brien Jr.\"\n" >>"$conf"
ds selftest-t1 status
check "passes BIND_ADDRESS and ADMIN_NAME from server.conf" \
    contains "$(cat "$tmp/docker-env")" "BIND_ADDRESS=0.0.0.0 ADMIN_NAME=O'Brien Jr.|"
write_conf
printf 'motd=x\nserver-port=25601\n' >"$repo/docker/servers/selftest-t1/data/server.properties"
ds selftest-t1 status
check "SERVER_PORT comes from server.properties" contains "$(cat "$tmp/docker-env")" "SERVER_PORT=25601 "

# Something already listening on the game port (e.g. another server): up says so.
python3 -I -c 'import socket, time
s = socket.socket(); s.bind(("127.0.0.1", 25590)); s.listen(); time.sleep(30)' &
listener=$!
for _ in $(seq 50); do
    (: <>/dev/tcp/127.0.0.1/25590) 2>/dev/null && break
    sleep 0.1
done
ds selftest-t1 up -d
check "up: port in use stops with a clear message" \
    eq "$rc:$(contains "$out" "port 25590 is already in use" && echo y)" "1:y"
kill "$listener" 2>/dev/null
wait "$listener" 2>/dev/null

# One action at a time per server: refused, before Docker is asked for anything, while
# another docker.sh holds the server's lock.
backup=selftest-t1-20260101-000000-auto.tar.gz
touch "$repo/docker/servers/selftest-t1/backups/$backup"
lock="$repo/docker/servers/selftest-t1/.action.lock"
fake_docker=$(<"$tmp/bin/docker")
cat >"$tmp/bin/docker" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >>"$tmp/docker-calls"
case "\$*" in
    *"config --format json"*)
        d=$repo/docker/servers/selftest-t1
        printf '{"services":{"mc":{"volumes":[{"target":"/data","source":"%s/data"}]},' "\$d"
        printf '"backups":{"volumes":[{"target":"/backups","source":"%s/backups"}]}}}' "\$d"
        ;;
    # Makes the backup only while "backup-works" exists; exits 0 either way, like the image.
    *" backup now")
        [[ ! -f "$tmp/backup-works" ]] \\
            || touch "$repo/docker/servers/selftest-t1/backups/selftest-t1-20260102-000000-manual.tar.gz"
        ;;
    # Running only while the file "running" exists.
    *" ps -q mc") [[ -f "$tmp/running" ]] && echo id ;;
    "inspect -f {{.State.Running}} id") echo true ;;
esac
EOF
nothing_started() { ! grep -qsE -- '-p selftest-t1 (up|down|start|stop)' "$tmp/docker-calls"; }
exec 7<>"$lock"
flock 7
for action in "up -d" down "down --now" restart "restore $backup" "restore $backup --no-backup" sync; do
    rm -f "$tmp/docker-calls"
    # Unquoted on purpose: "$action" holds the command and its options, to be split.
    # shellcheck disable=SC2086
    ds selftest-t1 $action 7>&-
    check "busy server: refuses '$action'" eq "$rc:$(contains "$out" "selftest-t1 is busy" && echo y)" "1:y"
    check "...and starts or stops nothing" nothing_started
done
ds selftest-t1 status 7>&-
check "busy server: status still works" eq "$rc" 0
# Ctrl+C in an attached window (the console's exit code 10), then Ctrl+D (0).
cp "$repo/docker/console.py" "$tmp/console.py"
cat >"$repo/docker/console.py" <<EOF
import pathlib, sys
seen = pathlib.Path("$tmp/console-seen")
first = not seen.exists()
seen.touch()
sys.exit(10 if first else 0)
EOF
touch "$tmp/running"
rm -f "$tmp/docker-calls"
ds selftest-t1 attach 7>&-
check "busy server: Ctrl+C while attached goes back to the console" \
    eq "$rc:$(contains "$out" "is busy" && contains "$out" "Detached" && echo y)" "0:y"
check "...and stops nothing" nothing_started
rm -f "$tmp/running"
mv "$tmp/console.py" "$repo/docker/console.py"
exec 7>&-
ds selftest-t1 up -d
check "not busy any more: up works" eq "$rc" 0
check "...and leaves the server free" flock -n "$lock" true
# A live backup counts as made only when its file is there.
touch "$tmp/running" "$repo/docker/servers/selftest-t1/backups/selftest-t1-20260101-000000-manual.tar.gz"
ds selftest-t1 backup
check "backup: none made, exit 1, says so" eq "$rc:$(contains "$out" "backup FAILED" && echo y)" "1:y"
touch "$tmp/backup-works"
ds selftest-t1 backup
check "backup: made, exit 0" eq "$rc" 0
check "...and says nothing of failing" not_contains "$out" "FAILED"
# The same with backups/ linked to another disk.
rm -f "$repo"/docker/servers/selftest-t1/backups/*-manual.tar.gz
mv "$repo/docker/servers/selftest-t1/backups" "$tmp/other-disk"
ln -s "$tmp/other-disk" "$repo/docker/servers/selftest-t1/backups"
ds selftest-t1 backup
check "backup: made in a linked backups folder, exit 0" eq "$rc" 0
rm "$repo/docker/servers/selftest-t1/backups"
mv "$tmp/other-disk" "$repo/docker/servers/selftest-t1/backups"
rm -f "$tmp/running" "$tmp/backup-works" "$repo"/docker/servers/selftest-t1/backups/*-manual.tar.gz
rm -f "$repo/docker/servers/selftest-t1/backups/$backup"
printf '%s\n' "$fake_docker" >"$tmp/bin/docker"

if [[ -n "$real_docker" ]] && "$real_docker" compose version >/dev/null 2>&1; then
    ln -sf -- "$real_docker" "$tmp/bin/docker"
    ds selftest-t1 status
    check "real docker: compose.yaml renders and status works" eq "$rc" 0
    check "real docker: not running" contains "$out" "selftest-t1: not running"
    check "real docker: lists the backup kinds" contains "$out" "shutdown   backups: none"
    check "real docker: lists pre-restore backups" contains "$out" "prerestore backups: none"

    # restore, on the stopped (never started) selftest-t1: data/ becomes the backup, except
    # what backups leave out (jars, logs...), which stays.
    data="$repo/docker/servers/selftest-t1/data"
    backups="$repo/docker/servers/selftest-t1/backups"
    mkdir -p "$data/world/region" "$data/mods" "$data/logs" "$tmp/old/world" "$tmp/old/mods"
    echo now >"$data/world/level.dat"
    echo new-chunks >"$data/world/region/r.0.0.mca"
    echo jar >"$data/mods/a.jar"
    echo log >"$data/logs/latest.log"
    echo dh-now >"$data/DistantHorizons.sqlite"
    echo old-world >"$tmp/old/world/level.dat"
    echo old-config >"$tmp/old/mods/a.cfg"
    old=selftest-t1-20260101-000000-auto.tar.gz
    tar -czf "$backups/$old" -C "$tmp/old" .
    ds selftest-t1 restore selftest-t1-20260101-000000-manual.tar.gz
    check "restore: missing backup, exit 1" eq "$rc:$(contains "$out" "no backup" && echo y)" "1:y"
    ds selftest-t1 restore "$old"
    check "restore: done (exit 0)" eq "$rc" 0
    check "restore: world from the backup" eq "$(cat "$data/world/level.dat")" old-world
    check "restore: files made since are gone" test ! -e "$data/world/region"
    check "restore: backed-up configs come back" test -f "$data/mods/a.cfg"
    check "restore: mod jars kept from now" eq "$(cat "$data/mods/a.jar")" jar
    check "restore: logs kept from now" test -f "$data/logs/latest.log"
    check "restore: Distant Horizons kept (not in a live backup)" eq "$(cat "$data/DistantHorizons.sqlite")" dh-now
    check "restore: no temporary folders left" eq "$(find "$repo/docker/servers/selftest-t1" -maxdepth 1 -name '.restore-*' | wc -l)" 0
    check "restore: not started (it was stopped)" contains "$out" "Not started"
    prerestore=$(find "$backups" -name '*-prerestore.tar.gz' | head -1)
    check "restore: backed up how it was first" test -n "$prerestore"
    check "...a full backup (Distant Horizons in it)" contains "$(tar -tzf "$prerestore")" "./DistantHorizons.sqlite"
    check "...with the newer world in it" contains "$(tar -tzf "$prerestore")" "./world/region/r.0.0.mca"
    check "...but no jars" not_contains "$(tar -tzf "$prerestore")" ".jar"
    # Putting the pre-restore backup back undoes the restore.
    ds selftest-t1 restore "$(basename "$prerestore")" --no-backup
    check "undo: exit 0" eq "$rc" 0
    check "undo: no backup with --no-backup" eq "$(find "$backups" -name '*-prerestore.tar.gz' | wc -l)" 1
    check "undo: the newer world is back" eq "$(cat "$data/world/region/r.0.0.mca")" new-chunks
    # A crash leaves SQLite's side files, which fit only the database they were made for.
    crashed() {
        echo dh-crashed >"$data/DistantHorizons.sqlite"
        echo wal >"$data/DistantHorizons.sqlite-wal"
        echo shm >"$data/DistantHorizons.sqlite-shm"
    }
    crashed
    ds selftest-t1 restore "$(basename "$prerestore")" --no-backup
    check "after a crash, full backup: its Distant Horizons" eq "$(cat "$data/DistantHorizons.sqlite")" dh-now
    check "...without the crash's side files" eq "$(find "$data" -name 'DistantHorizons.sqlite-*' | wc -l)" 0
    crashed
    ds selftest-t1 restore "$old" --no-backup
    check "after a crash, live backup: Distant Horizons kept as it is now" \
        eq "$(cat "$data"/DistantHorizons.sqlite{,-wal,-shm} | xargs)" "dh-crashed wal shm"
    ds selftest-t1 restore "$(basename "$prerestore")" --no-backup
    # A damaged backup changes nothing.
    head -c "$(($(stat -c %s "$backups/$old") / 2))" "$backups/$old" >"$backups/selftest-t1-20260102-000000-manual.tar.gz"
    ds selftest-t1 restore selftest-t1-20260102-000000-manual.tar.gz --no-backup
    check "damaged backup: exit 1, says so" eq "$rc:$(contains "$out" "could not be unpacked" && echo y)" "1:y"
    check "damaged backup: data/ unchanged" eq "$(cat "$data/world/region/r.0.0.mca")" new-chunks
    check "damaged backup: no temporary folders left" eq "$(find "$repo/docker/servers/selftest-t1" -maxdepth 1 -name '.restore-*' | wc -l)" 0
    # Left from a restore that was cut short: stop and explain.
    mkdir "$repo/docker/servers/selftest-t1/.restore-old"
    ds selftest-t1 restore "$old" --no-backup
    check "leftover .restore-old: exit 1, explains" eq "$rc:$(contains "$out" "did not finish" && echo y)" "1:y"
    rmdir "$repo/docker/servers/selftest-t1/.restore-old"
    # Only 5 pre-restore backups are kept.
    for i in 1 2 3 4 5 6; do
        touch -d "2026-01-0$i" "$backups/selftest-t1-2026010$i-000000-prerestore.tar.gz"
    done
    ds selftest-t1 restore "$old"
    check "restore: keeps the newest 5 pre-restore backups" eq "$(find "$backups" -name '*-prerestore.tar.gz' | wc -l)" 5

    # Render compose.yaml as docker.sh would, with BIND_ADDRESS set, and check what it made.
    rendered=$(HOME="$tmp/home" SERVER_NAME=selftest-t1 JAVA_IMAGE=img MC_VERSION=26.3 \
        JAR_FILE=server.jar RAM_ALLOCATION=2G SERVER_PORT=25565 GAME_PORT=25590 RCON_PORT=25591 \
        BIND_ADDRESS=0.0.0.0 ADMIN_NAME=Louis DOCKER_DIR="$repo/docker" HOST_UID=1234 HOST_GID=567 \
        "$real_docker" compose -f "$repo/docker/compose.yaml" \
        --project-directory "$repo/docker/servers/selftest-t1" -p selftest-t1 config --format json)
    query() { python3 -I -c "import json, sys; d = json.load(sys.stdin); print($1)" <<<"$rendered"; }
    check "render: game port on BIND_ADDRESS" eq \
        "$(query 'd["services"]["mc"]["ports"][0]["host_ip"]')" 0.0.0.0
    check "render: RCON stays on 127.0.0.1" eq \
        "$(query 'd["services"]["mc"]["ports"][1]["host_ip"]')" 127.0.0.1
    check "render: both share the restart policy" eq \
        "$(query '[s["restart"] for s in d["services"].values()]')" "['on-failure:3', 'on-failure:3']"
    check "render: both have the time zone and server port" eq \
        "$(query '[(s["environment"]["TZ"], s["environment"]["SERVER_PORT"]) for s in d["services"].values()]')" \
        "[('Europe/London', '25565'), ('Europe/London', '25565')]"
    check "render: the server runs as the host user" eq \
        "$(query '[d["services"]["mc"]["environment"][k] for k in ("UID", "GID")]')" "['1234', '567']"
    check "render: the backups get ADMIN_NAME" eq \
        "$(query 'd["services"]["backups"]["environment"]["ADMIN_NAME"]')" Louis
else
    printf '  skip  real docker checks (docker compose not available)\n'
fi

finish
