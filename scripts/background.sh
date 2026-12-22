#!/usr/bin/env bash
# background.sh {gui|dns} [options]: the server page and the DNS updater, in this terminal or
# as a background service (a systemd user service). Run it as ./docker.sh gui or ./docker.sh dns.
#   (no option)         run it here, until Ctrl+C; if its service is running, just say so
#   --install-service   run it in the background, now and at every boot
#   --remove-service    stop the background service and remove it
# gui also takes --port N and --setup-phone (see gui/app.py).
set -uo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
what=${1:-}
shift
case "$what" in
    gui) unit=minecraft-gui.service title='The server page' ;;
    dns) unit=minecraft-dns-updater.service title='The DNS updater' ;;
    *)
        printf 'usage: background.sh {gui|dns} [--install-service|--remove-service]\n' >&2
        exit 2
        ;;
esac
unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
unit_file="$unit_dir/$unit"

service_running() { systemctl --user is-active --quiet "$unit" 2>/dev/null; }

# The port the installed service uses; nothing if it is not installed.
service_port() {
    sed -n 's/^ExecStart=.*--port \([0-9][0-9]*\).*/\1/p' "$unit_file" 2>/dev/null
}

say_running() {
    printf '%s is already running as a background service; nothing was changed.\n' "$title"
    if [[ "$what" == gui ]]; then
        local port
        port=$(service_port)
        printf 'Open http://localhost:%s\n' "${port:-8765}"
    fi
    printf 'To stop it for good: ./docker.sh %s --remove-service\n' "$what"
}

install_service() {
    local port=$1 text
    if service_running; then
        say_running
        return 0
    fi
    if [[ "$what" == dns && ! -f "${DNS_ENV_FILE:-$HOME/.config/minecraft-servers/dns.env}" ]]; then
        printf 'Error: the DNS updater has no settings yet: see "Shared DNS updater" in scripts/README.md.\n' >&2
        return 1
    fi
    if [[ "$what" == gui ]] && (: <>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
        printf 'Error: port %s is in use. If the page is open in a terminal, stop it there (Ctrl+C) first.\n' "$port" >&2
        return 1
    fi
    mkdir -p -- "$unit_dir" || return 1
    text=$(<"$repo_root/scripts/systemd/$unit") || return 1
    # In a unit file, % starts a specifier, so one in the path is doubled.
    text=${text//@REPO@/"${repo_root//%/%%}"}
    text=${text//@PORT@/"$port"}
    printf '%s\n' "$text" >"$unit_file" || return 1
    systemctl --user daemon-reload || return 1
    systemctl --user enable --now "$unit" || return 1
    # It may start and give up straight away (say, a copy already running in a terminal).
    sleep "${SERVICE_CHECK_SECONDS:-2}"
    if ! service_running; then
        printf 'Error: the service did not stay running, so it was turned off again. Its last messages:\n' >&2
        journalctl --user -u "$unit" -n 8 --no-pager -o cat >&2
        systemctl --user disable --now "$unit" 2>/dev/null
        return 1
    fi
    # Without lingering, user services only run while you are logged in.
    if [[ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)" != yes ]] \
        && ! loginctl enable-linger; then
        printf 'Warning: it will only start once you log in. To start it at boot: sudo loginctl enable-linger %s\n' "$(id -un)" >&2
    fi
    printf '%s now runs in the background, and starts with the PC.\n' "$title"
    [[ "$what" == gui ]] && printf 'Open http://localhost:%s\n' "$port"
    printf 'Its messages: journalctl --user -u %s\n' "$unit"
}

remove_service() {
    if [[ ! -e "$unit_file" ]] && ! service_running; then
        printf '%s is not installed as a background service.\n' "$title"
        return 0
    fi
    systemctl --user disable --now "$unit" || return 1
    rm -f -- "$unit_file"
    systemctl --user daemon-reload
    printf '%s no longer runs in the background.\n' "$title"
}

mode=run port=8765 args=("$@")
while (($#)); do
    case "$what:$1" in
        *:--install-service) mode=install ;;
        *:--remove-service) mode=remove ;;
        dns:-h | dns:--help)
            printf 'usage: ./docker.sh dns [--install-service | --remove-service]\n'
            exit 0
            ;;
        # Not running the page itself, so fine while its service runs.
        gui:--setup-phone | gui:-h | gui:--help) mode=direct ;;
        gui:--port)
            port=${2:-}
            (($# > 1)) && shift
            ;;
        gui:--port=*) port=${1#--port=} ;;
        *)
            printf 'Error: unknown option for %s: %s\n' "$what" "$1" >&2
            exit 2
            ;;
    esac
    shift
done
if [[ ! "$port" =~ ^[1-9][0-9]{0,4}$ ]] || ((port > 65535)); then
    printf 'Error: --port must be a number from 1 to 65535.\n' >&2
    exit 2
fi

case "$mode" in
    install)
        install_service "$port"
        exit
        ;;
    remove)
        remove_service
        exit
        ;;
    run)
        if service_running; then
            say_running
            exit 0
        fi
        ;;
esac
if [[ "$what" == dns ]]; then
    exec "$repo_root/scripts/dns-updater.sh"
fi
# The phone must get the port the service is on, unless told otherwise.
if [[ "$mode" == direct && " ${args[*]}" != *' --port'* && -n "$(service_port)" ]]; then
    args+=(--port "$(service_port)")
fi
exec python3 -I "$repo_root/gui/app.py" "${args[@]}"
