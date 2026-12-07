import json
import sys
import tempfile
import unittest
from pathlib import Path

from docker_manager import discover_compose_projects, parse_containers, run_command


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


if __name__ == "__main__":
    unittest.main()
