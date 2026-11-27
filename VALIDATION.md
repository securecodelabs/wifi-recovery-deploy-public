# Initial deployment validation

Tested on 2026-11-27 with Ubuntu 26.04.1 amd64, systemd, and an AMD Radeon
RX 9060 XT (`gfx1200`). The existing kernel driver and GPU memory policy were
retained. ROCm 7.2.0 userspace was extracted from the SHA256-pinned AMD packages
listed in the role. Results apply to this environment and these artifact pins.

| Check | Observed result |
| --- | --- |
| YAML lint and Ansible production lint profile | Passed |
| Deployment and verification playbook syntax | Passed |
| Result-validator and service-template tests | 5 passed |
| API / CLI / engine executable versions | 0.1.1 / 0.1.1 / 0.17.2 |
| Engine CPU self-test | Passed as the service account |
| Engine HIP self-test | Passed on the physical GPU |
| systemd unit validation | Passed |
| API readiness | HIP backend, expected versions, ready |
| Generated synthetic PMKID recovery | Exact expected password, verified match |
| CLI JSON information request | Passed |
| Upload identity and idempotent submission | Passed; retry reused the job |
| Conflicting idempotency key | Rejected with HTTP 409 |
| Negative search | Exhausted without recovery |
| Candidate limit and resume | Limit reached, then recovered on the second attempt |
| Serialized queue and stop/resume | Passed |
| Service restart persistence | Identical completed result after restart |
| Unchanged deployment | Zero changed tasks; service not restarted |
| Deliberate activation failure | Occupied alternate port caused readiness failure |
| Automatic rollback | Original unit checksum restored; service active and enabled |
| Persistence across rollback | Identical completed result; then deleted by its test ID |
| Public-file secret scan | No leaks; public API artifact SHA256 explicitly identified |

The failure-injection test exposed a systemd case where an inactive unit becomes
unloaded after daemon reload. The role now permits that specific `reset-failed`
response and continues restoring the prior service. The failure test was repeated
successfully after the correction. A failed activation still returns a failed
Ansible run even when rollback succeeds, so automation cannot mistake it for a
successful deployment.

All recovery inputs were generated synthetic data. Acceptance-test jobs were
removed after verification. The API bound only to loopback. No GitHub release,
image build, hosted CI run, or publication pipeline was used.

See the README for repeatable local checks and target acceptance commands.
Rollback does not undo database schema changes. Power-loss recovery, OS upgrades,
other GPU models and other ROCm versions were not validated in this run.
