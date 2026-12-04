#!/usr/bin/env python3
"""Exercise a deployed API with generated synthetic data and the real engine."""

import argparse
import hashlib
import hmac
import json
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PASSWORD = b"Deploy0007"
ACTIVE = {"queued", "running", "stopping"}


def synthetic_capture():
    ssid = b"deployment-test"
    ap = bytes.fromhex("020000000001")
    station = bytes.fromhex("020000000002")
    pmk = hashlib.pbkdf2_hmac("sha1", PASSWORD, ssid, 4096, 32)
    pmkid = hmac.new(pmk, b"PMK Name" + ap + station, hashlib.sha1).digest()[:16]
    return f"WPA*01*{pmkid.hex()}*{ap.hex()}*{station.hex()}*{ssid.hex()}***\n".encode()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_result(result, job_id):
    require(result.get("contract") == 2, "Unexpected API contract")
    require(result.get("job_id") == job_id, "Wrong result identity")
    require(result.get("state") == "recovered", "Recovery did not finish")
    matches = result.get("engine_result", {}).get("matches", [])
    require(len(matches) == 1, "Expected exactly one synthetic match")
    require(matches[0].get("verified") is True, "Match was not verified")
    require(matches[0].get("password_hex") == PASSWORD.hex(), "Wrong recovered password")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class API:
    def __init__(self, url):
        self.url = url.rstrip("/")
        self.owned = []

    def request(self, path, method="GET", body=None, headers=None, expected=(200,)):
        request = urllib.request.Request(self.url + path, body, headers or {}, method=method)
        try:
            response = urllib.request.urlopen(request, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            data = response.read()
            require(response.status in expected, f"{method} {path}: {response.status}: {data!r}")
            return json.loads(data) if data else None

    def submit(self, pattern, limit=0, key=None, expected=(201,)):
        boundary = "deployment-" + uuid.uuid4().hex
        metadata = json.dumps({"search": {"mode": "mask", "masks": [{"kind": "mask", "value": pattern}], "candidate_limit": str(limit), "time_limit_seconds": "60"}})
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n'
            f'{metadata}\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            'filename="deployment-synthetic.hc22000"\r\nContent-Type: application/octet-stream\r\n\r\n'
        ).encode() + synthetic_capture() + f"\r\n--{boundary}--\r\n".encode()
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        if key:
            headers["Idempotency-Key"] = key
        job = self.request("/v2/jobs", "POST", body, headers, expected)
        if expected != (409,):
            require(job.get("input_sha256") == hashlib.sha256(synthetic_capture()).hexdigest(),
                    "Uploaded capture identity differs")
            if job["id"] not in self.owned:
                self.owned.append(job["id"])
        return job

    def job(self, job_id):
        return self.request(f"/v2/jobs/{job_id}")

    def wait(self, job_id, states, timeout=120):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.job(job_id)
            if job["state"] in states:
                return job
            require(job["state"] in ACTIVE, f"Unexpected terminal job: {job}")
            time.sleep(0.2)
        raise TimeoutError(f"Timed out waiting for {job_id}: {job}")

    def action(self, job_id, action):
        return self.request(f"/v2/jobs/{job_id}/{action}", "POST", b"{}", {"Content-Type": "application/json"})

    def cleanup(self, job_id):
        if self.job(job_id)["state"] in ACTIVE:
            self.action(job_id, "stop")
            self.wait(job_id, {"stopped", "recovered", "exhausted", "limit_reached", "failed"})
        self.request(f"/v2/jobs/{job_id}", "DELETE", expected=(204,))

    def quiescent(self):
        offset = 0
        while True:
            page = self.request(f"/v2/jobs?limit=100&offset={offset}")
            require(not any(job["state"] in ACTIVE for job in page["jobs"]),
                    "Stop or finish existing jobs before acceptance tests or restart")
            offset += len(page["jobs"])
            if offset >= int(page["total"]):
                return
            require(bool(page["jobs"]), "Job pagination made no progress")


