"""Test service argument boundaries, including Jinja whitespace behavior."""

import hashlib
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import unittest

import jinja2
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ServiceTemplateTests(unittest.TestCase):
    def test_staged_engine_must_support_the_complete_v2_contract(self):
        tasks = yaml.safe_load((ROOT / "roles/wifi/tasks/validate.yml").read_text())
        check = next(t for t in tasks if t.get("register") == "wifi_staged_protocol")
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.filters["from_json"] = json.loads
        failed = environment.compile_expression(check["failed_when"])
        current = {"schema": 2, "checkpoint_schema": 2, "mask_repetition": True}
        self.assertFalse(failed(wifi_staged_protocol={"rc": 0, "stdout": json.dumps(current)}))
        for field in current:
            for value in (None, False, 1, "2"):
                protocol = dict(current)
                if value is None:
                    del protocol[field]
                else:
                    protocol[field] = value
                self.assertTrue(failed(wifi_staged_protocol={"rc": 0, "stdout": json.dumps(protocol)}))
        self.assertTrue(failed(wifi_staged_protocol={"rc": 1, "stdout": "not JSON"}))

    def test_idle_check_precedes_mutating_tasks(self):
        tasks = yaml.safe_load((ROOT / "roles/wifi/tasks/main.yml").read_text())
        imports = [task["ansible.builtin.import_tasks"] for task in tasks]
        self.assertLess(imports.index("idle.yml"), imports.index("dependencies.yml"))
        self.assertLess(imports.index("idle.yml"), imports.index("artifacts.yml"))
        self.assertLess(imports.index("idle.yml"), imports.index("runtime.yml"))
        preflight = yaml.safe_load((ROOT / "roles/wifi/tasks/preflight.yml").read_text())
        for task in preflight:
            module = next(key for key in task if key.startswith("ansible.builtin."))
            self.assertIn(module, ("ansible.builtin.assert", "ansible.builtin.stat",
                                   "ansible.builtin.getent", "ansible.builtin.set_fact"))

    def test_runtime_only_change_requires_activation(self):
        tasks = yaml.safe_load((ROOT / "roles/wifi/tasks/activate.yml").read_text())
        expression = next(t["ansible.builtin.set_fact"]["wifi_activation_needed"]
                          for t in tasks if t["name"] == "Decide whether activation changes are needed")
        environment = jinja2.Environment(undefined=jinja2.StrictUndefined)
        environment.filters["hash"] = lambda value, method: hashlib.new(method, value.encode()).hexdigest()
        facts = {"wifi_previous_current": {"stat": {"lnk_source": "/release"}}, "wifi_release_dir": "/release",
                     "wifi_previous_unit_stat": {"stat": {"checksum": hashlib.sha1(b"old runtime").hexdigest()}},
                     "wifi_unit_contents": "new runtime", "wifi_binary_downloads": {"changed": False},
                     "wifi_converter_unpack": {"changed": False}, "wifi_engine_unpack": {"changed": False}, "wifi_catalog_download": {"changed": False}}
        self.assertEqual(environment.from_string(expression).render(**facts).strip(), "True")
        facts["wifi_unit_contents"] = "old runtime"
        self.assertEqual(environment.from_string(expression).render(**facts).strip(), "False")
        facts["wifi_runtime_changed"] = True
        self.assertEqual(environment.from_string(expression).render(**facts).strip(), "True")

    @unittest.skipUnless(shutil.which("ansible-playbook"), "Requires local Linux Ansible tooling")
    def test_actual_file_rollback_restores_previous_unit_and_runtime_selection(self):
        # Execute the role's real copy/link/rescue tasks in temporary directories.
        # systemd and readiness are replaced by an explicit activation failure.
        tasks = yaml.safe_load((ROOT / "roles/wifi/tasks/activate.yml").read_text())
        activation = next(t for t in tasks if "block" in t)
        with tempfile.TemporaryDirectory(prefix="wifi-rollback-") as temporary:
            root = pathlib.Path(temporary)
            old, new = root / "old", root / "new"
            old.mkdir()
            new.mkdir()
            (root / "current").symlink_to(old)
            unit = root / "service.unit"
            previous = 'Environment="LD_LIBRARY_PATH=/isolated/runtime/old"\n'
            desired = 'Environment="LD_LIBRARY_PATH=/isolated/runtime/new"\n'
            unit.write_text(previous)
            import base64
            variables = {"wifi_root": str(root), "wifi_release_dir": str(new), "wifi_unit_path": str(unit),
                             "wifi_service_user": str(os.geteuid()), "wifi_service_group": str(os.getegid()),
                             "wifi_unit_contents": desired,
                             "wifi_previous_current": {"stat": {"exists": True, "lnk_source": str(old)}},
                             "wifi_previous_unit_stat": {"stat": {"exists": True}},
                             "wifi_previous_unit": {"content": base64.b64encode(previous.encode()).decode()}}
            mutations = [t for t in activation["block"]
                         if "ansible.builtin.copy" in t or "ansible.builtin.file" in t]
            restores = [t for t in activation["rescue"]
                        if "ansible.builtin.copy" in t or "ansible.builtin.file" in t]
            # Temporary units belong to the test user; deployed units remain root-owned.
            for task in mutations + restores:
                if "ansible.builtin.copy" in task:
                    task["ansible.builtin.copy"].update(owner=str(os.geteuid()), group=str(os.getegid()))
            play = [{"hosts": "localhost", "gather_facts": False, "vars": variables,
                     "tasks": [{"block": mutations + [{"ansible.builtin.fail": {"msg": "Injected failure"}}],
                                "rescue": restores}]}]
            fixture = root / "rollback.json"
            fixture.write_text(json.dumps(play))
            result = subprocess.run(["ansible-playbook", "-i", "localhost,", "-c", "local", str(fixture)],
                                    capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Injected failure", result.stdout)
            self.assertEqual((root / "current").resolve(), old)
            self.assertEqual(unit.read_text(), previous)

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
                    wifi_max_jobs=64, wifi_max_hash_bytes=8388608, wifi_max_capture_bytes=67108864, wifi_cpu=cpu, wifi_hip_device=0,
                    wifi_max_mask_bytes=1048576, wifi_max_kernel_bytes=1048576,
                    wifi_max_wordlist_bytes=104857600, wifi_free_reserve_bytes=1048576,
                    wifi_batch_size=16, wifi_cpu_threads=2, wifi_workgroup_size=64,
                    wifi_pbkdf2_chunk_size=128, wifi_progress_interval=3,
                    wifi_gpu_pci=pci, wifi_cache_dir="/home/worker/suite/cache",
                    wifi_runtime_library_dirs=["/home/worker/suite/runtime/lib"],
                    ansible_facts={"getent_passwd": {"worker": ["x", "1001", "1001", "", "/home/worker"]}},
                )
                lines = text.replace("\\\n", "").splitlines()
                command = next(line.removeprefix("ExecStart=") for line in lines if line.startswith("ExecStart="))
                args = shlex.split(command)
                self.assertNotIn("Environment", command)
                self.assertIn('Environment="HOME=/home/worker"', lines)
                self.assertEqual(args[args.index("--backend") + 1], "cpu" if cpu else "hip")
                self.assertEqual("--device-index" in args, not cpu)
                self.assertEqual(args[args.index("--batch-size") + 1], "16")
                self.assertEqual(args[args.index("--progress-interval") + 1], "3")
                self.assertIn("--converter", args)
                self.assertEqual(args[args.index("--max-capture-bytes") + 1], "67108864")
                self.assertIn("--wordlists", args)
                self.assertIn("--wordlists-config", args)
                self.assertNotIn("--max-upload-mib", args)
                self.assertEqual("--gpu-pci" in args, bool(pci))
                self.assertIn("KillMode=mixed", lines)
                self.assertIn("ProtectSystem=strict", lines)


if __name__ == "__main__":
    unittest.main()
