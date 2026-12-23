# Only on our own machine

**This page is about the one machine that runs the test site of depositar.** Another
site doesn't need it. That machine does more than serve the site: people and programs
also build images, test and measure on it. These are the rules for living together.

## Who uses which CPUs

The machine has 32. The Pods of k3s use only 16–31, and everything else uses 0–15. So
a build can't slow down the search.

Three files set this, in [`deploy/k3s/host/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/host).
On a new machine, put them in place before k3s starts for the first time:

| File | Goes to |
| --- | --- |
| `phase2.yaml` | The k3s configuration, `/etc/rancher/k3s/config.yaml` |
| `depositaraipods.slice` | `/etc/systemd/system/` |
| `phase2-slice.conf` | `/etc/systemd/system/k3s.service.d/` |

If k3s runs already, every Pod must start again to get the new CPUs: drain the node, stop
k3s, put the files in place, delete `/var/lib/kubelet/cpu_manager_state`, start k3s, and
`uncordon` the node. The site is down while you do this.

To check it, set `K3S_RUNTIME_ENDPOINT` to the socket of containerd,
`K3S_RUNTIME_NAMESPACE` to `k8s.io`, and `K3S_POD_CGROUP` to the folder of the slice
below `/sys/fs/cgroup`. The first line must show `16-31`, and the second command must
find nothing outside:

```sh
systemctl show depositaraipods.slice --property=EffectiveCPUs
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight --pod-affinity \
  --runtime-endpoint "$K3S_RUNTIME_ENDPOINT" \
  --runtime-namespace "$K3S_RUNTIME_NAMESPACE" --pod-cgroup "$K3S_POD_CGROUP"
```

## Work that could disturb the search

Some work needs the disk, the GPUs or many CPUs of the machine for a while. Stay away
from 19:25–20:48 UTC, when the nightly refresh runs. Search for the same things before
and during the work, at least 20 times, and stop and undo the last step if one of these
is true:

- a search takes 25 percent or 250 ms longer than before
- one search in a hundred fails, or one percentage point more than before
- the site runs another version than before
- of the CPUs 0–15, less than 80 percent are idle, or 10 percentage points less than
  before. `LC_ALL=C mpstat -P 0-15 1 60` measures this for a minute.

If you can't say how long a step and its undoing take, don't start it. The commands in
[Check that the time is enough](recovery.md#check-that-the-time-is-enough) stop a step
that doesn't fit.

## Check the models on the GPUs

After work on the GPUs or on k3s, first compare the cards. The scope model has one, the
answer model two and the reranker one. No other program may use them. Then run this. It
makes both language models answer, asks the search API for its version and state, and
lets the reranker sort one text:

```bash
timeout -k 2s "$((GPU_GATE_SECONDS + 2))s" \
  kubectl -n depositarai-shadow exec -i deployment/conversation-api -- \
  timeout -k 2s "${GPU_GATE_SECONDS}s" python -B - "$GPU_WARMUP_SECONDS" \
  "$EXPECTED_API_SHA" "$EXPECTED_MANIFEST" "$EXPECTED_DOCUMENTS" <<'PY'
import json
from pathlib import Path
import sys
import time
from urllib.request import build_opener, ProxyHandler, Request

from depositarai.api.shared.peers import service_address
from depositarai.model_policy import OLLAMA_BASE_URL
from depositarai.operations.shared.runtime_probe import ProbeTransport, probe_models
from depositarai.reranker.contract import validate_order
from depositarai.secrets import read_secret
from depositarai.transport.http import HTTPRequest

budget, revision, manifest, documents = sys.argv[1:]
deadline = time.monotonic() + 45
pending = {"scope", "planner"}
tags = HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ())
while pending:
    for role in tuple(pending):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit("Ollama /api/tags readiness timed out")
        try:
            reply = ProbeTransport(role).send(
                tags, timeout=min(2, remaining), max_bytes=128 * 1024
            )
        except OSError:
            continue
        if reply.status == 200:
            pending.remove(role)
    if pending:
        time.sleep(1)

warm = probe_models(budget_seconds=int(budget), parallel=True)
print(json.dumps(warm, sort_keys=True))
if warm["status"] != "ready":
    raise SystemExit("scope or answer warmup failed")

