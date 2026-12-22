#!/usr/bin/env bash
set -euo pipefail

server_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
# The shared backup script is in archive/scripts/, next to this server folder.
archive_root=$(dirname -- "$server_root")
exec "$archive_root/scripts/backup.sh" "$server_root"