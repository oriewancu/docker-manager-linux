# Docker Manager Linux

A keyboard-driven terminal user interface for Docker on Linux, inspired by the
compact layouts of tools such as `htop` and `btop`. It uses Python's standard
library only; no Python packages need to be installed.

## Requirements

- Linux
- Python 3.9 or newer, including the standard-library `curses` module
- Docker Engine and the Docker CLI for container and Compose actions
- `systemctl` and sudo access to manage the Docker service

Docker is optional when installing the app. The overview detects whether the
Docker service is installed. If it is missing, the installer can download
Docker's official convenience script from `get.docker.com` and run it with sudo
after confirmation. If the service is already installed, the app won't run the
installer again; use the service start/stop actions instead. Review the
[official Engine installation guide](https://docs.docker.com/engine/install/)
for distribution-specific instructions and production recommendations.

## Install

From a checkout of this repository:

```bash
./install.sh
```

The installer checks Python and `curses` first. If they are missing, it offers
to install the required packages using a detected package manager, or prints
instructions for manual installation. It installs the app under
`~/.local/share/docker-manager-linux` and creates the launcher
`~/.local/bin/docker-manager-linux`. It also adds a terminal-based application
shortcut to `${XDG_DATA_HOME:-~/.local/share}/applications`.

If `~/.local/bin` is not on `PATH`, run the launcher by its full path or add
that directory to your shell's `PATH`.

## Use

```bash
docker-manager-linux
```

Use the number keys or mouse to switch pages, Up/Down or `j`/`k` to select items,
or click a container or Compose row to select it. Tabs and footer action
buttons can also be clicked. Mouse support requires a terminal that reports
mouse clicks. Press `q` to quit. The Help page lists the actions available on
each page. Running and stopped container lists show their ports; press `i` for
full container details. Operations that change the Docker service, containers, or Compose
projects ask for confirmation. Service actions use `sudo` and prompt for a
password in the terminal when needed; container actions use the current user's
Docker CLI permissions. When the Docker service is inactive, refresh avoids
querying the Docker CLI so it does not inadvertently trigger systemd socket
activation.

The default Compose collection directory is `~/Projects/docker`. Projects
containing `compose.yaml`, `compose.yml`, `docker-compose.yaml`, or
`docker-compose.yml` are detected in that directory and its immediate
subdirectories. Select a project and press `u` to run `docker compose up -d`.
Press `d` to run `docker compose down`, which stops and removes the project's
containers and networks while keeping volumes by default. Press `p` to choose
another collection directory; the choice is stored in
`${XDG_CONFIG_HOME:-~/.config}/docker-manager-linux/config.json`.

Docker Auto Start is enabled by default on standard Docker Engine installations.
The Overview page shows whether the Docker service is configured to start at
boot. Press `a` to toggle this setting; the app asks for confirmation and uses
`systemctl enable` or `systemctl disable` with sudo. Disabling Auto Start does
not stop Docker if it is already running. Auto Start requires systemd.

Removing a running container stops it first. Container removal does not pass
Docker's `--volumes` option. Compose down runs without `--volumes`, so named
volumes are retained; this app never requests volume removal.

On Overview, press `c` to clean unused Docker data after confirmation. This runs
`docker system prune --all`: it removes all stopped containers, unused networks,
images not used by any container (including unused tagged images), and build
cache across the Docker daemon. Docker volumes are not removed. Because this
cleanup is daemon-wide, it can remove data belonging to other projects too.

## Uninstall

Run the installed uninstaller:

```bash
~/.local/share/docker-manager-linux/uninstall.sh
```

Choose application-only removal or full removal. Full removal also deletes the
app's settings and cache. Neither option removes Docker, containers, images,
volumes, or other Docker data.
