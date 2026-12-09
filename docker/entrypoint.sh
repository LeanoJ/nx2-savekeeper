#!/bin/sh
# Make sure the data folder belongs to PUID:PGID, then start savekeeper (which drops to that user).
set -e

DATA_DIR="${DATA_DIR:-/data}"

if [ "$(id -u)" = "0" ] && [ -n "${PUID}" ]; then
    mkdir -p "${DATA_DIR}"
    # Only what belongs to someone else: cheap even with many archives.
    find "${DATA_DIR}" \( ! -user "${PUID}" -o ! -group "${PGID:-${PUID}}" \) \
        -exec chown "${PUID}:${PGID:-${PUID}}" {} + 2>/dev/null || true
fi

exec savekeeper "$@"
