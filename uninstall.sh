#!/usr/bin/env bash
set -euo pipefail

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
EXPECTED_APP_DIR="${DATA_HOME}/docker-manager-linux"
LAUNCHER="${HOME}/.local/bin/docker-manager-linux"
DESKTOP_ENTRY="${DATA_HOME}/applications/docker-manager-linux.desktop"
CONFIG_DIR="${CONFIG_HOME}/docker-manager-linux"
CACHE_DIR="${CACHE_HOME}/docker-manager-linux"

if [[ "${APP_DIR}" != "${EXPECTED_APP_DIR}" ]]; then
    printf 'This uninstall script is not running from its expected installation directory:\n%s\n' "${EXPECTED_APP_DIR}" >&2
    printf 'Run the installed copy at %s/uninstall.sh instead.\n' "${EXPECTED_APP_DIR}" >&2
    exit 1
fi

printf '%s\n' "Choose removal mode:"
printf '%s\n' "  1) Remove the application only (keep settings and cache)"
printf '%s\n' "  2) Fully remove the application, settings, and cache"
read -r -p "Selection [1/2, default 1]: " choice

case "${choice}" in
    ""|1) mode="application only" ;;
    2) mode="full removal" ;;
    *) printf '%s\n' "Invalid selection; nothing was removed." >&2; exit 1 ;;
esac

printf 'Confirm %s by typing REMOVE: ' "${mode}"
read -r confirmation
if [[ "${confirmation}" != "REMOVE" ]]; then
    printf '%s\n' "Cancelled; nothing was removed."
    exit 0
fi

rm -f -- "${LAUNCHER}"
rm -f -- "${DESKTOP_ENTRY}"
rm -rf -- "${APP_DIR}"
if [[ "${choice}" == 2 ]]; then
    rm -rf -- "${CONFIG_DIR}" "${CACHE_DIR}"
fi

printf '%s\n' "Docker Manager Linux has been removed (${mode})."
printf '%s\n' "Docker, containers, images, volumes, and Docker configuration were not changed."