def suite(api, client, capture):
    api.quiescent()
    ready = api.request("/readyz")
    require(ready.get("ready") is True, "API is not ready")
    info = subprocess.run([client, "--server", api.url, "--json", "info"],
                          capture_output=True, text=True, timeout=30, check=True)
    json.loads(info.stdout)
    keep = None
    try:
        capture_acceptance(api, client, capture)
        key = str(uuid.uuid4())
        job_id = api.submit("Deploy000?d", key=key)["id"]
        api.wait(job_id, {"recovered"})
        result = api.request(f"/v2/jobs/{job_id}/result")
        validate_result(result, job_id)
        require(api.submit("Deploy000?d", key=key, expected=(200,))["id"] == job_id,
                "Idempotent retry created a different job")
        api.submit("Wrong000?d", key=key, expected=(409,))
        negative = api.submit("Wrong0000")["id"]
        api.wait(negative, {"exhausted"})
        limited = api.submit("Deploy000?d", limit=7)["id"]
        api.wait(limited, {"limit_reached"})
        api.action(limited, "resume")
        resumed = api.wait(limited, {"recovered"})
        require(len(resumed["attempts"]) == 2, "Resume did not record a second attempt")
        validate_result(api.request(f"/v2/jobs/{limited}/result"), limited)
        long_job = api.submit("Absent?d?d?d?d?d?d?d?d")["id"]
        api.wait(long_job, {"running"})
        queued = api.submit("Deploy0007")["id"]
        require(api.job(queued)["state"] == "queued", "Expected serialized GPU queue")
        api.action(queued, "stop")
        api.wait(queued, {"stopped"})
        api.action(long_job, "stop")
        api.wait(long_job, {"stopped"})
        api.action(queued, "resume")
        api.wait(queued, {"recovered"})
        validate_result(api.request(f"/v2/jobs/{queued}/result"), queued)
        keep = job_id
        return {"job_id": job_id, "result_sha256": digest(result), "ready": ready,
                "passed": ["cli", "recovery", "idempotency", "conflict", "exhaustion",
                           "candidate_limit", "resume", "queue", "stop", "raw_capture"]}
    finally:
        for owned in api.owned:
            if owned != keep:
                api.cleanup(owned)


def capture_acceptance(api, client, capture):
    flags = ["--mode", "mask", "--mask", "ABCDEF1?H"]
    base = [client, "--server", api.url]
    preview = json.loads(command([*base, "--json", "preview", "--input", capture, *flags]))
    require(preview["conversion"]["format"] == "pcapng", "Capture was not converted")
    require(preview["input"]["record_count"] == 1, "Wrong converted record count")
    job = json.loads(command([*base, "--json", "submit", capture, *flags]))
    api.owned.append(job["id"])
    require(job["input_sha256"] == hashlib.sha256(Path(capture).read_bytes()).hexdigest(), "Wrong capture identity")
    require(job["artifacts"]["file"]["sha256"] != job["input_sha256"], "Wrong derived identity")
    api.wait(job["id"], {"recovered"})
    result = api.request(f"/v2/jobs/{job['id']}/result")
    matches = result["engine_result"]["matches"]
    require(len(matches) == 1 and matches[0]["verified"] and matches[0]["password_hex"] == b"ABCDEF12".hex(), "Raw capture recovery failed")


def command(argv, codes=(0,)):
    run = subprocess.run(list(map(str, argv)), check=False, capture_output=True, encoding="utf-8", timeout=120)
    require(run.returncode in codes, f"{argv}: exit {run.returncode}\n{run.stdout}\n{run.stderr}")
    return run.stdout


