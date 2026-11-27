"""Test service argument boundaries, including Jinja whitespace behavior."""

import pathlib
import shlex
import unittest

import jinja2

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ServiceTemplateTests(unittest.TestCase):
    def test_cpu_and_hip_arguments_remain_separate_from_environment(self):
        environment = jinja2.Environment(trim_blocks=True, lstrip_blocks=True,
                                        undefined=jinja2.StrictUndefined)
        template = environment.from_string(
            (ROOT / "roles/wifi/templates/wifi-recovery-api.service.j2").read_text()
        )
        for cpu, pci in ((True, ""), (False, ""), (False, "0000:01:00.0")):
            with self.subTest(cpu=cpu, pci=pci):
                text = template.render(
                    wifi_service_user="worker", wifi_service_group="worker", wifi_root="/home/worker/suite",
                    wifi_listen_socket="127.0.0.1:8080", wifi_data_dir="/home/worker/suite/data",
                    wifi_max_jobs=64, wifi_max_upload_mib=8, wifi_cpu=cpu, wifi_hip_device=0,
                    wifi_gpu_pci=pci, wifi_cache_dir="/home/worker/suite/cache",
                    wifi_runtime_library_dirs=["/home/worker/suite/runtime/lib"],
                    ansible_facts={"getent_passwd": {"worker": ["x", "1001", "1001", "", "/home/worker"]}},
                )
                lines = text.replace("\\\n", "").splitlines()
                command = next(line.removeprefix("ExecStart=") for line in lines if line.startswith("ExecStart="))
                args = shlex.split(command)
                self.assertNotIn("Environment", command)
                self.assertIn('Environment="HOME=/home/worker"', lines)
                self.assertEqual("--cpu" in args, cpu)
                self.assertEqual("--hip-device" in args, not cpu)
                self.assertEqual("--gpu-pci" in args, bool(pci))
                self.assertIn("KillMode=mixed", lines)
                self.assertIn("ProtectSystem=strict", lines)


if __name__ == "__main__":
    unittest.main()
