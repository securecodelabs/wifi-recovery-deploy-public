#!/usr/bin/env python3
"""Exercise a deployed API with generated synthetic data and the real engine."""

import argparse
import hashlib
import hmac
import json
import subprocess
import time
import urllib.error
import urllib.request
import uuid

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
    require(result.get("contract") == 1, "Unexpected API contract")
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
        metadata = json.dumps({"pattern": pattern, "candidate_limit": limit, "runtime_seconds": 60})
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n'
            f'{metadata}\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            'filename="deployment-synthetic.hc22000"\r\nContent-Type: application/octet-stream\r\n\r\n'
        ).encode() + synthetic_capture() + f"\r\n--{boundary}--\r\n".encode()
        headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        if key:
            headers["Idempotency-Key"] = key
        job = self.request("/v1/jobs", "POST", body, headers, expected)
        if expected != (409,):
            require(job.get("input_sha256") == hashlib.sha256(synthetic_capture()).hexdigest(),
                    "Uploaded capture identity differs")
            if job["id"] not in self.owned:
                self.owned.append(job["id"])
        return job

    def job(self, job_id):
        return self.request(f"/v1/jobs/{job_id}")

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
        return self.request(f"/v1/jobs/{job_id}/{action}", "POST", b"")

    def cleanup(self, job_id):
        if self.job(job_id)["state"] in ACTIVE:
            self.action(job_id, "stop")
            self.wait(job_id, {"stopped", "recovered", "exhausted", "limit_reached", "failed"})
        self.request(f"/v1/jobs/{job_id}", "DELETE", expected=(204,))

    def quiescent(self):
        offset = 0
        while True:
            page = self.request(f"/v1/jobs?limit=100&offset={offset}")
            require(not any(job["state"] in ACTIVE for job in page["jobs"]),
                    "Stop or finish existing jobs before acceptance tests or restart")
            offset += len(page["jobs"])
            if offset >= page["total"]:
                return
            require(bool(page["jobs"]), "Job pagination made no progress")


def suite(api, client):
    api.quiescent()
    ready = api.request("/readyz")
    require(ready.get("ready") is True, "API is not ready")
    info = subprocess.run([client, "--server", api.url, "--json", "info"],
                          capture_output=True, text=True, timeout=30, check=True)
    json.loads(info.stdout)
    keep = None
    try:
        key = str(uuid.uuid4())
        job_id = api.submit("Deploy000?d", key=key)["id"]
        api.wait(job_id, {"recovered"})
        result = api.request(f"/v1/jobs/{job_id}/result")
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
        validate_result(api.request(f"/v1/jobs/{limited}/result"), limited)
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
        validate_result(api.request(f"/v1/jobs/{queued}/result"), queued)
        keep = job_id
        return {"job_id": job_id, "result_sha256": digest(result), "ready": ready,
                "passed": ["cli", "recovery", "idempotency", "conflict", "exhaustion",
                           "candidate_limit", "resume", "queue", "stop"]}
    finally:
        for owned in api.owned:
            if owned != keep:
                api.cleanup(owned)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("suite")
    run.add_argument("--client", required=True)
    commands.add_parser("quiescent")
    check = commands.add_parser("verify")
    check.add_argument("job_id")
    check.add_argument("--expected-sha", required=True)
    check.add_argument("--delete", action="store_true")
    args = parser.parse_args()
    api = API(args.url)
    if args.command == "suite":
        print(json.dumps(suite(api, args.client)))
    elif args.command == "quiescent":
        api.quiescent()
        print(json.dumps({"quiescent": True}))
    else:
        result = api.request(f"/v1/jobs/{args.job_id}/result")
        validate_result(result, args.job_id)
        require(digest(result) == args.expected_sha, "Persisted result changed")
        if args.delete:
            api.cleanup(args.job_id)
        print(json.dumps({"persistence": "passed", "deleted": args.delete}))


if __name__ == "__main__":
    main()
