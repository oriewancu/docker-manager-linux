import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from docker_manager import DockerManagerTUI, discover_compose_projects, parse_containers, run_command


class FakeScreen:
    def __init__(self, height=12, width=50, key=ord("y")):
        self.height = height
        self.width = width
        self.key = key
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

    def getch(self):
        return self.key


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
            "State": "running",
            "Status": "Up 2 minutes",
        }
        containers = parse_containers(f"{json.dumps(record)}\nnot-json\n")

        self.assertEqual(len(containers), 1)
        self.assertEqual(containers[0].container_id, "abc123")
        self.assertEqual(containers[0].state, "running")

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
    def test_refresh_does_not_query_docker_when_service_is_inactive(
        self, _service_status, _which, run, _projects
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

    @patch("docker_manager.shutil.which", return_value="/usr/bin/docker")
    def test_status_message_does_not_replace_footer_hints(self, _which):
        manager = DockerManagerTUI.__new__(DockerManagerTUI)
        manager.screen = FakeScreen(height=30, width=120)
        manager.colors = False
        manager.page = 0
        manager.message = "Docker service completed."
        manager.message_kind = "info"
        manager.service_status = "inactive"
        manager.collection_path = Path("/tmp/docker")
        manager.containers = []
        manager.projects = []
        manager.docker_error = None

        manager.draw()

        self.assertIn("Docker service completed.", manager.screen.lines[27])
        self.assertIn("[s] Start Docker", manager.screen.lines[29])


if __name__ == "__main__":
    unittest.main()
