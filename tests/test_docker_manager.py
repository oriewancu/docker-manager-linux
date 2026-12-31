import curses
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from docker_manager import (
    ComposeProject,
    DockerManagerTUI,
    discover_compose_projects,
    format_ports,
    parse_containers,
    run_command,
    truncate_text,
)


class FakeScreen:
    def __init__(self, height=12, width=50, key=ord("y")):
        self.height = height
        self.width = width
        self.keys = list(key) if isinstance(key, (list, tuple)) else [key]
        self.lines = {}

    def getmaxyx(self):
        return self.height, self.width

    def addnstr(self, y, x, text, count, _attr):
        line = self.lines.get(y, "")
        self.lines[y] = line[:x].ljust(x) + text[:count] + line[x + count :]

    def erase(self):
        self.lines.clear()

    def refresh(self):
        pass

    def move(self, _y, _x):
        pass

    def getch(self):
        return self.keys.pop(0)

    def get_wch(self):
        return self.keys.pop(0)


class ComposeDiscoveryTests(unittest.TestCase):
    def test_discovers_compose_files_at_root_and_in_directories(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            (root / "compose.yaml").touch()
            service = root / "service"
            service.mkdir()
            (service / "docker-compose.yml").touch()
            nested = service / "nested"
            nested.mkdir()
            (nested / "compose.yml").touch()

            projects = discover_compose_projects(root)

        self.assertEqual([project.name for project in projects], ["service", root.name])
        self.assertEqual(projects[0].compose_file.name, "docker-compose.yml")

    def test_returns_empty_for_a_missing_collection(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            missing = Path(temporary_directory) / "missing"
            self.assertEqual(discover_compose_projects(missing), [])


class ContainerParsingTests(unittest.TestCase):
    def test_parses_docker_json_lines_and_skips_malformed_lines(self):
        record = {
            "ID": "abc123",
            "Names": "web",
            "Image": "nginx:latest",
            "Ports": "0.0.0.0:8080->80/tcp",
            "State": "running",
            "Status": "Up 2 minutes",
        }
        containers = parse_containers(f"{json.dumps(record)}\nnot-json\n")

        self.assertEqual(len(containers), 1)
        self.assertEqual(containers[0].container_id, "abc123")
        self.assertEqual(containers[0].state, "running")
        self.assertEqual(containers[0].ports, "0.0.0.0:8080->80/tcp")

    def test_formats_published_ports_and_removes_duplicate_wildcard_bindings(self):
        self.assertEqual(
            format_ports("0.0.0.0:8083->8082/tcp, :::8083->8082/tcp"),
            "8083:8082/tcp",
        )

    def test_formats_ports_without_losing_specific_bind_address_or_exposed_ports(self):
        self.assertEqual(
            format_ports("127.0.0.1:8083->8082/tcp, 5432/tcp"),
            "127.0.0.1:8083->8082/tcp, 5432/tcp",
        )

    def test_truncates_long_cell_values_with_an_ellipsis(self):
        self.assertEqual(truncate_text("confluentinc/cp-kafka-rest", 12), "confluentin…")
        self.assertEqual(truncate_text("image", 5), "image")

    def test_running_and_stopped_lists_show_ports_column(self):
        containers = parse_containers(
            "\n".join(
                json.dumps(record)
                for record in (
                    {
                        "ID": "run123",
                        "Names": "web",
                        "Image": "confluentinc/cp-kafka-rest:7.6.1",
                        "Ports": "0.0.0.0:8080->80/tcp",
                        "State": "running",
                        "Status": "Up",
                    },
                    {
                        "ID": "stop123",
                        "Names": "db",
                        "Image": "postgres",
                        "Ports": "5432/tcp",
                        "State": "exited",
                        "Status": "Exited",
                    },
                )
            )
        )
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = FakeScreen(height=20, width=120)
        manager.colors = False
        manager.containers = containers
        manager.selected = {1: 0, 2: 0}
        manager.docker_error = None
        manager.click_regions = []

        for page, port in ((1, "8080:80/tcp"), (2, "5432/tcp")):
            manager.screen.erase()
            manager.draw_containers(page)
            self.assertIn("PORTS", manager.screen.lines[6])
            self.assertEqual(len(manager.screen.lines[7]), len(manager.screen.lines[6]))
            self.assertIn(port, manager.screen.lines[8])
            if page == 1:
                self.assertIn("…", manager.screen.lines[8])

    def test_detail_action_is_available_on_running_and_stopped_pages(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.selected = {1: 0, 2: 0}
        manager.containers = parse_containers(
            "\n".join(
                json.dumps(record)
                for record in (
                    {"ID": "run123", "Names": "web", "State": "running"},
                    {"ID": "stop123", "Names": "db", "State": "exited"},
                )
            )
        )
        manager.docker_error = None
        manager.view_container_details = Mock()

        for page in (1, 2):
            manager.page = page
            manager.handle_container_key(ord("i"))

        self.assertEqual(manager.view_container_details.call_count, 2)

    @patch("docker_manager.run_command")
    def test_detail_view_pretty_prints_docker_inspect_output(self, run):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.show_text = Mock()
        container = parse_containers(
            json.dumps(
                {
                    "ID": "abc123",
                    "Names": "web",
                    "Image": "confluentinc/cp-kafka-rest:7.6.1",
                    "State": "running",
                }
            )
        )[0]
        run.return_value = subprocess.CompletedProcess(
            ["docker", "inspect"], 0, stdout='[{"Id":"abc123"}]', stderr=""
        )

        manager.view_container_details(container)

        run.assert_called_once_with(["docker", "inspect", "abc123"], timeout=60)
        manager.show_text.assert_called_once_with(
            "Details: web",
            [
                "Name: web",
                "Image: confluentinc/cp-kafka-rest:7.6.1",
                "Ports: None",
                "",
                "Docker inspect:",
                "[",
                "  {",
                '    "Id": "abc123"',
                "  }",
                "]",
            ],
        )

    def test_command_timeout_is_reported(self):
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            run_command([sys.executable, "-c", "import time; time.sleep(1)"], timeout=0.01)


class DockerServiceTests(unittest.TestCase):
    @patch("docker_manager.run_command")
    @patch("docker_manager.shutil.which", return_value="/usr/bin/systemctl")
    def test_reports_missing_service_unit_as_not_installed(self, _which, run):
        run.return_value = subprocess.CompletedProcess(
            ["systemctl"], 4, stdout="", stderr="Unit docker.service could not be found."
        )

        self.assertEqual(DockerManagerTUI.get_service_status(), "not installed")

    @patch("docker_manager.run_command")
    @patch("docker_manager.shutil.which", return_value="/usr/bin/systemctl")
    def test_reads_enabled_auto_start_state(self, _which, run):
        run.return_value = subprocess.CompletedProcess(
            ["systemctl"], 0, stdout="enabled\n", stderr=""
        )

        self.assertEqual(DockerManagerTUI.get_auto_start_status(), "enabled")
        run.assert_called_once_with(["systemctl", "is-enabled", "docker"])

    @patch("docker_manager.run_command")
    @patch("docker_manager.shutil.which", return_value="/usr/bin/systemctl")
    def test_reads_disabled_auto_start_state(self, _which, run):
        run.return_value = subprocess.CompletedProcess(
            ["systemctl"], 1, stdout="disabled\n", stderr=""
        )

        self.assertEqual(DockerManagerTUI.get_auto_start_status(), "disabled")

    def test_auto_start_action_enables_or_disables_docker_at_boot(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.confirm = Mock(return_value=True)
        manager.run_external = Mock()

        for status, action in (("disabled", "enable"), ("enabled", "disable")):
            manager.auto_start_status = status
            manager.handle_overview_key(ord("a"))
            manager.run_external.assert_called_with(
                ["sudo", "systemctl", action, "docker"],
                "Docker Auto Start",
            )

    def test_auto_start_action_does_not_run_when_confirmation_is_cancelled(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.auto_start_status = "enabled"
        manager.confirm = Mock(return_value=False)
        manager.run_external = Mock()

        manager.handle_overview_key(ord("a"))

        manager.run_external.assert_not_called()

    def test_install_action_does_not_rerun_script_for_existing_service(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.service_status = "active"
        manager.refresh_data = lambda: None
        manager.message = ""
        manager.message_kind = "info"

        with patch.object(manager, "confirm") as confirm:
            manager.install_docker()

        confirm.assert_not_called()
        self.assertIn("already installed", manager.message)

    @patch("docker_manager.shutil.which", return_value="/usr/bin/systemctl")
    def test_service_action_uses_interactive_sudo(self, _which):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.service_status = "active"
        manager.confirm = Mock(return_value=True)
        manager.run_external = Mock()

        manager.handle_overview_key(ord("x"))

        manager.run_external.assert_called_once_with(
            ["sudo", "systemctl", "stop", "docker"], "Docker service"
        )

    @patch("docker_manager.discover_compose_projects", return_value=[])
    @patch("docker_manager.run_command")
    @patch("docker_manager.shutil.which", return_value="/usr/bin/docker")
    @patch.object(DockerManagerTUI, "get_service_status", return_value="inactive")
    @patch.object(DockerManagerTUI, "get_auto_start_status", return_value="disabled")
    def test_refresh_does_not_query_docker_when_service_is_inactive(
        self, _auto_start_status, _service_status, _which, run, _projects
    ):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.collection_path = Path("/tmp/docker")

        manager.refresh_data()

        run.assert_not_called()
        self.assertIn("inactive", manager.docker_error)

    def test_confirmation_wraps_long_prompt_instead_of_truncating(self):
        screen = FakeScreen(width=50)
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = screen
        manager.colors = False

        self.assertTrue(
            manager.confirm(
                "Download and run Docker's official convenience script with sudo? "
                "This installs system software and may change host configuration."
            )
        )
        visible_text = " ".join(" ".join(screen.lines.values()).split())
        self.assertIn("may change host configuration.", visible_text)

    def test_confirmation_ignores_mouse_event_from_action_click(self):
        screen = FakeScreen(key=[curses.KEY_MOUSE, ord("y")])
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = screen
        manager.colors = False

        with patch("docker_manager.curses.getmouse", return_value=(0, 3, 11, 0, curses.BUTTON1_RELEASED)):
            self.assertTrue(manager.confirm("Run action?"))

    def test_confirmation_can_be_accepted_or_cancelled_with_mouse(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.colors = False

        for label, expected in (("[y] Confirm", True), ("[any other key] Cancel", False)):
            screen = FakeScreen(key=curses.KEY_MOUSE)
            manager.screen = screen
            x = 2 + "[y] Confirm    [any other key] Cancel".find(label)
            with patch(
                "docker_manager.curses.getmouse",
                return_value=(0, x, screen.height - 2, 0, curses.BUTTON1_CLICKED),
            ):
                self.assertEqual(manager.confirm("Run action?"), expected)

    def test_footer_click_regions_cover_the_full_action_labels(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = FakeScreen(height=20, width=120)
        manager.colors = False
        manager.message = ""
        manager.message_kind = "info"
        manager.service_status = "active"
        manager.draw_overview = Mock()
        manager.draw_containers = Mock()
        manager.draw_projects = Mock()
        manager.draw_help = Mock()

        for page in range(4):
            manager.page = page
            manager.draw()
            footer_y = manager.screen.height - 1
            regions = {
                (start, end)
                for y, start, end, kind, _payload in manager.click_regions
                if y == footer_y and kind == "key"
            }
            footer_labels = manager.footer_text().split("  ")
            expected_regions = {
                (
                    2 + manager.footer_text().find(label),
                    2 + manager.footer_text().find(label) + len(label),
                )
                for label in footer_labels
            }
            self.assertEqual(regions, expected_regions)

    def test_mouse_click_selects_container_row(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.page = 1
        manager.selected = {1: 0, 2: 0, 3: 0}
        manager.click_regions = [(8, 3, 47, "row", 2)]

        with patch("docker_manager.curses.getmouse", return_value=(0, 10, 8, 0, curses.BUTTON1_CLICKED)):
            manager.handle_mouse()

        self.assertEqual(manager.selected[1], 2)

    def test_mouse_click_changes_page_and_runs_button_action(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.page = 0
        manager.selected = {1: 0, 2: 0, 3: 0}
        manager.message = ""
        manager.click_regions = [
            (2, 2, 18, "page", 1),
            (29, 2, 6, "key", ord("r")),
        ]
        manager.handle_key = Mock()

        manager.handle_mouse_position(2, 5)
        self.assertEqual(manager.page, 1)

        manager.handle_mouse_position(29, 3)
        manager.handle_key.assert_called_once_with(ord("r"))

    def test_mouse_button_click_dispatches_matching_keyboard_action(self):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = FakeScreen()
        manager.click_regions = [(29, 2, 5, "key", ord("x"))]
        manager.handle_key = Mock()

        with patch("docker_manager.curses.getmouse", return_value=(0, 3, 29, 0, curses.BUTTON1_CLICKED)):
            manager.handle_mouse()

        manager.handle_key.assert_called_once_with(ord("x"))

    @patch("docker_manager.shutil.which", return_value="/usr/bin/docker")
    def test_status_message_does_not_replace_footer_hints(self, _which):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = FakeScreen(height=30, width=120)
        manager.colors = False
        manager.page = 0
        manager.message = "Docker service completed."
        manager.message_kind = "info"
        manager.service_status = "inactive"
        manager.auto_start_status = "enabled"
        manager.collection_path = Path("/tmp/docker")
        manager.containers = []
        manager.projects = []
        manager.docker_error = None

        manager.draw()

        self.assertIn("Docker service completed.", manager.screen.lines[27])
        self.assertIn("[s] Start Docker", manager.screen.lines[29])


class DockerCleanupTests(unittest.TestCase):
    def make_manager(self, confirmed):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.confirm = Mock(return_value=confirmed)
        manager.run_external = Mock()
        manager.set_message = Mock()
        return manager

    @patch("docker_manager.shutil.which", return_value="/usr/bin/docker")
    def test_cleanup_confirms_and_prunes_unused_images_and_build_cache(self, _which):
        manager = self.make_manager(confirmed=True)

        manager.handle_overview_key(ord("c"))

        manager.confirm.assert_called_once_with(
            "Prune unused Docker data across this Docker daemon? This removes all stopped "
            "containers, unused networks, images not used by any container, and build cache. "
            "Volumes are kept."
        )
        manager.run_external.assert_called_once_with(
            ["docker", "system", "prune", "--all", "--force"],
            "Clean unused Docker data",
        )

    @patch("docker_manager.shutil.which", return_value="/usr/bin/docker")
    def test_cleanup_does_not_run_when_confirmation_is_cancelled(self, _which):
        manager = self.make_manager(confirmed=False)

        manager.handle_overview_key(ord("c"))

        manager.confirm.assert_called_once()
        manager.run_external.assert_not_called()

    @patch("docker_manager.shutil.which", return_value=None)
    def test_cleanup_reports_missing_docker_cli(self, _which):
        manager = self.make_manager(confirmed=True)

        manager.handle_overview_key(ord("c"))

        manager.set_message.assert_called_once_with("Docker CLI is not installed.", "error")
        manager.confirm.assert_not_called()
        manager.run_external.assert_not_called()


class ComposeActionTests(unittest.TestCase):
    def make_manager(self, confirmed):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.projects = [
            ComposeProject(
                "web",
                Path("/collections/web"),
                Path("/collections/web/docker-compose.yml"),
            )
        ]
        manager.selected = {3: 0}
        manager.confirm = Mock(return_value=confirmed)
        manager.run_external = Mock()
        manager.message = ""
        manager.message_kind = "info"
        return manager

    def test_compose_down_confirms_and_runs_for_selected_project(self):
        manager = self.make_manager(confirmed=True)

        manager.handle_project_key(ord("d"))

        manager.confirm.assert_called_once_with(
            "Run docker compose down for web? "
            "This stops and removes its containers and networks, but keeps volumes."
        )
        manager.run_external.assert_called_once_with(
            [
                "docker",
                "compose",
                "-f",
                "/collections/web/docker-compose.yml",
                "down",
            ],
            "Compose down: web",
            cwd=Path("/collections/web"),
        )

    def test_compose_down_does_not_run_when_cancelled(self):
        manager = self.make_manager(confirmed=False)

        manager.handle_project_key(ord("d"))

        manager.confirm.assert_called_once()
        manager.run_external.assert_not_called()


class CollectionPathInputTests(unittest.TestCase):
    def make_manager(self, keys):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = FakeScreen(height=12, width=80, key=keys)
        manager.colors = False
        manager.collection_path = Path("/old/path")
        manager.refresh_data = Mock()
        manager.message = ""
        manager.message_kind = "info"
        return manager

    @patch("docker_manager.save_collection_path")
    def test_escape_cancels_without_saving_or_refreshing(self, save):
        manager = self.make_manager(["\x1b"])

        with patch("docker_manager.curses.curs_set"):
            manager.change_collection_path()

        save.assert_not_called()
        manager.refresh_data.assert_not_called()
        self.assertEqual(manager.collection_path, Path("/old/path"))
        self.assertEqual(manager.message, "Collection path change cancelled.")
        self.assertIn("Path: ", manager.screen.lines[11])
        self.assertNotIn("[p] Change collection path", manager.screen.lines[11])

    @patch("docker_manager.save_collection_path")
    def test_enter_saves_typed_path_and_backspace_edits_it(self, save):
        manager = self.make_manager(list("/tmp/old") + ["\x7f"] + list("dnew") + ["\n"])

        with patch("docker_manager.curses.curs_set"):
            manager.change_collection_path()

        save.assert_called_once_with(Path("/tmp/oldnew"))
        manager.refresh_data.assert_called_once_with()
        self.assertEqual(manager.collection_path, Path("/tmp/oldnew"))


if __name__ == "__main__":
    unittest.main()