opener = build_opener(ProxyHandler({}))
headers = {"Authorization": "Bearer " + read_secret(Path("/run/secrets/api_key"))}

def request(url, timeout, *, headers=None, body=None):
    with opener.open(Request(url, data=body, headers=headers or {}), timeout=timeout) as reply:
        return json.loads(reply.read(16384))

api = "http://127.0.0.1:8000"
version = request(api + "/v1/version", 5, headers=headers)
if (version["revision"], version["catalog_manifest_sha256"]) != (revision, manifest):
    raise SystemExit("API commit or catalog identity mismatch")
ready = request(api + "/readyz", 30, headers=headers)
if ready != {"ready": True, "documents": int(documents), "reranker_ready": True}:
    raise SystemExit("catalog, embedding or reranker readiness failed")
reranker = service_address("reranker", 8001)
body = json.dumps({"query": "Taipei", "passages": ["Taipei is in Taiwan."]}).encode()
validate_order(request(reranker + "/rerank", 10, body=body,
                       headers={"Content-Type": "application/json"}), 1)
print("private API and reranker ready")
PY
```

| Name | What it is |
| --- | --- |
| `GPU_GATE_SECONDS` | The time for everything together |
| `GPU_WARMUP_SECONDS` | The time in which both models must load, at most 300 |
| `EXPECTED_API_SHA` | The commit of the running release |
| `EXPECTED_MANIFEST`, `EXPECTED_DOCUMENTS` | The catalog and its number of datasets |

The last line must be `private API and reranker ready`. If not, look at the Pods of the
models, or [go back](release.md#go-back).

## Where the programs of the operator come from

The folder with the programs and the SSH keys of the operator is on a network disk that
others use too. So every release trusts this disk. We accept that for the test site. A
public site should keep both on a disk of its own.

## Folders of earlier releases

Until December 2026, releases ran from `~/releases` and `~/release-tools` in the home of
the refresh account. Nothing new goes there. Delete them when no unit uses them any more.
This prints the units, and then the real path of the Python that each one starts.
[Prepare](release.md#prepare) defines `as_refresh`:

```sh
{
  as_refresh systemctl --user cat depositarai-k3s-{refresh,visibility}.service
  systemctl cat depositarai-trace-expiry.service
} | tee /dev/stderr | sed -En 's/^ExecStart="?([^" ]+).*/\1/p' | xargs sudo readlink -f
```

There must be three units and three paths, and `/releases/` and `/release-tools/` must
not appear. If the unit for the shared searches is a user unit, read it with
`systemctl --user cat` as its account.

## Folders for temporary files

Tests and builds leave large folders behind. Each run makes one folder named
`run-` and something unique in `$SCRATCH_ROOT`. In it, a file `.depositarai-scratch` says
whose it is and whether it can go:

```text
owner: agent-name
purpose: build cache
regenerable: no
```

Write `yes` only when the run is over and everything in the folder can be made again.
Data, results, models and indexes belong somewhere else. Before you write to a finished
folder again, take the lock of `$SCRATCH_ROOT` with `flock` and set the file back to
`no`.

A timer deletes finished folders after seven days. It leaves a folder alone when it finds
a link, a mount or a name in it that it doesn't expect. See what it would delete:

```sh
python3 -I -B scripts/operations/cleanup_scratch.py "$SCRATCH_ROOT" --dry-run
```

To install it, copy `depositarai-scratch-cleanup.service.example` and the timer from
`deploy/systemd` to the user units of the account that owns the folders. The service
reads the paths `SCRATCH_CLEANUP_SCRIPT` and `SCRATCH_ROOT` from the file that it names.
This is its log:

```sh
tail -n 50 -- "${XDG_STATE_HOME:-$HOME/.local/state}/depositarai-scratch-cleanup/cleanup.log"
```

### Move a finished folder to the archive

Stop everything that writes to the folder. `ARCHIVE_DIR` is a new folder on the archive
disk. The commands copy, and then compare twice:

```sh
rsync -aHAXx -- "$RUN_DIR/" "$ARCHIVE_DIR/" &&
  diff -rq --no-dereference -- "$RUN_DIR" "$ARCHIVE_DIR" &&
  archive_delta=$(rsync -aHAXxni --checksum -- "$RUN_DIR/" "$ARCHIVE_DIR/") &&
  test -z "$archive_delta"
```

Delete the original only if all of them succeed.
