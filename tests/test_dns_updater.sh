#!/usr/bin/env bash
# scripts/dns-updater.sh: when it updates the record, and how long it waits before the next
# try. curl and sleep are fakes, so nothing is looked up or changed and nothing waits.
set -uo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/lib.sh"

mkdir -p "$tmp/bin"
printf 'DNS_HOSTNAME=test.example\nDNS_UPDATE_URL=https://update.invalid/x\n' >"$tmp/dns.env"
# The IP lookup prints $FAKE_IP (fails if empty); the update prints $FAKE_REPLY.
cat >"$tmp/bin/curl" <<'SCRIPT'
#!/usr/bin/env bash
case "$*" in
    *api.ipify.org*) [[ -n "$FAKE_IP" ]] && printf '%s' "$FAKE_IP" ;;
    *update.invalid*) printf '%s' "$FAKE_REPLY" ;;
esac
SCRIPT
# The last of $ROUNDS waits ends the updater, which otherwise runs forever.
cat >"$tmp/bin/sleep" <<'SCRIPT'
#!/usr/bin/env bash
printf 'waits %s\n' "$1"
echo >>"$ROUNDS_FILE"
(($(wc -l <"$ROUNDS_FILE") < ROUNDS)) || kill "$PPID"
SCRIPT
chmod +x "$tmp/bin/curl" "$tmp/bin/sleep"

# dns IP REPLY [ROUNDS]: that many rounds of the updater (default 1); sets out.
dns() {
    rm -f "$tmp/rounds"
    out=$(ROUNDS=${3:-1} ROUNDS_FILE="$tmp/rounds" FAKE_IP=$1 FAKE_REPLY=$2 DNS_ENV_FILE="$tmp/dns.env" XDG_STATE_HOME="$tmp/state" \
        PATH="$tmp/bin:$PATH" bash "$repo_root/scripts/dns-updater.sh" 2>&1)
}
state="$tmp/state/minecraft-servers/test.example.ip"

dns '' ''
check "no network: tries again in 2 minutes" contains "$out" "waits 120"
check "...and says so" contains "$out" "retrying in 120 seconds"
dns '<html>' ''
check "odd IP reply: tries again in 2 minutes" contains "$out" "waits 120"
dns 192.0.2.1 'ERROR: bad token'
check "failed update: tries again in 2 minutes" contains "$out" "waits 120"
check "...and does not count as done" test ! -e "$state"
dns 192.0.2.1 'ERROR: bad token' 7
check "failures in a row: waits longer each time, up to an hour" \
    eq "$(sed -n 's/^waits //p' <<<"$out" | xargs)" "120 240 480 960 1920 3600 3600"
dns 192.0.2.1 'Updated 1 host'
check "updated: next look in an hour" contains "$out" "waits 3600"
check "...and remembers the address" eq "$(<"$state")" 192.0.2.1
dns 192.0.2.1 'ERROR: must not be asked'
check "unchanged: next look in an hour" contains "$out" "Public IP unchanged."
check "...without an update" contains "$out" "waits 3600"

finish
