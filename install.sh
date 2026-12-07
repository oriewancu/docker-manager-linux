#!/usr/bin/env bash
set -euo pipefail

APP_NAME="Docker Manager Linux"
SOURCE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
BIN_HOME="${HOME}/.local/bin"
APP_DIR="${DATA_HOME}/docker-manager-linux"
LAUNCHER="${BIN_HOME}/docker-manager-linux"
DESKTOP_ENTRY="${DATA_HOME}/applications/docker-manager-linux.desktop"

say() {
    printf '%s\n' "$*"
}

python_ok() {
    command -v python3 >/dev/null 2>&1 || return 1
    python3 -c 'import sys; import curses; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
}

dependency_command() {
    if command -v apt-get >/dev/null 2>&1; then
        printf '%s' "sudo -A apt-get update && sudo -A apt-get install -y python3 python3-curses"
    elif command -v dnf >/dev/null 2>&1; then
        printf '%s' "sudo -A dnf install -y python3"
    elif command -v pacman >/dev/null 2>&1; then
        printf '%s' "sudo -A pacman -S --needed python"
    elif command -v zypper >/dev/null 2>&1; then
        printf '%s' "sudo -A zypper install -y python3"
    else
        return 1
    fi
}

if ! python_ok; then
    say "${APP_NAME} requires Python 3.9+ with the standard-library curses module."
    if ! dependency="$(dependency_command)"; then
        say "No supported package manager was detected. Install Python 3.9+ and its curses module manually."
        say "Then rerun ./install.sh."
        exit 1
    fi
    say "Suggested dependency command: ${dependency}"
    read -r -p "Install the missing dependency now? [y/N] " answer
    case "${answer}" in
        y|Y|yes|YES)
            case "${dependency}" in
                "sudo -A apt-get update && sudo -A apt-get install -y python3 python3-curses")
                    sudo -A apt-get update
                    sudo -A apt-get install -y python3 python3-curses
                    ;;
                "sudo -A dnf install -y python3") sudo -A dnf install -y python3 ;;
                "sudo -A pacman -S --needed python") sudo -A pacman -S --needed python ;;
                "sudo -A zypper install -y python3") sudo -A zypper install -y python3 ;;
            esac
            if ! python_ok; then
                say "Python or curses is still unavailable. Install it manually and rerun ./install.sh."
                exit 1
            fi
            ;;
        *)
            say "Install Python 3.9+ and curses manually, then rerun ./install.sh."
            exit 1
            ;;
    esac
fi

mkdir -p -- "${APP_DIR}" "${BIN_HOME}"
install -m 0644 "${SOURCE_DIR}/docker_manager.py" "${APP_DIR}/docker_manager.py"
install -m 0644 "${SOURCE_DIR}/README.md" "${APP_DIR}/README.md"
install -m 0644 "${SOURCE_DIR}/LICENSE" "${APP_DIR}/LICENSE"
install -m 0755 "${SOURCE_DIR}/uninstall.sh" "${APP_DIR}/uninstall.sh"

cat >"${LAUNCHER}" <<EOF
#!/usr/bin/env bash
exec python3 "${APP_DIR}/docker_manager.py" "\$@"
EOF
chmod 0755 "${LAUNCHER}"

mkdir -p -- "$(dirname -- "${DESKTOP_ENTRY}")"
DESKTOP_EXEC="$(python3 -c 'import sys; print(sys.argv[1].replace("\\", "\\\\").replace("\"", "\\\"").replace("$", "\\$").replace("`", "\\`").replace("%", "%%"))' "${LAUNCHER}")"
cat >"${DESKTOP_ENTRY}" <<EOF
[Desktop Entry]
Type=Application
Name=${APP_NAME}
Comment=Manage Docker from a keyboard-driven terminal interface
Exec="${DESKTOP_EXEC}"
Terminal=true
Categories=Utility;
EOF
chmod 0644 "${DESKTOP_ENTRY}"

say "Installed ${APP_NAME}."
say "Run: ${LAUNCHER}"
say "Application shortcut: ${DESKTOP_ENTRY}"
case ":${PATH}:" in
    *":${BIN_HOME}:"*) ;;
    *) say "Add ${BIN_HOME} to PATH to run 'docker-manager-linux' from any terminal." ;;
esac
say "Docker itself is optional and is not installed by this script."
