"""Exercise the actual converter preflight tasks, including failure cleanup."""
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
class ConverterSmokeTests(unittest.TestCase):
    def run_smoke(self, fail=False, real=False):
        with tempfile.TemporaryDirectory(prefix="converter-preflight-") as temporary:
            root = pathlib.Path(temporary)
            (root / "release/bin").mkdir(parents=True)
            (root / "release/engine/bin").mkdir(parents=True)
            (root / "tests/fixtures").mkdir(parents=True)
            (root / "data").mkdir()
            shutil.copyfile(ROOT / "tests/fixtures/synthetic.pcapng", root / "tests/fixtures/synthetic.pcapng")
            converter = root / "release/bin/wifi-cap2hashcat"
            engine = root / "release/engine/bin/wifi-gpu"
            if real:
                converter.symlink_to(os.environ["WIFI_TEST_CONVERTER"])
                engine.symlink_to(os.environ["WIFI_TEST_ENGINE"])
            else:
                converter.write_text(f"#!{sys.executable}\nimport sys\nsys.exit({1 if fail else 0})\n")
                engine.write_text(f"#!{sys.executable}\nprint('{{\"input\":{{\"record_count\":1,\"duplicates\":0}}}}')\n")
                converter.chmod(0o700)
                engine.chmod(0o700)
            marker = root / "activated"
            variables = {"wifi_data_dir": str(root / "data"), "wifi_release_dir": str(root / "release"),
                         "wifi_service_user": getpass.getuser(), "wifi_service_group": getpass.getuser(),
                         "wifi_runtime_environment": {}}
            play = [{"hosts": "localhost", "gather_facts": False, "vars": variables,
                     "tasks": [{"ansible.builtin.import_tasks": str(ROOT / "roles/wifi/tasks/converter-smoke.yml")},
                               {"ansible.builtin.copy": {"content": "ok", "dest": str(marker), "mode": "0600"}}]}]
            path = root / "play.json"
            path.write_text(json.dumps(play))
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(path)],
                                    capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(result.returncode == 0, not fail, result.stdout + result.stderr)
            self.assertEqual(marker.exists(), not fail)
            self.assertEqual(list((root / "data").iterdir()), [])

    def test_converter_failure_prevents_activation_and_cleans_work(self):
        self.run_smoke(fail=True)

    def test_success_cleans_work(self):
        self.run_smoke()

    @unittest.skipUnless(os.environ.get("WIFI_TEST_CONVERTER") and os.environ.get("WIFI_TEST_ENGINE"), "Set matched converter/engine paths")
    def test_real_converter_and_engine(self):
        self.run_smoke(real=True)
