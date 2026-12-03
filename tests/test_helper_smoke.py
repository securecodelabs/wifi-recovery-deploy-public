"""Run the actual pre-activation tasks with synthetic storage and helper failures."""

import getpass
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("ansible-playbook"), "Requires local Linux Ansible tooling")
class HelperSmokeTests(unittest.TestCase):
    def run_smoke(self, helper=None, fail=False, wrong_output=False):
        with tempfile.TemporaryDirectory(prefix="wifi-helper-smoke-") as temporary:
            root = pathlib.Path(temporary)
            release = root / "release"
            (release / "bin").mkdir(parents=True)
            (release / "share").mkdir()
            executable = release / "bin/wifi-wordlists"
            if helper:
                shutil.copyfile(helper, executable)
            else:
                words = "incorrect\n" if wrong_output else "žąsis\nzasis\nŽĄSIS\nZASIS\n"
                executable.write_text(
                    f"#!{sys.executable}\nimport pathlib, sys\n"
                    + ("sys.exit(132)\n" if fail else
                       "pathlib.Path(sys.argv[sys.argv.index('--output') + 1]).write_text("
                       f"{words!r}, encoding='utf-8')\n"), encoding="utf-8")
            executable.chmod(0o755)
            (release / "share/catalog.toml").write_text('''schema_version = 2
storage_dir = "managed-library"
[[wordlists]]
id = "synthetic"
name = "Synthetic preflight fixture"
category = "Test"
description = "Local test only; never downloaded"
source_page = "https://example.invalid/synthetic"
url = "https://example.invalid/synthetic.txt"
filename = "synthetic.txt"
format = "plain"
download_bytes = 16
unpacked_bytes = 16
max_download_bytes = 1024
max_unpacked_bytes = 1024
license = "synthetic-deployment-test"
''', encoding="utf-8")
            marker = root / "activation-reached"
            variables = {"wifi_root": str(root), "wifi_release_dir": str(release),
                         "wifi_service_user": getpass.getuser(), "wifi_runtime_environment": {}}
            play = [{"hosts": "localhost", "gather_facts": False, "vars": variables,
                     "tasks": [{"ansible.builtin.import_tasks": str(ROOT / "roles/wifi/tasks/helper-smoke.yml")},
                               {"ansible.builtin.copy": {"content": "activated", "dest": str(marker),
                                                         "mode": "0600"}}]}]
            fixture = root / "play.json"
            fixture.write_text(json.dumps(play), encoding="utf-8")
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(fixture)],
                                    capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(list(root.glob(".wordlists-smoke-*")), [], result.stdout + result.stderr)
            self.assertFalse((release / "share/managed-library").exists())
            succeeded = not (fail or wrong_output)
            self.assertEqual(result.returncode == 0, succeeded, result.stdout + result.stderr)
            self.assertEqual(marker.exists(), succeeded)
            if fail:
                self.assertIn('"rc": 132', result.stdout)
            if wrong_output:
                self.assertIn("The staged helper did not produce the expected synthetic word variants", result.stdout)

    def test_preparation_failure_prevents_activation_and_cleans_up(self):
        self.run_smoke(fail=True)

    def test_incorrect_variants_prevent_activation_and_clean_up(self):
        self.run_smoke(wrong_output=True)

    def test_success_cleans_up_and_allows_activation(self):
        self.run_smoke()

    @unittest.skipUnless(os.environ.get("WIFI_TEST_WORDLISTS"), "Set WIFI_TEST_WORDLISTS to the real helper")
    def test_real_helper_preparation(self):
        self.run_smoke(helper=os.environ["WIFI_TEST_WORDLISTS"])


if __name__ == "__main__":
    unittest.main()
