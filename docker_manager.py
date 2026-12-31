#!/usr/bin/env python3
"""A keyboard-driven terminal interface for managing Docker on Linux."""

from __future__ import annotations

import curses
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence


APP_NAME = "Docker Manager Linux"
CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")).expanduser()
CONFIG_DIR = CONFIG_HOME / "docker-manager-linux"
CONFIG_FILE = CONFIG_DIR / "config.json"
DEFAULT_COLLECTIONS = Path.home() / "Projects" / "docker"
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
DOCKER_INSTALL_URL = "https://get.docker.com"


@dataclass(frozen=True)
class Container:
    container_id: str
    name: str
    image: str
    ports: str
    state: str
    status: str


@dataclass(frozen=True)
class ComposeProject:
    name: str
    directory: Path
    compose_file: Path


def load_collection_path() -> Path:
    try:
        config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise RuntimeError(f"Settings at {CONFIG_FILE} must contain a JSON object.")
        configured_path = config.get("collections_path")
        if isinstance(configured_path, str) and configured_path.strip():
            return Path(configured_path).expanduser()
    except FileNotFoundError:
        pass
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(f"Could not read settings at {CONFIG_FILE}: {error}") from error
    return DEFAULT_COLLECTIONS


def save_collection_path(path: Path) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(
            json.dumps({"collections_path": str(path)}, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as error:
        raise RuntimeError(f"Could not save settings at {CONFIG_FILE}: {error}") from error


def discover_compose_projects(collection_path: Path) -> list[ComposeProject]:
    if not collection_path.is_dir():
        return []

    candidates = [collection_path]
    try:
        candidates.extend(
            child for child in collection_path.iterdir() if child.is_dir() and not child.name.startswith(".")
        )
    except OSError as error:
        raise RuntimeError(f"Could not scan {collection_path}: {error}") from error

    projects: list[ComposeProject] = []
    for directory in candidates:
        for filename in COMPOSE_FILES:
            compose_file = directory / filename
            if compose_file.is_file():
                projects.append(ComposeProject(directory.name, directory, compose_file))
                break
    return sorted(projects, key=lambda project: project.name.casefold())


def parse_containers(output: str) -> list[Container]:
    containers: list[Container] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        containers.append(
            Container(
                container_id=str(item.get("ID", "")),
                name=str(item.get("Names", "")),
                image=str(item.get("Image", "")),
                ports=str(item.get("Ports", "")),
                state=str(item.get("State", "unknown")).lower(),
                status=str(item.get("Status", "")),
            )
        )
    return containers


def format_ports(ports: str) -> str:
    formatted: list[str] = []
    for port in ports.split(","):
        port = port.strip()
        if not port:
            continue
        if "->" not in port:
            formatted.append(port)
            continue

        host, container = port.split("->", 1)
        if ":" not in host:
            formatted.append(port)
            continue

        host_address, host_port = host.rsplit(":", 1)
        if host_address.strip("[]") in ("", "0.0.0.0", "::"):
            display_port = f"{host_port}:{container}"
        else:
            display_port = f"{host}->{container}"
        if display_port not in formatted:
            formatted.append(display_port)

    return ", ".join(formatted)


def truncate_text(value: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(value) <= width:
        return value
    if width == 1:
        return "…"
    return f"{value[:width - 1]}…"


def run_command(
    args: Sequence[str],
    *,
    timeout: int = 30,
    cwd: Optional[Path] = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(args),
            cwd=str(cwd) if cwd else None,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        command = " ".join(args)
        raise RuntimeError(f"Command timed out after {timeout} seconds: {command}") from error


class DockerManagerTUI:
    PAGES = ("Overview", "Running", "Stopped", "Collections", "Help")

    def __init__(self, screen: curses.window) -> None:
        self.screen = screen
        self.page = 0
        self.selected = {1: 0, 2: 0, 3: 0}
        self.collection_path = load_collection_path()
        self.containers: list[Container] = []
        self.projects: list[ComposeProject] = []
        self.docker_error: Optional[str] = None
        self.service_status = "Checking..."
        self.auto_start_status = "Checking..."
        self.message = ""
        self.message_kind = "info"
        self.colors = bool(curses.has_colors())
        self.click_regions: list[tuple[int, int, int, str, object]] = []
        self.quit_requested = False
        self.refresh_data()

    def initialize_colors(self) -> None:
        if self.colors:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, curses.COLOR_CYAN, -1)
            curses.init_pair(2, curses.COLOR_GREEN, -1)
            curses.init_pair(3, curses.COLOR_RED, -1)
            curses.init_pair(4, curses.COLOR_YELLOW, -1)
            curses.init_pair(5, curses.COLOR_WHITE, curses.COLOR_BLUE)
            curses.init_pair(6, curses.COLOR_MAGENTA, -1)
            curses.init_pair(7, curses.COLOR_WHITE, -1)

    def color(self, pair: int, bold: bool = False) -> int:
        value = curses.color_pair(pair) if self.colors else 0
        return value | (curses.A_BOLD if bold else 0)

    def put(self, y: int, x: int, text: str, attr: int = 0, width: Optional[int] = None) -> None:
        height, screen_width = self.screen.getmaxyx()
        if y < 0 or y >= height or x < 0 or x >= screen_width:
            return
        available = screen_width - x
        if width is not None:
            available = min(available, width)
        try:
            self.screen.addnstr(y, x, text, max(0, available), attr)
        except curses.error:
            pass

    def refresh_data(self) -> None:
        try:
            self.service_status = self.get_service_status()
        except RuntimeError as error:
            self.service_status = f"Error: {error}"
        if self.service_status == "not installed":
            self.auto_start_status = "not installed"
        else:
            try:
                self.auto_start_status = self.get_auto_start_status()
            except RuntimeError as error:
                self.auto_start_status = f"Error: {error}"
        self.docker_error = None
        self.containers = []
        if shutil.which("docker"):
            if self.service_status in ("inactive", "not installed"):
                self.docker_error = f"Docker service is {self.service_status}."
            else:
                try:
                    result = run_command(["docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}"])
                    if result.returncode == 0:
                        self.containers = parse_containers(result.stdout)
                    else:
                        self.docker_error = (result.stderr or result.stdout).strip()
                except RuntimeError as error:
                    self.docker_error = str(error)
        self.projects = discover_compose_projects(self.collection_path)

    @staticmethod
    def get_service_status() -> str:
        if shutil.which("systemctl"):
            result = run_command(["systemctl", "is-active", "docker"])
        elif shutil.which("service"):
            result = run_command(["service", "docker", "status"])
        else:
            return "service manager unavailable"
        status = (result.stdout or result.stderr).strip()
        lowered_status = status.casefold()
        if (
            result.returncode == 4
            or "could not be found" in lowered_status
            or "unrecognized service" in lowered_status
        ):
            return "not installed"
        if "not running" in lowered_status:
            return "inactive"
        if " is running" in lowered_status:
            return "active"
        if status:
            return status
        return "unknown"

    @staticmethod
    def get_auto_start_status() -> str:
        if not shutil.which("systemctl"):
            return "systemctl unavailable"
        result = run_command(["systemctl", "is-enabled", "docker"])
        status = (result.stdout or result.stderr).strip()
        if status in ("enabled", "enabled-runtime"):
            return "enabled"
        if status == "not-found":
            return "not installed"
        if status:
            return status
        return "unknown"

    def set_message(self, message: str, kind: str = "info") -> None:
        self.message = message
        self.message_kind = kind

    def run(self) -> None:
        self.initialize_colors()
        self.screen.keypad(True)
        mouse_events, _old_mouse_events = curses.mousemask(curses.ALL_MOUSE_EVENTS)
        button1_events = (
            getattr(curses, "BUTTON1_CLICKED", 0)
            | getattr(curses, "BUTTON1_DOUBLE_CLICKED", 0)
            | getattr(curses, "BUTTON1_PRESSED", 0)
            | getattr(curses, "BUTTON1_RELEASED", 0)
        )
        if not mouse_events & button1_events:
            self.set_message("This terminal does not report mouse clicks; use the keyboard.", "warning")
        curses.curs_set(0)
        while True:
            self.draw()
            key = self.screen.getch()
            if key in (ord("q"), ord("Q")):
                return
            self.handle_key(key)
            if self.quit_requested:
                return

    def draw(self) -> None:
        self.screen.erase()
        self.click_regions = []
        height, width = self.screen.getmaxyx()
        if height < 12 or width < 50:
            self.put(0, 0, f"{APP_NAME} needs a terminal at least 50x12.")
            self.put(2, 0, "Resize the terminal, or press q to quit.")
            self.screen.refresh()
            return

        self.put(0, 2, " DOCKER MANAGER LINUX ", self.color(1, True))
        header_x = max(2, width - 25)
        header = " [q] Quit  [r] Refresh "
        self.put(0, header_x, header, self.color(7))
        for label, key in (("[q] Quit", ord("q")), ("[r] Refresh", ord("r"))):
            label_x = header.find(label)
            self.click_regions.append(
                (0, header_x + label_x, header_x + label_x + len(label), "key", key)
            )
        self.put(1, 1, "\u2500" * (width - 2), self.color(1))
        labels = "   ".join(
            f"[{index + 1}] {name}" if index != self.page else f"\u25b6 {index + 1} {name}"
            for index, name in enumerate(self.PAGES)
        )
        self.put(2, 2, labels, self.color(5, True))
        tab_x = 2
        for index, name in enumerate(self.PAGES):
            label = f"[{index + 1}] {name}" if index != self.page else f"\u25b6 {index + 1} {name}"
            self.click_regions.append((2, tab_x, tab_x + len(label), "page", index))
            tab_x += len(label) + 3
        self.put(3, 1, "\u2500" * (width - 2), self.color(1))

        if self.page == 0:
            self.draw_overview()
        elif self.page in (1, 2):
            self.draw_containers(self.page)
        elif self.page == 3:
            self.draw_projects()
        else:
            self.draw_help()

        if self.message:
            pair = 3 if self.message_kind == "error" else 4 if self.message_kind == "warning" else 2
            self.put(height - 3, 2, self.message, self.color(pair, True))
        footer_y = height - 2
        self.put(footer_y, 1, "\u2500" * (width - 2), self.color(1))
        footer = self.footer_text()
        footer_x = 2
        self.put(height - 1, footer_x, footer, self.color(7))
        footer_actions = {
            0: (
                ("[s] Start Docker", ord("s")),
                ("[x] Stop Docker", ord("x")),
                ("[a] Auto Start", ord("a")),
                ("[c] Clean unused data", ord("c")),
                (
                    "[i] Install Docker"
                    if self.service_status == "not installed"
                    else "[i] Install status",
                    ord("i"),
                ),
                ("[m] Manual guide", ord("m")),
            ),
            1: (
                ("[x] Stop", ord("x")),
                ("[R] Restart", ord("R")),
                ("[l] Logs", ord("l")),
                ("[i] Detail Information", ord("i")),
                ("[d] Delete", ord("d")),
            ),
            2: (
                ("[s] Start", ord("s")),
                ("[i] Detail Information", ord("i")),
                ("[d] Delete", ord("d")),
            ),
            3: (
                ("[u] Compose up", ord("u")),
                ("[d] Compose down", ord("d")),
                ("[p] Path", ord("p")),
            ),
        }
        for label, key in footer_actions.get(self.page, ()):
            label_x = footer.find(label)
            if label_x >= 0:
                label_x += footer_x
                self.click_regions.append((height - 1, label_x, label_x + len(label), "key", key))
        self.screen.refresh()

    def footer_text(self) -> str:
        if self.page == 0:
            install_action = "[i] Install Docker" if self.service_status == "not installed" else "[i] Install status"
            return (
                f"[s] Start Docker  [x] Stop Docker  [a] Auto Start  "
                f"[c] Clean unused data  {install_action}  [m] Manual guide"
            )
        if self.page == 1:
            return "[x] Stop  [R] Restart  [l] Logs  [i] Detail Information  [d] Delete"
        if self.page == 2:
            return "[s] Start  [i] Detail Information  [d] Delete"
        if self.page == 3:
            return "[u] Compose up  [d] Compose down  [p] Path"
        return "[1-5] Navigate  [j/k or arrows] Move  [q] Quit"

    def draw_overview(self) -> None:
        _, width = self.screen.getmaxyx()
        self.put(5, 3, "Docker service", self.color(1, True))
        status_color = 2 if self.service_status == "active" else 4 if self.service_status == "inactive" else 3
        status_attr = self.color(status_color, True)
        self.put(6, 5, self.service_status, status_attr)
        self.put(8, 3, "Docker CLI", self.color(1, True))
        docker_path = shutil.which("docker")
        self.put(9, 5, docker_path or "Not installed", self.color(2 if docker_path else 3))
        running = sum(container.state == "running" for container in self.containers)
        stopped = len(self.containers) - running
        self.put(11, 3, "Containers", self.color(1, True))
        self.put(12, 5, f"{running} running    {stopped} stopped")
        self.put(14, 3, "Compose collection", self.color(1, True))
        self.put(15, 5, str(self.collection_path), width=width - 8)
        self.put(17, 3, f"{len(self.projects)} Compose project(s) detected")
        auto_start_color = 2 if self.auto_start_status == "enabled" else 4
        self.put(19, 3, "Auto Start", self.color(1, True))
        self.put(19, 15, self.auto_start_status, self.color(auto_start_color))
        if self.docker_error:
            self.put(21, 3, f"Docker query error: {self.docker_error}", self.color(3), width=width - 6)
        if self.service_status == "not installed":
            self.put(22, 3, "Docker service is not installed. Use [i] to install it or [m] for the official guide.", self.color(4))

    def visible_containers(self, page: int) -> list[Container]:
        target_state = "running" if page == 1 else "running"
        if page == 1:
            return [container for container in self.containers if container.state == target_state]
        return [container for container in self.containers if container.state != "running"]

    def draw_containers(self, page: int) -> None:
        height, width = self.screen.getmaxyx()
        containers = self.visible_containers(page)
        title = "Running containers" if page == 1 else "Stopped containers"
        available_width = max(0, width - 10)
        column_widths = [8, 8, 5, 7, 5]
        extra_width = max(0, available_width - sum(column_widths) - 4)
        preferred_widths = [22, 24, 26, 19, 12]
        while extra_width:
            grew = False
            for index, preferred_width in enumerate(preferred_widths):
                if column_widths[index] < preferred_width and extra_width:
                    column_widths[index] += 1
                    extra_width -= 1
                    grew = True
            if not grew:
                break
        name_width, image_width, ports_width, status_width, id_width = column_widths
        self.put(5, 3, title, self.color(1, True))
        headers = (
            f"{'NAME':<{name_width}} {'IMAGE':<{image_width}} "
            f"{'PORTS':<{ports_width}} {'STATUS':<{status_width}} {'ID':<{id_width}}"
        )
        self.put(6, 3, headers, self.color(7, True), width=width - 6)
        self.put(7, 3, "\u2500" * min(width - 6, len(headers)), self.color(1))
        if self.docker_error:
            self.put(9, 3, f"Docker is unavailable: {self.docker_error}", self.color(3), width=width - 6)
            self.put(10, 3, "Start the Docker service from Overview, then press r to refresh.", self.color(4))
            return
        if not containers:
            self.put(9, 3, "No containers found.")
            return

        selected = min(self.selected[page], len(containers) - 1)
        self.selected[page] = selected
        visible_rows = max(1, height - 11)
        start = max(0, selected - visible_rows + 1)
        for row, container in enumerate(containers[start : start + visible_rows]):
            y = 8 + row
            attr = self.color(5, True) if start + row == selected else self.color(7)
            line = (
                f"{truncate_text(container.name, name_width):<{name_width}} "
                f"{truncate_text(container.image, image_width):<{image_width}} "
                f"{truncate_text(format_ports(container.ports), ports_width):<{ports_width}} "
                f"{truncate_text(container.status, status_width):<{status_width}} "
                f"{truncate_text(container.container_id, id_width)}"
            )
            self.put(y, 3, line, attr, width=width - 6)
            self.click_regions.append((y, 3, width - 3, "row", start + row))
        self.put(height - 4, 3, f"{selected + 1}/{len(containers)} containers", self.color(6))

    def draw_projects(self) -> None:
        height, width = self.screen.getmaxyx()
        self.put(5, 3, "Docker Compose projects", self.color(1, True))
        self.put(6, 3, f"Collection: {self.collection_path}", self.color(7), width=width - 6)
        self.put(8, 3, f"{'PROJECT':<24} {'COMPOSE FILE':<40} DIRECTORY", self.color(7, True))
        self.put(9, 3, "\u2500" * min(width - 6, 100), self.color(1))
        if not self.collection_path.is_dir():
            self.put(11, 3, "Collection folder does not exist. Use [p] to set its location.", self.color(4))
            return
        if not self.projects:
            self.put(11, 3, "No Compose files found in this folder or its immediate project folders.")
            return

        selected = min(self.selected[3], len(self.projects) - 1)
        self.selected[3] = selected
        visible_rows = max(1, height - 14)
        start = max(0, selected - visible_rows + 1)
        for row, project in enumerate(self.projects[start : start + visible_rows]):
            y = 10 + row
            attr = self.color(5, True) if start + row == selected else self.color(7)
            line = f"{project.name[:23]:<24} {project.compose_file.name:<40} {project.directory}"
            self.put(y, 3, line, attr, width=width - 6)
            self.click_regions.append((y, 3, width - 3, "row", start + row))
        self.put(height - 4, 3, f"{selected + 1}/{len(self.projects)} projects", self.color(6))

    def draw_help(self) -> None:
        lines = [
            "Navigation",
            "  1-5        Switch pages",
            "  Up/Down    Select a container or Compose project",
            "  Mouse      Click a row to select; click tabs or action buttons",
            "  j/k move  |  r refresh  |  q quit",
            "",
            "Running: x stop, R restart, l logs, i details, d stop and remove",
            "Stopped: s start, i details, d remove (removal keeps volumes)",
            "",
            "Collections: detected in ~/Projects/docker and direct subfolders.",
            "Select a project: u runs `docker compose up -d`; d runs `docker compose down`.",
            "Compose down removes containers and networks, but keeps volumes by default.",
            "Press p to change the collection directory.",
            "",
            "Docker service: s start, x stop (sudo may request your password).",
            "Overview: c prunes unused Docker data after confirmation; volumes are kept.",
            "Docker group membership grants root-equivalent privileges.",
            "Official guide: https://docs.docker.com/engine/install/",
        ]
        for offset, line in enumerate(lines):
            attr = self.color(1, True) if line and not line.startswith("  ") else self.color(7)
            self.put(5 + offset, 3, line, attr)

    def handle_key(self, key: int) -> None:
        if key == curses.KEY_MOUSE:
            self.handle_mouse()
            return
        if key in (ord("1"), ord("2"), ord("3"), ord("4"), ord("5")):
            self.page = key - ord("1")
            self.message = ""
            return
        if key == ord("r"):
            self.refresh_and_report()
            return
        if key in (curses.KEY_UP, ord("k")):
            self.move_selection(-1)
            return
        if key in (curses.KEY_DOWN, ord("j")):
            self.move_selection(1)
            return

        if self.page == 0:
            self.handle_overview_key(key)
        elif self.page in (1, 2):
            self.handle_container_key(key)
        elif self.page == 3:
            self.handle_project_key(key)

    def handle_mouse(self) -> None:
        try:
            _device_id, x, y, _z, bstate = curses.getmouse()
        except curses.error:
            return
        click_mask = (
            getattr(curses, "BUTTON1_CLICKED", 0)
            | getattr(curses, "BUTTON1_DOUBLE_CLICKED", 0)
            | getattr(curses, "BUTTON1_PRESSED", 0)
            | getattr(curses, "BUTTON1_RELEASED", 0)
        )
        if not click_mask or not (bstate & click_mask):
            return
        self.handle_mouse_position(y, x)

    def handle_mouse_position(self, y: int, x: int) -> None:
        for region_y, x_start, x_end, kind, payload in reversed(getattr(self, "click_regions", [])):
            if region_y != y or not (x_start <= x < x_end):
                continue
            if kind == "page":
                self.page = int(payload)
                self.message = ""
            elif kind == "row":
                self.selected[self.page] = int(payload)
                self.message = ""
            elif kind == "key":
                key = int(payload)
                if key == ord("q"):
                    self.quit_requested = True
                    return
                self.handle_key(key)
            return

    def move_selection(self, amount: int) -> None:
        if self.page in (1, 2):
            count = len(self.visible_containers(self.page))
        elif self.page == 3:
            count = len(self.projects)
        else:
            return
        if count:
            self.selected[self.page] = (self.selected[self.page] + amount) % count
            self.message = ""

    def handle_overview_key(self, key: int) -> None:
        if key in (ord("s"), ord("x")):
            if self.service_status == "not installed":
                self.set_message("Docker service is not installed. Press [i] to install it first.", "warning")
                return
            if self.service_status == "service manager unavailable":
                self.set_message("No supported service manager (systemctl or service) was found.", "error")
                return
            action = "start" if key == ord("s") else "stop"
            verb = "Start" if action == "start" else "Stop"
            if self.confirm(f"{verb} the Docker service? This may affect all containers."):
                if shutil.which("systemctl"):
                    service_command = ["systemctl", action, "docker"]
                elif shutil.which("service"):
                    service_command = ["service", "docker", action]
                else:
                    self.set_message("No supported service manager (systemctl or service) was found.", "error")
                    return
                self.run_external(["sudo", *service_command], "Docker service")
        elif key == ord("a"):
            if self.auto_start_status not in ("enabled", "disabled"):
                self.set_message(
                    f"Cannot change Auto Start: status is {self.auto_start_status}.",
                    "error",
                )
                return
            action = "disable" if self.auto_start_status == "enabled" else "enable"
            setting = "off" if action == "disable" else "on"
            if self.confirm(
                f"Turn Docker Auto Start {setting}? This changes whether Docker starts at boot "
                "and does not stop it now."
            ):
                self.run_external(
                    ["sudo", "systemctl", action, "docker"],
                    "Docker Auto Start",
                )
        elif key == ord("i"):
            self.install_docker()
        elif key == ord("c"):
            if not shutil.which("docker"):
                self.set_message("Docker CLI is not installed.", "error")
                return
            if self.confirm(
                "Prune unused Docker data across this Docker daemon? This removes all stopped "
                "containers, unused networks, images not used by any container, and build cache. "
                "Volumes are kept."
            ):
                self.run_external(
                    ["docker", "system", "prune", "--all", "--force"],
                    "Clean unused Docker data",
                )
        elif key == ord("m"):
            self.show_text(
                "Official Docker installation",
                [
                    "Choose your Linux distribution in the official Docker Engine guide:",
                    "https://docs.docker.com/engine/install/",
                    "",
                    "After installation, return here and press r to refresh.",
                    "The app's [i] option downloads and runs Docker's convenience script",
                    "from https://get.docker.com using sudo. Review Docker's documentation",
                    "and confirm the prompt before proceeding.",
                ],
            )

    def selected_container(self) -> Optional[Container]:
        containers = self.visible_containers(self.page)
        if not containers:
            return None
        index = min(self.selected[self.page], len(containers) - 1)
        return containers[index]

    def handle_container_key(self, key: int) -> None:
        container = self.selected_container()
        if container is None:
            return
        if self.docker_error:
            self.set_message("Docker is unavailable; resolve the displayed error first.", "error")
            return

        if self.page == 1 and key in (ord("x"), ord("R"), ord("l"), ord("i"), ord("d")):
            if key == ord("x"):
                self.container_command(["stop", container.container_id], f"Stop {container.name}?")
            elif key == ord("R"):
                self.container_command(["restart", container.container_id], f"Restart {container.name}?")
            elif key == ord("l"):
                self.view_logs(container)
            elif key == ord("i"):
                self.view_container_details(container)
            else:
                self.remove_container(container)
        elif self.page == 2 and key in (ord("s"), ord("i"), ord("d")):
            if key == ord("s"):
                self.container_command(["start", container.container_id], f"Start {container.name}?")
            elif key == ord("i"):
                self.view_container_details(container)
            else:
                self.remove_container(container)

    def container_command(self, command: list[str], prompt: str) -> None:
        container = self.selected_container()
        if not container or not self.confirm(prompt):
            return
        try:
            result = run_command(["docker", *command, container.container_id], timeout=120)
        except RuntimeError as error:
            self.set_message(str(error), "error")
            return
        if result.returncode:
            self.set_message((result.stderr or result.stdout).strip() or "Docker command failed.", "error")
        else:
            self.set_message(f"Container action completed: {container.name}")
            self.refresh_data()

    def remove_container(self, container: Container) -> None:
        prompt = (
            f"Stop and remove running container {container.name}?"
            if container.state == "running"
            else f"Remove container {container.name}?"
        )
        if not self.confirm(prompt):
            return
        try:
            result = run_command(["docker", "rm", "--force", container.container_id], timeout=120)
        except RuntimeError as error:
            self.set_message(str(error), "error")
            return
        if result.returncode:
            self.set_message((result.stderr or result.stdout).strip() or "Could not remove container.", "error")
        else:
            self.set_message(f"Removed container {container.name}")
            self.refresh_data()

    def view_logs(self, container: Container) -> None:
        try:
            result = run_command(["docker", "logs", "--tail", "200", container.container_id], timeout=60)
        except RuntimeError as error:
            self.set_message(str(error), "error")
            return
        if result.returncode:
            self.set_message((result.stderr or result.stdout).strip() or "Could not read container logs.", "error")
            return
        output = result.stdout + result.stderr
        self.show_text(f"Logs: {container.name} (last 200 lines)", output.splitlines() or ["No logs available."])

    def view_container_details(self, container: Container) -> None:
        try:
            result = run_command(["docker", "inspect", container.container_id], timeout=60)
        except RuntimeError as error:
            self.set_message(str(error), "error")
            return
        if result.returncode:
            self.set_message((result.stderr or result.stdout).strip() or "Could not inspect container.", "error")
            return
        try:
            inspect_data = json.dumps(json.loads(result.stdout), indent=2).splitlines()
        except json.JSONDecodeError as error:
            self.set_message(f"Could not parse container details: {error}", "error")
            return
        details = [
            f"Name: {container.name}",
            f"Image: {container.image}",
            f"Ports: {format_ports(container.ports) or 'None'}",
            "",
            "Docker inspect:",
            *inspect_data,
        ]
        self.show_text(f"Details: {container.name}", details)

    def handle_project_key(self, key: int) -> None:
        if key == ord("p"):
            self.change_collection_path()
        elif key in (ord("u"), ord("d")):
            if not self.projects:
                self.set_message("No Compose project is available.", "warning")
                return
            project = self.projects[min(self.selected[3], len(self.projects) - 1)]
            compose_command = ["docker", "compose", "-f", str(project.compose_file)]
            if key == ord("u"):
                action = "up"
                args = [*compose_command, "up", "-d"]
                prompt = f"Run docker compose up -d for {project.name}?"
            else:
                action = "down"
                args = [*compose_command, "down"]
                prompt = (
                    f"Run docker compose down for {project.name}? "
                    "This stops and removes its containers and networks, but keeps volumes."
                )
            if self.confirm(prompt):
                self.run_external(
                    args,
                    f"Compose {action}: {project.name}",
                    cwd=project.directory,
                )

    def change_collection_path(self) -> None:
        height, width = self.screen.getmaxyx()
        prompt = "Enter path; Enter saves, Esc cancels."
        self.put(height - 3, 0, " " * (width - 1))
        self.put(height - 3, 2, prompt, self.color(4, True), width=width - 4)
        input_y = height - 1
        input_x = 8
        input_width = max(0, width - input_x - 1)
        raw_path: list[str] = []
        curses.curs_set(1)
        self.screen.move(input_y, input_x)
        self.screen.refresh()
        try:
            while True:
                self.put(input_y, 0, " " * (width - 1))
                self.put(input_y, 2, "Path: ")
                value = "".join(raw_path)
                if len(value) > input_width:
                    visible = "\u2026" + value[-max(0, input_width - 1) :]
                else:
                    visible = value
                self.put(input_y, input_x, visible, width=input_width)
                self.screen.move(input_y, input_x + len(visible))
                self.screen.refresh()

                key = self.screen.get_wch()
                if key in ("\n", "\r", curses.KEY_ENTER, 10, 13):
                    break
                if key == "\x1b":
                    self.set_message("Collection path change cancelled.")
                    return
                if key in ("\b", "\x7f", curses.KEY_BACKSPACE, 8):
                    if raw_path:
                        raw_path.pop()
                elif isinstance(key, str) and key.isprintable():
                    raw_path.append(key)
        finally:
            curses.curs_set(0)
        path_text = "".join(raw_path).strip()
        if not path_text:
            self.set_message("Collection path change cancelled.")
            return
        path = Path(path_text).expanduser()
        try:
            save_collection_path(path)
        except RuntimeError as error:
            self.set_message(str(error), "error")
            return
        self.collection_path = path
        self.refresh_data()
        self.set_message(f"Collection path set to {path}")

    def install_docker(self) -> None:
        self.refresh_data()
        if self.service_status not in ("not installed", "service manager unavailable"):
            if self.service_status == "unknown":
                self.set_message(
                    "Could not determine whether the Docker service is installed. Refresh status or use the official guide.",
                    "warning",
                )
            else:
                self.set_message(
                    f"Docker service is already installed ({self.service_status}). "
                    "Use [s] to start it or [x] to stop it.",
                    "info",
                )
            return
        if not self.confirm(
            "Download and run Docker's official convenience script with sudo? "
            "This installs system software and may change host configuration."
        ):
            return

        script_path: Optional[str] = None
        try:
            request = urllib.request.Request(
                DOCKER_INSTALL_URL,
                headers={"User-Agent": f"{APP_NAME}/1.0"},
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.geturl().split("/", 3)[:3] != ["https:", "", "get.docker.com"]:
                    raise RuntimeError("Docker installer redirected to an unexpected host.")
                script = response.read(2_000_001)
            if len(script) > 2_000_000:
                raise RuntimeError("Downloaded installer exceeded the 2 MB safety limit.")
            with tempfile.NamedTemporaryFile(prefix="docker-install-", suffix=".sh", delete=False) as handle:
                handle.write(script)
                script_path = handle.name
        except (OSError, urllib.error.URLError, RuntimeError) as error:
            self.set_message(f"Could not download the official installer: {error}", "error")
            return

        try:
            self.run_external(["sudo", "sh", script_path], "Official Docker installer")
        finally:
            if script_path:
                try:
                    os.unlink(script_path)
                except OSError as error:
                    self.set_message(f"Installer finished, but temporary file cleanup failed: {error}", "warning")

    def run_external(self, args: list[str], title: str, cwd: Optional[Path] = None) -> None:
        self.screen.clear()
        curses.endwin()
        print(f"{title}\nCommand: {' '.join(args)}\n")
        try:
            result = subprocess.run(args, cwd=str(cwd) if cwd else None, check=False)
            print(f"\nCommand finished with exit code {result.returncode}.")
            print("Press Enter to return to Docker Manager Linux.", end="", flush=True)
            input()
            self.set_message(
                f"{title} completed." if result.returncode == 0 else f"{title} failed with exit code {result.returncode}.",
                "info" if result.returncode == 0 else "error",
            )
        except OSError as error:
            self.set_message(f"Could not run {title}: {error}", "error")
        self.screen.refresh()
        self.refresh_data()

    def confirm(self, prompt: str) -> bool:
        height, width = self.screen.getmaxyx()
        self.screen.erase()
        self.put(2, 2, "Confirm action", self.color(1, True))
        self.put(3, 1, "\u2500" * (width - 2), self.color(1))
        wrapped = textwrap.wrap(prompt, max(1, width - 8), replace_whitespace=False) or [""]
        start_y = max(4, (height - len(wrapped) - 4) // 2)
        for offset, line in enumerate(wrapped):
            self.put(start_y + offset, 3, line, self.color(4, True), width=width - 6)
        buttons = "[y] Confirm    [any other key] Cancel"
        self.put(height - 2, 2, buttons, self.color(7))
        self.screen.refresh()
        confirm_label = "[y] Confirm"
        cancel_label = "[any other key] Cancel"
        confirm_x = 2 + buttons.find(confirm_label)
        cancel_x = 2 + buttons.find(cancel_label)
        confirmation_click_regions = (
            (height - 2, confirm_x, confirm_x + len(confirm_label), True),
            (height - 2, cancel_x, cancel_x + len(cancel_label), False),
        )
        while True:
            key = self.screen.getch()
            if key != curses.KEY_MOUSE:
                return key in (ord("y"), ord("Y"))
            try:
                _device_id, x, y, _z, bstate = curses.getmouse()
            except curses.error:
                continue
            click_mask = (
                getattr(curses, "BUTTON1_CLICKED", 0)
                | getattr(curses, "BUTTON1_DOUBLE_CLICKED", 0)
                | getattr(curses, "BUTTON1_PRESSED", 0)
                | getattr(curses, "BUTTON1_RELEASED", 0)
            )
            if not click_mask or not (bstate & click_mask):
                continue
            for region_y, x_start, x_end, result in confirmation_click_regions:
                if y == region_y and x_start <= x < x_end:
                    return result

    def show_text(self, title: str, lines: list[str]) -> None:
        height, width = self.screen.getmaxyx()
        wrapped: list[str] = []
        for line in lines:
            wrapped.extend(textwrap.wrap(line, max(1, width - 8), replace_whitespace=False) or [""])
        offset = 0
        while True:
            self.screen.erase()
            self.put(1, 2, title, self.color(1, True))
            self.put(2, 1, "\u2500" * (width - 2), self.color(1))
            visible = max(1, height - 5)
            for row, line in enumerate(wrapped[offset : offset + visible]):
                self.put(3 + row, 3, line, self.color(7))
            self.put(height - 2, 2, "Up/Down or PgUp/PgDn to scroll; q or Esc to close", self.color(4))
            self.screen.refresh()
            key = self.screen.getch()
            if key in (ord("q"), 27, ord("Q")):
                break
            if key in (curses.KEY_DOWN, ord("j")):
                offset = min(max(0, len(wrapped) - visible), offset + 1)
            elif key in (curses.KEY_UP, ord("k")):
                offset = max(0, offset - 1)
            elif key == curses.KEY_NPAGE:
                offset = min(max(0, len(wrapped) - visible), offset + visible)
            elif key == curses.KEY_PPAGE:
                offset = max(0, offset - visible)
        self.message = ""

    def refresh_and_report(self) -> None:
        try:
            self.refresh_data()
            self.set_message("Status refreshed.")
        except (OSError, RuntimeError) as error:
            self.set_message(str(error), "error")


def main() -> int:
    if not sys.platform.startswith("linux"):
        print(f"{APP_NAME} currently supports Linux only.", file=sys.stderr)
        return 1
    try:
        curses.wrapper(lambda screen: DockerManagerTUI(screen).run())
    except (curses.error, OSError, RuntimeError) as error:
        print(f"{APP_NAME} could not start: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