def fixture_catalog(root):
    """Tiny local substitutes for downloads; no external wordlists or captures."""
    files = {"words": b"wrongpass\nABCDEF12\n", "hexwords": b"4142434445463132\n",
             "lt.dic": "2\nąžuolas\nnamas\n".encode(), "subs.dic": b"1\npomidoras\n",
             "lt.aff": b"SET UTF-8\n", "COPYING": b"Synthetic fixture: CC0\n"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = files[self.path.lstrip("/")]
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    catalog = "schema_version = 2\nstorage_dir = 'unused'\n"
    for name in ("words", "hexwords", "lt.dic", "subs.dic"):
        catalog += f"""
[[wordlists]]
id = '{name.split('.')[0]}'
name = 'Synthetic {name}'
category = 'test'
description = 'Local synthetic test data'
source_page = '{base}/'
url = '{base}/{name}'
filename = '{name}'
format = 'plain'
license = 'CC0'
max_download_bytes = 1048576
max_unpacked_bytes = 1048576
sha256 = '{hashlib.sha256(files[name]).hexdigest()}'
"""
        if name.endswith(".dic"):
            catalog += f"""[wordlists.dictionary]
revision = '{'1' * 40}'
aff_url = '{base}/lt.aff'
aff_sha256 = '{hashlib.sha256(files['lt.aff']).hexdigest()}'
license_url = '{base}/COPYING'
license_sha256 = '{hashlib.sha256(files['COPYING']).hexdigest()}'
"""
    path = root / "catalog.toml"
    path.write_text(catalog, encoding="utf-8")
    return server, path


class LocalStack:
    def __init__(self, args, root, catalog):
        self.args, self.root, self.catalog = args, root, catalog
        self.data = root / "data-v2"
        self.api = API("http://127.0.0.1:0")
        self.process = None
        self.log = (root / "api.log").open("w", encoding="utf-8")

    def start(self):
        import socket
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        self.api.url = f"http://127.0.0.1:{port}"
        self.process = subprocess.Popen([
            self.args.api, "--listen", f"127.0.0.1:{port}", "--data-dir", str(self.data),
            "--converter", self.args.converter, "--engine", self.args.engine, "--wordlists", self.args.wordlists,
            "--wordlists-config", str(self.catalog), "--backend", "cpu", "--cpu-threads", "2",
            "--batch-size", "16", "--free-reserve-bytes", "1048576"],
            stdout=self.log, stderr=self.log)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if self.api.request("/readyz")["ready"]:
                    return
            except urllib.error.URLError:
                pass
            require(self.process.poll() is None, (self.root / "api.log").read_text(encoding="utf-8"))
            time.sleep(.1)
        raise TimeoutError("Local API did not become ready")

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            try:
                for job in self.api.request("/v2/jobs?limit=100")["jobs"]:
                    if job["state"] in ACTIVE:
                        self.api.action(job["id"], "stop")
                        self.api.wait(job["id"], {"stopped", "recovered", "exhausted", "limit_reached", "failed"})
            finally:
                self.process.terminate()
                self.process.wait(timeout=30)

    def cli(self, *args, human=False, codes=(0,)):
        flags = [] if human else ["--json"]
        text = command([self.args.client, "--server", self.api.url, *flags, *args], codes)
        return text if human or not text.strip() else json.loads(text)

    def task(self, *args, state="completed"):
        launched = self.cli("wordlists", *args)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            result = self.cli("wordlists", "task")
            require(result["id"] == launched["id"], "Library task identity changed")
            if result["state"] != "running":
                require(result["state"] == state, str(result))
                return result
            time.sleep(.1)
        raise TimeoutError("Library task did not finish")

    def capture(self, password, index):
        suffix = "pcapng" if index % 2 == 0 else "pcap"
        path = self.root / f"synthetic-{index}.{suffix}"
        generated = json.loads(command([self.args.synth, "--output", path, "--password", password,
                                      "--unknown-suffix", "1", "--handshake",
                                      "full" if index % 2 == 0 else "m1-m2", "--json"]))
        require(bool(generated), "Generator produced no summary")
        hashes = path.with_suffix(".hc22000")
        command([self.args.converter, path, "--output", hashes])
        require(hashes.stat().st_size > 0, "Converter produced no records")
        return path

    def recovered(self, hashes, password, flags, expected_execution=None):
        preview = self.cli("preview", "--input", hashes, *flags)
        require(int(preview["valid_candidates"]) > 0, "Empty preview")
        human_preview = self.cli("preview", "--input", hashes, *flags, human=True)
        require(human_preview.startswith("Preview:"), "Compact preview was not human readable")
        job = self.cli("submit", hashes, *flags)
        if hashes.suffix in (".pcap", ".pcapng"):
            require(preview["conversion"]["exported_records"] == "1", "Missing conversion summary")
            require(job["input_sha256"] == hashlib.sha256(hashes.read_bytes()).hexdigest(), "Source identity changed")
            require(job["artifacts"]["file"]["sha256"] != job["input_sha256"], "Source and derived identity were confused")
            saved = self.data / "jobs" / job["id"]
            require(not (saved / "source.capture").exists() and not (saved / "report.json").exists(), "Raw capture/report retained")
        final = self.api.wait(job["id"], {"recovered"})
        if expected_execution:
            for key, value in expected_execution.items():
                require(final["attempts"][-1]["settings"]["execution"][key] == value,
                        f"Execution option {key} was lost")
        result = self.cli("result", job["id"])
        matches = result["engine_result"]["matches"]
        require(matches and all(m["verified"] and m["password_hex"] == password.encode().hex()
                                for m in matches), "Recovery returned the wrong password")
        human = self.cli("result", job["id"], human=True)
        require(not human.lstrip().startswith("{"), "Human result was JSON")
        require("Latest batch candidate:" in self.cli("status", job["id"], human=True),
                "Compact status lost the latest candidate")
        self.cli("watch", job["id"], human=True)
        return job["id"]


def local_execution(args, batch):
    backend = args.gpu_backend or "cpu"
    flags = ["--backend", backend, "--batch-size", str(batch), "--progress-interval", "2"]
    settings = {"backend": backend, "batch_size": batch, "progress_interval_seconds": 2}
    if backend == "cpu":
        flags += ["--cpu-threads", "2"]
        settings["cpu_threads"] = 2
    else:
        flags += ["--device-index", "0", "--workgroup-size", "64", "--pbkdf2-chunk-size", "128"]
        settings.update(device_index=0, workgroup_size=64, pbkdf2_chunk_size=128)
        if args.kernel_file:
            flags += ["--kernel-file", args.kernel_file]
            settings["kernel_file"] = "override"
        if backend == "vulkan":
            flags += ["--allow-software-vulkan=false"]
    return flags, settings


def local_modes(stack, wordlist):
    cases = [
        ("ABCDEF12", ["--mode", "mask", "--mask", "ABCDEF1?H"]),
        ("ąžuolas", ["--mode", "wordlist", "--wordlist-id", wordlist]),
        ("ąžuolas1", ["--mode", "append", "--wordlist-id", wordlist, "--mask", "?d",
                      "--increment", "--increment-min", "0", "--increment-max", "1"]),
        ("Azuolas1", ["--mode", "append", "--wordlist-id", wordlist, "--mask", "1"]),
        ("7azuolas", ["--mode", "prepend", "--wordlist-id", wordlist, "--mask", "7"]),
        ("ąžuolas", ["--mode", "prepend", "--wordlist-id", wordlist, "--mask", "?d",
                     "--increment", "--increment-min", "0", "--increment-max", "0"]),
        ("ąžuolas", ["--mode", "append", "--wordlist-id", wordlist, "--mask", "?d{0,4}"]),
        ("Azuolas02", ["--mode", "append", "--wordlist-id", wordlist, "--mask", "?d{0,2}"]),
        ("02azuolas", ["--mode", "prepend", "--wordlist-id", wordlist, "--mask", "?d{0,2}"]),
    ]
    for index, (password, flags) in enumerate(cases):
        hashes = stack.capture(password, index)
        execution, expected = local_execution(stack.args, 3)
        flags += execution + ["--time-limit", "48h", "--nonce-error-corrections", "0"]
        stack.recovered(hashes, password, flags, expected)
        standalone = ["--wordlist", stack.data / "wordlists/versions" / wordlist / "words.txt"]
        standalone_flags = []
        iterator = iter(flags)
        for flag in iterator:
            if flag == "--wordlist-id":
                next(iterator)
                standalone_flags.extend(standalone)
            elif flag != "--allow-software-vulkan=false":
                standalone_flags.append(flag)
        output = stack.root / f"standalone-{index}.json"
        command([stack.args.engine, "recover", "--hashes", hashes.with_suffix(".hc22000"), "--results-file", output,
                 *standalone_flags])
        require(all(m["password_hex"] == password.encode().hex()
                    for m in json.loads(output.read_text(encoding="utf-8"))["matches"]),
                "Standalone and remote recovery disagree")


def local_options(stack):
    masks = stack.root / "masks.txt"
    masks.write_text("ABCD?1{1}?2?3?4\n", encoding="ascii")
    flags = ["--mode", "mask", "--mask", "wrong000", "--mask-file", str(masks),
             "--mask", "wrong001", "--charset1", "E", "--charset2", "F", "--charset3", "1",
             "--charset4", "2", "--candidate-offset", "1", "--candidate-limit", "1"]
    preview = stack.cli("preview", *flags)
    require(preview["samples"][0]["text"] == "ABCDEF12", "Ordered mask sources or custom sets changed")
    big = stack.cli("preview", "--mode", "mask", "--mask", "?H{14}",
                    "--candidate-offset", "9007199254740993", "--candidate-limit", "1")
    require(big["samples"][0]["position"] == "9007199254740993", "u64 offset lost precision")
    hashes = stack.root / "synthetic-0.hc22000"
    job = stack.recovered(hashes, "ABCDEF12", flags)
    require([m["kind"] for m in stack.api.job(job)["search"]["masks"]] == ["mask", "file", "mask"],
            "Saved mask order differs")
    if stack.args.gpu_backend:
        gpu, execution = local_execution(stack.args, 64)
        stack.recovered(hashes, "ABCDEF12", flags + gpu, execution)
        invalid = stack.root / "invalid-kernel"
        invalid.write_bytes(b"not a compiled or source kernel")
        failed = stack.cli("submit", hashes, "--mode", "mask", "--mask", "ABCDEF12",
                           "--backend", stack.args.gpu_backend, "--kernel-file", invalid)
        failed = stack.api.wait(failed["id"], {"failed"})
        require(failed["error"] and "kernel" in failed["error"].lower(), "Engine cause was lost")
        require("Error" in stack.cli("status", failed["id"], human=True), "Client hid the engine error")
    limited = stack.cli("submit", hashes, "--mode", "mask", "--mask", "Missing?d?d",
                        "--candidate-offset", "50", "--candidate-limit", "1", "--batch-size", "1")
    first = stack.api.wait(limited["id"], {"limit_reached"})
    require(first["progress"]["tested_candidates"] == "1", "Initial offset inflated work")
    hint = stack.cli("status", limited["id"], human=True)
    require(stack.api.url in hint and "--server" in hint, "Follow-up hint lost server context")
    stack.cli("resume", limited["id"], "--candidate-limit", "1", "--cpu-threads", "1")
    second = stack.api.wait(limited["id"], {"limit_reached"})
    require(second["progress"]["tested_candidates"] == "2", "Resume inflated work")
    require(second["attempts"][-1]["settings"]["execution"]["cpu_threads"] == 1, "Resume override was lost")
    source = stack.data / "jobs" / limited["id"] / "input.hc22000"
    source.write_bytes(source.read_bytes().replace(b"WPA", b"WPB", 1))
    stack.cli("resume", limited["id"], codes=(1,))
    require(len(stack.api.job(limited["id"])["attempts"]) == 2, "Changed input was queued")
    stack.api.request("/v1/jobs", expected=(404,))
    stack.cli("pattern", "preview", "password", codes=(2,))
    stack.cli("preview", "--mode", "mask", "--mask", "password", "--runtime", "1", codes=(2,))


def substitution_modes(stack):
    """Recover originals, preset/custom variants and a four-digit hybrid suffix."""
    stack.task("download", "--catalog-id", "subs")
    prepare = ("prepare", "--catalog-id", "subs", "--case", "original", "--transliteration", "ascii")
    preset = stack.task(*prepare, "--leet")["result"]["manifest"]
    mappings = ["A=4", "E=3", "I=1", "O=0", "S=5", "T=7", "a=4", "e=3", "i=1", "o=0", "s=5", "t=7"]
    require(preset["provenance"]["options"]["substitutions"] == mappings, "Leet mappings lost")
    require(preset["lines"] == 2, "Expected original and one combined variant")
    explicit = [arg for mapping in reversed(mappings) for arg in ("--substitute", mapping)]
    require(stack.task(*prepare, *explicit)["result"]["manifest"]["id"] == preset["id"], "Equivalent mappings changed identity")
    custom = stack.task(*prepare, "--substitute", "o=0", "--substitute", "a=4")["result"]["manifest"]["id"]
    human = stack.cli("wordlists", "info", preset["id"], human=True)
    require('"o=0"' in human and "originals + combined variant" in human, "Missing readable mappings")
    preview = stack.cli("preview", "--mode", "append", "--wordlist-id", preset["id"], "--mask", "?d{0,4}")
    require(int(preview["raw_candidates"]) == 22222, "Substituted hybrid range changed")
    cases = [
        ("pomidoras", ["--mode", "wordlist", "--wordlist-id", preset["id"]]),
        ("p0m1d0r45", ["--mode", "wordlist", "--wordlist-id", preset["id"]]),
        ("p0m1d0r450042", ["--mode", "append", "--wordlist-id", preset["id"], "--mask", "?d{0,4}", "--candidate-offset", "11111"]),
        ("p0mid0r4s", ["--mode", "wordlist", "--wordlist-id", custom]),
    ]
    for index, (password, flags) in enumerate(cases, 100):
        capture = stack.capture(password, index)
        execution, expected = local_execution(stack.args, 256)
        stack.recovered(capture, password, flags + execution, expected)
    return [preset["id"], custom]


def local_suite(args):
    with tempfile.TemporaryDirectory(prefix="wifi-v2-acceptance-") as temporary:
        root = Path(temporary)
        source, catalog = fixture_catalog(root)
        stack = LocalStack(args, root, catalog)
        try:
            stack.start()
            info = stack.cli("info", human=True)
            require("Ready:" in info and "Engine:" in info and "Backend:" in info, "Incomplete human info")
            stack.cli("wordlists", "catalog")
            for entry in ("words", "hexwords", "lt"):
                stack.task("download", "--catalog-id", entry)
            stack.task("unpack", "--catalog-id", "words")
            files = stack.cli("wordlists", "files", "--catalog-id", "words")
            imported = stack.task("register", "--catalog-id", "words", "--file", files["files"][0],
                                  "--wordlist-format", "text")["result"]["manifest"]["id"]
            prepared = stack.task("prepare", "--catalog-id", "lt", "--case", "original,capitalize",
                                  "--transliteration", "both")["result"]["manifest"]["id"]
            stack.task("unpack", "--catalog-id", "hexwords")
            hex_id = stack.task("register", "--catalog-id", "hexwords", "--file", "hexwords",
                                "--wordlist-format", "hex")["result"]["manifest"]["id"]
            stack.cli("wordlists", "list", human=True)
            stack.cli("wordlists", "info", prepared, human=True)
            preview = stack.cli("preview", "--mode", "append", "--wordlist-id", prepared,
                                "--mask", "?d?d?d?d", "--increment", "--increment-min", "0", "--increment-max", "4")
            require(int(preview["raw_candidates"]) % 11111 == 0, "Zero-to-four digit expansion is incomplete")
            local_modes(stack, prepared)
            substituted = substitution_modes(stack)
            execution, expected = local_execution(stack.args, 3)
            stack.recovered(root / "synthetic-0.hc22000", "ABCDEF12",
                            ["--mode", "wordlist", "--wordlist-id", hex_id, "--wordlist-format", "hex"]
                            + execution, expected)
            ordered = stack.cli("preview", "--mode", "wordlist", "--wordlist-id", imported,
                                "--wordlist-id", prepared)
            require([v["text"] for v in ordered["samples"][:2]] == ["wrongpass", "ABCDEF12"],
                    "Wordlist order was changed")
            stack.cli("preview", "--mode", "wordlist", "--wordlist-id", hex_id,
                      "--wordlist-id", prepared, codes=(1,))
            local_options(stack)
            stack.task("delete", prepared, "--yes", state="failed")
            # Keep completed job references across a real API restart.
            stack.stop()
            stack.start()
            require(stack.cli("wordlists", "info", prepared)["references"], "References disappeared on restart")
            for job in stack.api.request("/v2/jobs")["jobs"]:
                stack.cli("delete", job["id"], "--yes")
            stack.task("delete", prepared, "--yes")
            stack.task("delete", imported, "--yes")
            stack.task("delete", hex_id, "--yes")
            for wordlist in substituted:
                stack.task("delete", wordlist, "--yes")
            require(stack.cli("wordlists", "list")["versions"] == [], "Library cleanup failed")
            base = suite(stack.api, args.client, str(Path(__file__).parent / "fixtures/synthetic.pcapng"))
            stack.api.cleanup(base["job_id"])
            return {"passed": base["passed"] + ["pcap", "pcapng", "native_utf8", "transliteration",
                    "four_modes", "zero_hybrid", "ordered_sources", "custom_sets", "nondefault_options",
                    "offset_resume", "large_u64", "immutable_artifacts", "library_lifecycle", "human_output",
                    "leet", "custom_substitutions", "substitution_identity", "substituted_digit_suffix"],
                    "gpu_backend": args.gpu_backend}
        finally:
            stack.stop()
            stack.log.close()
            source.shutdown()
            source.server_close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("suite")
    run.add_argument("--client", required=True)
    run.add_argument("--capture", required=True)
    commands.add_parser("quiescent")
    check = commands.add_parser("verify")
    check.add_argument("job_id")
    check.add_argument("--expected-sha", required=True)
    check.add_argument("--delete", action="store_true")
    local = commands.add_parser("local", help="Run all six local executables against isolated synthetic data")
    for binary in ("api", "client", "engine", "wordlists", "synth", "converter"):
        local.add_argument("--" + binary, required=True)
    local.add_argument("--gpu-backend", choices=("opencl", "vulkan", "hip"))
    local.add_argument("--kernel-file")
    args = parser.parse_args()
    if args.command == "local":
        print(json.dumps(local_suite(args), ensure_ascii=True))
        return
    api = API(args.url)
    if args.command == "suite":
        print(json.dumps(suite(api, args.client, args.capture)))
    elif args.command == "quiescent":
        api.quiescent()
        print(json.dumps({"quiescent": True}))
    else:
        result = api.request(f"/v2/jobs/{args.job_id}/result")
        validate_result(result, args.job_id)
        require(digest(result) == args.expected_sha, "Persisted result changed")
        if args.delete:
            api.cleanup(args.job_id)
        print(json.dumps({"persistence": "passed", "deleted": args.delete}))


if __name__ == "__main__":
    main()
