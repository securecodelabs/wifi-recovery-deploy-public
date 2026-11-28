# wifi-recovery-deploy-public

Deploy the public WiFi recovery API, CLI and GPU engine directly onto an existing
Ubuntu amd64 host with Ansible and systemd. No image build is required.

The initial pins are API **0.1.1**, CLI **0.1.1**, engine **0.17.2**, and AMD ROCm
userspace **7.2.0**. Application artifacts and AMD packages are checked against
explicit SHA256 values before use. The GPU driver and any existing GPU tuning
remain host prerequisites.

## Requirements

- A Linux controller, including WSL, with Python 3.13 or newer and OpenSSH.
- An Ubuntu 26.04 amd64 target with systemd, Python 3, outbound HTTPS, and an
  existing service account with sudo access. Tested hardware: Radeon RX 9060 XT.
- A working AMD kernel driver exposing `/dev/kfd` and a render device for HIP.
  CPU operation is available with `wifi_cpu: true`.
- A trusted SSH host key already recorded in the controller's `known_hosts`.

The role adds the account to existing `render` and `video` groups. It downloads
the pinned AMD userspace `.deb` packages and extracts them inside `wifi_root`;
it does not run their installation scripts or install a kernel driver. Native
library dependencies are installed from Ubuntu's configured repositories.
This userspace combination is tested here; it is not a claim of AMD certification
for every Ubuntu/GPU combination.

To use an existing runtime, set `wifi_install_hip_runtime: false` and specify its
library paths in `wifi_runtime_library_dirs`, for example `[/opt/rocm/lib]`.

## Deploy

```sh
git clone https://github.com/securecodelabs/wifi-recovery-deploy-public.git
cd wifi-recovery-deploy-public
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp inventory.example.yml inventory.yml
# Edit inventory.yml with your target and SSH account.
export ANSIBLE_CONFIG="$PWD/ansible.cfg"
ansible-playbook -i inventory.yml deploy.yml --ask-become-pass
```

Use `ansible_ssh_private_key_file` in your private inventory for a dedicated SSH
key. Keep private keys outside this repository. Use an interactive sudo prompt
or Ansible Vault for privileged access; do not commit passwords. `inventory.yml`,
`.local/`, and `reports/` are ignored. The role deliberately requires an existing
account and does not change its SSH or sudo policy.

The API listens on **127.0.0.1:8080** by default. It has no authentication and
accepts uploaded captures and job-control requests. Use an SSH tunnel for remote
access:

```sh
ssh -N -L 8080:127.0.0.1:8080 wifi-service@recovery.example.net
wifi-recovery-client --server http://127.0.0.1:8080 info
```

Only bind it to another interface when access is restricted by your network or
an authenticated gateway. Use this software only for networks and captures you
are authorized to audit.

## Storage and service

The default root is `/home/wifi-service/wifi-suite`:

| Path | Purpose |
| --- | --- |
| `releases/<versions-and-content-hash>/` | API, CLI, engine and bundled kernels |
| `current` | Symlink to the selected release |
| `data/` | Persistent database, uploaded captures, checkpoints and results |
| `cache/` | Writable GPU/compiler cache |
| `runtime/` | Pinned AMD userspace libraries |
| `downloads/` | Checksum-verified source artifacts |
| `verification/` | Synthetic deployment test runner |

The service runs as the existing unprivileged account with a read-only filesystem
view except for its data, cache and private temporary directory. systemd starts
it at boot, restarts it after failures, and allows graceful shutdown before
killing any remaining processes in its control group.

```sh
sudo systemctl status wifi-recovery-api
sudo journalctl -u wifi-recovery-api -n 100 --no-pager
~/wifi-suite/current/bin/wifi-recovery-client --server http://127.0.0.1:8080 info
```

Back up the entire `data/` directory while the service is stopped. A live copy of
only `jobs.sqlite3` can omit WAL transactions. Keep backups private; they contain
captures and recovered passwords.

## Verify locally and on the target

```sh
bash scripts/check.sh
ansible-playbook -i inventory.yml verify.yml --ask-become-pass
# Also restart the service and verify the identical stored result survives:
ansible-playbook -i inventory.yml verify.yml --ask-become-pass -e wifi_verify_restart=true
```

Acceptance tests generate a synthetic PMKID capture and use the deployed engine.
They check the recovered password, upload identity, CLI connectivity, idempotent
submission, conflicting retries, exhaustion, candidate limits, resume, queueing
and stop. They remove only jobs created by that test run. One completed result
is retained between the suite and persistence check; if verification fails, its
identity is available in the Ansible output for diagnosis and cleanup.

Run acceptance tests during a maintenance window with other clients disconnected.
They refuse to begin with active jobs. The optional restart also checks for active
jobs immediately before restarting. These checks do not prevent a different
client from submitting a job in the interval after the check.

## Updates and recovery

Change the desired versions, HTTPS URLs and SHA256 pins together in your private
inventory, then run `deploy.yml` again. Each application set gets a separate
release directory. Staged executable versions and CPU/HIP self-tests must pass
before activation. An unchanged deployment does not restart the service.

Changed deployments refuse to activate while the current API reports queued,
running or stopping jobs. Disconnect job submitters during maintenance. If unit
validation or readiness fails during activation, the role restores the previous
unit, release link and service enablement/state, then reports failure. On a
failed first installation it removes the new unit/link. Downloads and persistent
data are retained for diagnosis.

This rollback covers service configuration and executables, **not database schema
migrations**. Take a stopped-service data backup before changing API versions.
To intentionally return to an older application set, restore its pins and deploy
again. For a runtime update, use a new runtime directory as well as reviewed
package pins; do not overwrite a runtime used by the previous deployment.

No GitHub Actions workflows, releases or image-publication pipelines are needed.
Testing and deployment run from your controller. The repository uses Apache-2.0;
downloaded artifacts retain their own licenses and notices.

Sources: [public API](https://github.com/securecodelabs/wifi-recovery-api-public),
[public CLI](https://github.com/securecodelabs/wifi-recovery-client-public),
[public engine](https://github.com/securecodelabs/wifi-gpu-public),
[AMD package index](https://repo.radeon.com/rocm/apt/7.2/dists/noble/main/binary-amd64/Packages).
