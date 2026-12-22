#!/usr/bin/env bash
# ./docker.sh gui and dns as background services, with a throwaway HOME and fake systemctl,
# loginctl, journalctl and python3 on PATH: no real service is touched, no page started.
set -uo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/lib.sh"
: "${tmp:?lib.sh sets it}"

repo="$tmp/my repo"
copy_tooling "$repo" || exit 1
mkdir -p "$repo/scripts" "$repo/gui" "$tmp/home/.config/minecraft-servers" "$tmp/bin"
cp -R -- "$repo_root/scripts/background.sh" "$repo_root/scripts/systemd" "$repo/scripts/"
printf '#!/usr/bin/env bash\necho "dns updater ran"\n' >"$repo/scripts/dns-updater.sh"
chmod +x "$repo/scripts/dns-updater.sh"

# "enable --now UNIT" makes UNIT active unless a "broken" file is there; "disable" stops it.
cat >"$tmp/bin/systemctl" <<EOF
#!/usr/bin/env bash
echo "\$*" >>"$tmp/calls"
unit=\${*: -1}
case "\$2" in
    is-active) [[ -e "$tmp/active-\$unit" ]] ;;
    enable) [[ -e "$tmp/broken" ]] || touch "$tmp/active-\$unit" ;;
    disable) rm -f "$tmp/active-\$unit" ;;
esac
EOF
printf '#!/usr/bin/env bash\necho yes\n' >"$tmp/bin/loginctl"
printf '#!/usr/bin/env bash\necho "its last words"\n' >"$tmp/bin/journalctl"
# The fake python3 prints its own arguments, so $* is not for this shell.
# shellcheck disable=SC2016
printf '#!/usr/bin/env bash\necho "python: $*"\n' >"$tmp/bin/python3"
chmod +x "$tmp"/bin/*

# ds ARGS...: run the copied docker.sh; sets out (stdout+stderr) and rc.
ds() {
    out=$(HOME="$tmp/home" XDG_CONFIG_HOME="$tmp/home/.config" SERVICE_CHECK_SECONDS=0 \
        PATH="$tmp/bin:$PATH" "$repo/docker.sh" "$@" 2>&1)
    rc=$?
}
units="$tmp/home/.config/systemd/user"
gui_unit="$units/minecraft-gui.service"
dns_unit="$units/minecraft-dns-updater.service"

# A port nothing uses, so the check for a busy one passes; and one that is busy.
free=$(python3 -I -c 'import socket
s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')

ds gui --port "$free"
check "gui: runs the page here" contains "$out" "gui/app.py --port $free"
ds dns
check "dns: runs the updater here" contains "$out" "dns updater ran"
for bad in "gui --port x" "gui --port" "gui --port 70000" "gui --later" "dns --port 1" \
    "dns --setup-phone" "dns x"; do
    # Unquoted on purpose: "$bad" holds the command and its option, to be split.
    # shellcheck disable=SC2086
    ds $bad
    check "rejects '$bad' (exit 2)" eq "$rc" 2
done
ds gui --remove-service
check "remove: not installed, says so" eq "$rc:$(contains "$out" "is not installed" && echo y)" "0:y"

python3 -I -c 'import socket, time
s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(); print(s.getsockname()[1], flush=True)
time.sleep(30)' >"$tmp/busy" &
listener=$!
for _ in $(seq 50); do
    [[ -s "$tmp/busy" ]] && break
    sleep 0.1
done
ds gui --install-service --port "$(<"$tmp/busy")"
check "install gui: port in use, says so" eq "$rc:$(contains "$out" "is in use" && echo y)" "1:y"
check "...and installs nothing" test ! -e "$gui_unit"
kill "$listener"
wait "$listener" 2>/dev/null

touch "$tmp/broken"
ds gui --port "$free" --install-service
check "install: a service that won't run fails" eq "$rc" 1
check "...with its messages" contains "$out" "its last words"
check "...and is turned off again" eq "$(tail -n 1 "$tmp/calls")" "--user disable --now minecraft-gui.service"
rm -- "$tmp/broken"

ds gui --install-service --port "$free"
check "install gui: exit 0" eq "$rc" 0
check "install gui: says where" contains "$out" "http://localhost:$free"
check "install gui: this folder and port in the unit" \
    grep -qxF "ExecStart=/usr/bin/env python3 -I \"$repo/gui/app.py\" --port $free" "$gui_unit"
check "install gui: actions outlive the page" grep -qx 'KillMode=process' "$gui_unit"

before=$(<"$gui_unit")
for again in "gui" "gui --port 1" "gui --install-service --port 1"; do
    # Unquoted on purpose, as above.
    # shellcheck disable=SC2086
    ds $again
    check "'$again' while it runs: says so" contains "$out" "already running as a background service"
    check "...with its address, exit 0" eq "$rc:$(contains "$out" "http://localhost:$free" && echo y)" "0:y"
    check "...and starts nothing" not_contains "$out" "python:"
done
check "...and leaves the unit alone" eq "$(<"$gui_unit")" "$before"
ds gui --setup-phone
check "--setup-phone still works while it runs" contains "$out" "app.py --setup-phone --port $free"
ds gui --setup-phone --port 1234
check "...on the port asked for, if any" eq "$out" "python: -I $repo/gui/app.py --setup-phone --port 1234"
ds gui --remove-service
check "remove gui: exit 0" eq "$rc" 0
check "remove gui: the unit is gone" test ! -e "$gui_unit"
ds gui
check "then gui runs here again" contains "$out" "gui/app.py"

ds dns --install-service
check "install dns: needs dns.env" eq "$rc:$(contains "$out" "no settings yet" && echo y)" "1:y"
touch "$tmp/home/.config/minecraft-servers/dns.env"
ds dns --install-service
check "install dns: exit 0" eq "$rc" 0
check "install dns: this folder in the unit" \
    grep -qxF "ExecStart=\"$repo/scripts/dns-updater.sh\"" "$dns_unit"
ds dns
check "dns while it runs: says so" contains "$out" "already running as a background service"
check "...and starts nothing" not_contains "$out" "dns updater ran"

if command -v systemd-analyze >/dev/null; then
    ds gui --install-service --port "$free"
    check "systemd accepts both units" systemd-analyze --user verify "$gui_unit" "$dns_unit"
fi
ds dns --remove-service
check "remove dns: the unit is gone" test ! -e "$dns_unit"

finish
