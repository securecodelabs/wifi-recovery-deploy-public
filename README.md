# wifi-recovery-deploy-public

Version **0.3.3**. See the [matched v2 releases, examples and upgrade procedure](docs/v2-release.md).

Deploy the public WiFi recovery API, CLI and GPU engine directly onto an existing
Ubuntu amd64 host with Ansible and systemd. No image build is required.

This release deploys the matched v2 API/client/engine, wordlist helper and catalog.
Application URLs and SHA-256 pins identify immutable published assets. Override
the complete version/URL/checksum set together when selecting another release.
AMD ROCm userspace packages remain checksum-pinned. The host driver is a prerequisite.

Version 0.3.3 pins converter 0.4.1 and helper 0.10.2 to prevent concurrent
writers from mixing output files and their reports/manifests. API, client,
engine and catalog contents are unchanged; existing v2 data is retained.

Version 0.3.2 pins helper 0.10.1 to restore download/unpack counters in client
reports. API 0.4.1, client 0.6.0, the engine and converter keep their existing pins.
Existing v2 job and library data is retained.

Version 0.3.1 pins helper 0.10.0, API 0.4.1 and client 0.6.0 for compact
preparation progress, early option validation and optional
`--leet` and custom dictionary substitutions. The acceptance suite checks
originals and substituted words, including variable digit suffixes, using
synthetic captures. Existing v2 job and library data is retained.

Version 0.1.1 selects helper 0.8.1, which fixes Linux preparation on CPUs without
AVX. Existing v2 data stays in place during this patch upgrade; only a first
v1-to-v2 transition requires fresh storage and the stopped-service backup below.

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
| `releases/<versions-and-content-hash>/` | API, CLI, engine/kernels, wordlist helper and catalog |
| `current` | Symlink to the selected release |
| `data-v2/` | Persistent database, uploaded captures, checkpoints and results |
| `cache/` | Writable GPU/compiler cache |
| `runtime/` | Separate directory per AMD package-pin set |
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

Back up the entire `data-v2/` directory while the service is stopped. A live copy of
only `jobs.sqlite3` can omit WAL transactions. Keep backups private; they contain
captures and recovered passwords.

## Verify locally and on the target

GitHub CI runs `scripts/check.sh` on pull requests and pushes to `main`. The
required `Validation` check validates playbooks and runs regression tests; it
does not deploy. The two optional real-binary smoke tests require local
`WIFI_TEST_*` executable paths.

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
release directory. Staged executable versions, engine schema/checkpoint v2,
compact-mask capability and CPU/HIP self-tests must pass before activation.
The staged wordlist helper must also prepare and export a small synthetic
Lithuanian wordlist as the service account, with verified casing and
transliteration. Its temporary storage is removed on success or failure; the
managed library is not used. A failed preparation prevents activation.
Readiness must report API contract v2. An unchanged deployment does not restart the service.

The role checks active recovery and library tasks before dependencies, downloads, runtime extraction or account changes, and checks again immediately before activation. Disconnect job submitters during maintenance. If unit
validation or readiness fails during activation, the role restores the previous
unit, release link and service enablement/state, then reports failure. On a
failed first installation it removes the new unit/link. Downloads and persistent
data are retained for diagnosis.

This rollback covers service configuration and executables, **not database schema
migrations**. Take a stopped-service data backup before changing API versions.
To intentionally return to an older application set, restore its pins and deploy
again. Runtime directories derive from the complete package pins. A pin change stages a separate runtime; the desired unit selects it. Runtime-only changes trigger activation; rollback restores the old unit and therefore its old runtime path. Never override this with a shared mutable runtime directory.

Deployment runs locally and needs no GitHub Actions workflow or container image.
Testing and deployment run from your controller. The repository uses Apache-2.0;
downloaded artifacts retain their own licenses and notices.

Sources: [public API](https://github.com/securecodelabs/wifi-recovery-api-public),
[public CLI](https://github.com/securecodelabs/wifi-recovery-client-public),
[public engine](https://github.com/securecodelabs/wifi-gpu-public),
[AMD package index](https://repo.radeon.com/rocm/apt/7.2/dists/noble/main/binary-amd64/Packages).

## V2 settings and isolated acceptance

The default storage is `data-v2`, including its managed `wordlists` folder. There is no migration or v1 adapter. Before a first upgrade from v1, confirm old work is idle, stop that service and preserve its old data. The role fails closed if an active service cannot answer the v2 idle checks. Back up data while stopped.

`wifi_batch_size` forwards `--batch-size` (zero keeps the engine default). Other settings include `wifi_cpu_threads`, `wifi_workgroup_size`, `wifi_pbkdf2_chunk_size`, `wifi_progress_interval`, separate capture/hash/mask/kernel limits, per-version wordlist size, and free-disk reserve. The unit passes canonical v2 flags and explicit converter/helper/catalog paths.

```sh
python tests/acceptance.py local \
  --api /path/to/wifi-recovery-api --client /path/to/wifi-recovery-client \
  --engine /path/to/wifi-gpu --wordlists /path/to/wifi-wordlists \
  --synth /path/to/wifi-capture-synth --converter /path/to/wifi-cap2hashcat
```

This uses temporary storage, a local synthetic dictionary source and an isolated local server, with no production or external wordlist access. It covers all four modes, Lithuanian preparation, 0–4 digits, native/transliterated passwords, PCAP/PCAPNG conversion, actual recovery, ordered mask files, custom sets, offsets above 2^53, budgets/resume, immutable artifacts, retained versions and readable client output. Add `--gpu-backend opencl --kernel-file /path/to/pbkdf2.cl` for actual GPU override execution on a supported local host.

`tests/test_service_template.py` also checks pre-mutation guard ordering, batch forwarding, runtime-only activation decisions and runs real file/link rollback tasks with an injected failure under temporary storage. It substitutes the systemd/readiness phase; actual service activation still requires the supported target host and is a separate authorized operation.

Capture conversion uses `wifi_converter_version`, `wifi_converter_url` and
`wifi_converter_sha256` together. The converter checksum participates in the
immutable release identity. Only its executable is installed, not the generator.
`wifi_max_capture_bytes` defaults to 67,108,864 (maximum 268,435,456); converted
hashes still obey `wifi_max_hash_bytes`. Preflight converts a checked-in synthetic
capture in temporary data-directory storage and checks it with the staged engine.
Verification uploads that raw capture through the installed client/API and recovers
its known password. Pause submitters and finish in-flight previews/uploads before
maintenance: the existing idle checks cannot observe those requests atomically.
