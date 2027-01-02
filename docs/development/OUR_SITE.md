# Our own site

This page is for the maintainers. It is only about the site that we run, and about its machines. It
has what the [handbook](../guide/index.md) leaves out, because no other site needs it. Addresses,
host names and accounts are in our private notes, and never on this page.

## Share the host

The host also builds images and runs tests. These rules keep that away from the search.

### Which logs the timer deletes

The [timer of the handbook](../guide/operations/open-to-visitors.md#limit-the-logs-of-the-machine)
covers one namespace. Ours also covers the monitoring and the ingress of the cluster. Keep their
paths when you replace the service file: compare its `ExecStart` with the installed one first.

### Who uses which CPUs

The host has 32 CPUs. The Pods of k3s use only 16–31, and everything else uses 0–15. Three files in
[`deploy/k3s/host/`](../../deploy/k3s/host/) set this. On a new host, put them in place before k3s
starts for the first time:

| File | Goes to |
| --- | --- |
| `k3s-config.yaml` | The settings of k3s, `/etc/rancher/k3s/config.yaml` |
| `depositaraipods.slice` | `/etc/systemd/system/` |
| `k3s-slice.conf` | `/etc/systemd/system/k3s.service.d/` |

To check it, set `K3S_RUNTIME_ENDPOINT` to the socket of containerd, `K3S_RUNTIME_NAMESPACE` to
`k8s.io`, and `K3S_POD_CGROUP` to the folder of the slice below `/sys/fs/cgroup`. The first command
must show `16-31`, and the second one must find nothing outside:

```sh
systemctl show depositaraipods.slice --property=EffectiveCPUs
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.preflight --pod-affinity \
  --runtime-endpoint "$K3S_RUNTIME_ENDPOINT" \
  --runtime-namespace "$K3S_RUNTIME_NAMESPACE" --pod-cgroup "$K3S_POD_CGROUP"
```

### Work that could disturb the search

Some work needs the disk, the GPUs or many CPUs of the host for a while. Before you start, know how
long each step and its undoing take, and stay away from [the times of the nightly
refresh](../guide/operations.md#what-runs-when). Search for the same things before and during the
work, at least 20 times. Stop and undo the last step if one of these is true:

- A search takes 25 percent or 250 ms longer than before.
- One search in a hundred fails, or one percentage point more than before.
- The site runs another version than before.
- Of the CPUs 0–15, less than 80 percent are idle, or 10 percentage points less than before.
  `LC_ALL=C mpstat -P 0-15 1 60` measures this for a minute.

The commands in [Check that the time is enough](#check-that-the-time-is-enough) stop a step that
doesn't fit. After work on the GPUs or on k3s, [check the
models](#check-the-models-on-the-gpus).

### Check that the time is enough

Run this in the shell before such work. It defines `maintenance_window`, which fails if a step doesn't
fit before the next refresh. Its three numbers are the seconds for the step, for checking it and for
undoing it. `mutate` checks the time and then runs a command. Undoing is always allowed.

```bash
set -euo pipefail
export KUBECONFIG="$HOME/.kube/config"
umask 077
maintenance_window() {
  local now opens clock reserve=0 seconds
  local day=86400 refresh_start=$((19 * 3600 + 25 * 60))
  local refresh_end=$((20 * 3600 + 48 * 60))
  if (( $# != 3 )); then
    printf '%s\n' 'Provide rollout, verification and rollback seconds.' >&2
    return 1
  fi
  for seconds in "$@"; do
    if [[ ! $seconds =~ ^[1-9][0-9]{0,4}$ ]]; then
      printf '%s\n' 'Each phase needs a positive budget in seconds.' >&2
      return 1
    fi
    reserve=$((reserve + seconds))
  done
  now=$(date -u +%s) || return 1
  opens=$(date -ud '2026-12-15 04:30 UTC' +%s) || return 1
  clock=$((now % day))
  if (( now < opens || (clock >= refresh_start && clock < refresh_end) )); then
    printf '%s\n' 'The maintenance window is closed.' >&2
    return 1
  fi
  if (( reserve >= (refresh_start - clock + day) % day )); then
    printf '%s\n' 'Rollout, verification and rollback must finish before 19:25 UTC.' >&2
    return 1
  fi
}
mutate() {
  maintenance_window "${@:1:3}" || return 1
  shift 3
  "$@"
}
```

### Folders for temporary files

Each test or build makes one folder of its own in `$SCRATCH_ROOT`:

```sh
mktemp -d "$SCRATCH_ROOT/run-NAME.XXXXXX"
```

systemd deletes everything there that nobody has read or changed for seven days. So put only things
there that can be made again. Data, results, models and indexes belong somewhere else. A folder that
has to stay longer is safe while a program holds a lock on it with `flock`.

One line for each account sets this up:

```sh
mkdir -p ~/.config/user-tmpfiles.d
echo "e $SCRATCH_ROOT - - - 7d" > ~/.config/user-tmpfiles.d/depositarai-scratch.conf
systemctl --user enable --now systemd-tmpfiles-clean.timer
```

To move a finished folder to the archive, stop everything that writes to it. `ARCHIVE_DIR` is a new
folder there. Delete the original only if all of these commands succeed:

```sh
rsync -aHAXx -- "$RUN_DIR/" "$ARCHIVE_DIR/" &&
  diff -rq --no-dereference -- "$RUN_DIR" "$ARCHIVE_DIR" &&
  archive_delta=$(rsync -aHAXxni --checksum -- "$RUN_DIR/" "$ARCHIVE_DIR/") &&
  test -z "$archive_delta"
```

### Check a shared host

If other people use the same machine, a copy of the models can fill their disk, or a Pod can take a
card that they use. Kubernetes can't see who uses a card outside of it. Before you copy models, move
a GPU or stop something, write down who uses what, and let this command compare it with what you
need. It only reads. If it doesn't exit with 0, don't start.

```sh
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.preflight \
  "$K3S_EVIDENCE" --private-refusal "$K3S_REFUSAL"
```

`K3S_EVIDENCE` is a JSON file with mode 0600, in a folder with mode 0700. Fill it in at most two
minutes before. The refusal goes to a new file, `K3S_REFUSAL`, and names the program, the team, the
card and the folder that are in the way.

| Field | What to write |
| --- | --- |
| `version` | 1 |
| `gpus` | The UUIDs of all cards that the plug-in may hand out |
| `roots` | The real paths of the folders to protect: the model files, the catalogs and everything that the site writes. Resolve claims, Docker volumes and links to the real folder first. |
| `inventory` | One list each for `kubernetes`, `docker` and `host`, with the time (`observed_at`, in seconds since 1970), `complete` and `workloads`. A workload has `id`, `workload` (its name), `team`, `gpu_uuids` and `mounts`. Include Pods that wait and folders that are mounted read-only. Set `complete` to true only if you could see everything. |
| `cache` | The target folder `root` with its `device` and `inode`, the account that writes (`writer_uid`, `writer_gid`), what is stored elsewhere (`other_bytes`), and each new copy in `copies` with `bytes`, `inodes` and `count`. Count copies that exist at the same time. |
| `quota` | `observed_at`, and for `user`, `group` and `project` the used amount and both limits of `bytes` and `inodes`. Write null for a limit only if you know that there is none. |

It refuses if somebody uses one of the cards or folders, if a list is not complete or too old, if
the models would take more than 95 % of 64 GiB, or if less than 1 GiB would stay free. Above 80 % it
warns.

## Hand out the graphics cards

A plug-in hands our four cards to the Pods of the models, so that Kubernetes counts them. A site
with the setting `device` for each model [doesn't need it](../guide/operations/models.md). Our
models have had [named cards](#let-models-share-a-card) since January 2, 2027. They still need the
rule and the RuntimeClass below.

Install the NVIDIA driver and the NVIDIA container runtime. Then prepare what the plug-in needs:

- the namespace `depositarai-gpu-plugin`
- in it, the ConfigMap `depositarai-gpu-handoff`. Its key `uuid` has the UUIDs of the cards,
  separated by commas. Their numbers can change after a restart.
- the node label `depositarai-gpu-handoff=approved`: the plug-in may hand out the cards of this node
- the node label `depositarai-gpu-product=approved`: the models of a site may take them
- the image of the plug-in on the machine, because it never downloads it

If others use the machine too, check that no program holds the cards. `nvidia-smi` shows only
programs that compute, so also look for open files with `lsof` or `fuser` on the `/dev/nvidia*`
devices, as root. **Stop if** one card is in use, or if you can't see the programs of all users.

Then apply the four files in [`deploy/k3s/gpu/`](../../deploy/k3s/gpu): the rule about which Pods
may use a GPU, the RuntimeClass, the network rule, and the plug-in. The rule lets only the Pods of
our models and the plug-in ask for a GPU. Access to the machine, such as its folders or its network,
is only for the plug-in. The cluster refuses all other Pods that ask for one of these.

The rule knows the site only in the namespaces `depositarai` and `depositarai-shadow`. If yours has
another name, write it into the list in `admission.yaml` before you apply the file. Otherwise the
cluster refuses the model Pods. A rule from before `models.question` refuses the Pod of the question
model, so apply the file again before you use that setting.

### Let models share a card

Kubernetes gives a counted card to one model only. On our site, one card has the reranker and the
[question model](../guide/operations/models.md#let-a-small-model-read-the-questions), and another
one has the subject check and the [second copy of the
reranker](../guide/operations/models.md#use-a-second-copy-of-the-reranker). So all models need named
cards. Without a question model, leave out its name and its line below.

1. Ask which cards each model has now, and keep them:

    ```sh
    for name in answer-model scope-model question-model reranker; do
      echo "$name $(kubectl -n "$SITE_NAMESPACE" exec "deployment/$name" -- printenv NVIDIA_VISIBLE_DEVICES)"
    done
    ```

2. Write a file with these names, because the numbers of the cards can change after a restart. The
   reranker keeps its card and also gets the one of the subject check. The question model gets the
   first card of the reranker:

    ```yaml
    placement:
      gpuRuntimeClass: depositarai-nvidia
    models:
      answer: {device: "GPU-…,GPU-…"}
      scope: {device: "GPU-…"}
      reranker: {device: "GPU-…,GPU-…"}
      question: {api: ollama, device: "GPU-…"}
    ```

3. [Release it](../guide/operations/release.md#change-a-setting) with the maintenance page. If the
   models had no named cards before, all of them start again. The rule about the GPUs stays as it
   is: with this RuntimeClass, the chart sets the labels that the rule asks for.
4. [Check the models](#check-the-models-on-the-gpus). Then look at the memory of the cards while a
   few people search. The fullest one of ours needed 8.3 of its 11 GiB:

    ```sh
    nvidia-smi --query-gpu=uuid,memory.used,memory.total --format=csv
    ```

**If a Pod doesn't start or the memory is short,** [go back](../guide/operations/release.md#go-back).
Then Kubernetes counts the cards again.

### Check the models on the GPUs

This check needs our models for the subject check and the answers, and the reranker, in this
cluster. If one of them runs elsewhere, [test the models](../guide/operations/models.md#test-the-models) instead.

Do this after the first release, and after work on the GPUs or on k3s. First compare the cards. The
model for the subject check has one, the answer model two and each copy of the reranker one. No other
program may use them. Then run this. It makes both language models answer, asks the search API for
its version and state, and lets each copy of the reranker sort one text:

```bash
timeout -k 2s "$((GPU_GATE_SECONDS + 2))s" \
  kubectl -n "$SITE_NAMESPACE" exec -i service/conversation-api -- \
  timeout -k 2s "${GPU_GATE_SECONDS}s" python -B - "$GPU_WARMUP_SECONDS" \
  "$EXPECTED_API_SHA" "$EXPECTED_MANIFEST" "$EXPECTED_DOCUMENTS" <<'PY'
import json
from pathlib import Path
import sys
import time
from urllib.request import build_opener, ProxyHandler, Request

from depositarai.api.shared.config import Settings
from depositarai.api.shared.service_address import RERANKERS, service_address
from depositarai.model_policy import OLLAMA_BASE_URL
from depositarai.operations.shared.runtime_probe import ProbeTransport, probe_models
from depositarai.reranker.contract import validate_order
from depositarai.secrets import read_secret
from depositarai.transport.http import HTTPRequest

budget, revision, manifest, documents = sys.argv[1:]
roles = {"scope", "planner"}
deadline = time.monotonic() + 45
pending = set(roles)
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

warm = probe_models(roles=roles, budget_seconds=int(budget), parallel=True)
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
body = json.dumps({"query": "Taipei", "passages": ["Taipei is in Taiwan."]}).encode()
for copy in RERANKERS[:Settings.from_environment().reranker_copies]:
    validate_order(request(service_address(copy, 8001) + "/rerank", 10, body=body,
                           headers={"Content-Type": "application/json"}), 1)
print("private API and reranker ready")
PY
```

| Name | What it is |
| --- | --- |
| `GPU_GATE_SECONDS` | The time for everything together |
| `GPU_WARMUP_SECONDS` | The time in which the language models must load, at most 300 |
| `EXPECTED_API_SHA` | The commit of the running release |
| `EXPECTED_MANIFEST`, `EXPECTED_DOCUMENTS` | The catalog and its number of datasets |

If the site has a [question model](../guide/operations/models.md#let-a-small-model-read-the-questions),
as ours does, add `"question"` to `roles`.

**Go on only if** the last line is `private API and reranker ready`. If not, look at the Pods of the
models, or [go back](../guide/operations/release.md#go-back).

## Compare a new model image

Compare the same invented cases on both images. Keep the weights, requests, order and settings
fixed. Start the model anew for each recording. Use a separate private file for each start.

- **A language model:** start it three times per image. Before the cases, send a different prompt
  on each start. Use the same three prompts on both images.
- **The reranker:** start it twice per image.

Set `pod` to the name of the running Pod. Read the image digest from its `imageID`:

```sh
kubectl --namespace "$SITE_NAMESPACE" get pod "$pod" \
  -o jsonpath='{.status.containerStatuses[0].imageID}{"\n"}'
```

If the model is in another container, use its index in place of `0`. Use the 64 hexadecimal
digits after `sha256:` as `image_digest`. For `model_digest`, use the SHA-256 of the weights file.
Ignore the reranker header for this field. Its digest can depend on the precision. `planner_trials`
fills in this field by itself, with the digest of the model's manifest.

The two programs below need Python 3.13 and the packages of the search API. Install the packages
once, into a new folder:

```sh
tools=/absolute/private/comparison
bash scripts/ci/install/packages.sh "$tools" release
```

For the pinned answer model, forward the port to the model and set `SEARCH_API_ANSWER_ADDRESS`
to it. Run this once per start, with the full image digest (64 hex digits), a unique start ID
and a new file for each start:

```sh
PYTHONPATH=src "$tools/release/bin/python" -m depositarai.operations.evaluation.planner_trials \
  --image-digest "$digest" --start-id "$start" "$file"
```

For other trials, write the file yourself, with one JSON object per line. The [record
format](../../src/depositarai/operations/evaluation/model_swap.py) has all keys:

- The first line has `image_digest`, `model_digest`, `start_id` and `request_count`, the number of
  all requests in the file.
- Each case has `case_id`, `case_digest` (SHA-256 of its input) and `requests` (the exact bodies as
  strings). The requests must be the same in every start. For a language model this holds only for the
  first one, because the next one depends on its reply. `unreadable` is `true` if nobody could read
  that first reply.
- **The answer model:** each reply is an object with its `text` in `replies`. All choices and
  citations go into `decision`.
- **The subject check:** the same, without `decision`. The full JSON is in `text`.
- **For both, if you know it:** `refused` and `correct`, each `true` or `false`. The result doesn't
  depend on them.
- **The reranker:** `ranking` has the score of each dataset ID in `scores`, all IDs from the highest
  score to the lowest in `order`, and in `shown` the IDs in the order of the page. Each request has
  its list of `passages`, and `decision` says what the search did with the scores.

```sh
PYTHONPATH=src "$tools/release/bin/python" -m depositarai.operations.evaluation.model_swap \
  old1.jsonl old2.jsonl old3.jsonl new1.jsonl new2.jsonl new3.jsonl
```

For the reranker, leave out `old3.jsonl` and `new3.jsonl`.

| Result | What it means |
| --- | --- |
| **0** | Each new start gave each question one of its earlier answers: the same choices and citations, or the same text if there is no `decision`. Not more first replies of the planner were unreadable. The reranker kept the order, the shown datasets and their relevance, and no score moved by more than 0.001. Now check the citations and the refusals as the release rules say. |
| **1** | Something changed. See the rule below. |
| **2** | The recordings can't be compared. Correct the inputs, and record again. |

The first line gives both image digests. For each language case, `matching_starts` counts the
new starts that match an old one. All of them must. The line before the last one counts over all
cases. For a language model:

- `wording_changed`: replies in other words with the same choices, and a second try more or less
- `unreadable_before`, `unreadable_after`: first replies of the planner that nobody could read. It
  then asks once more, so the choice can still be right, but the visitor waits longer.
- `refused_before`, `refused_after`, `correct_before`, `correct_after`: starts that refused the
  question, or answered it right. **Read each question where they get worse.** If one of three old
  starts refused it and all three new ones do, the command still returns 0. If a start failed or
  has no label, the counts say `unknown`, and `refused_labels_before` says how many old starts have
  one.

For the reranker:

- `first_result_changed`: rankings with another first dataset
- `first_ten_replaced`: rankings with other datasets among the first ten
- `shown_order_changed`: rankings with another order on the page, where close scores count as equal
- `shown_first_changed`, `shown_ten_replaced`: pages with another first dataset, or with other
  datasets among the first ten. Read these pages.
- `relevance_crossed`: scores that moved across the limit for relevance in any start, out of all
  `scores`
- `max_score_delta`: the largest change of a score

**If the command returns 1, [go back](../guide/operations/release.md#go-back) unless the release
notes name the change.** Then continue only if every case is `same` or `new_differs`, and if the
counts of the reranker stay within the limits in the notes. Go back for `failed` or `old_differs`.
The [release checks](../guide/operations/release.md#when-the-image-of-a-model-changes) still apply.

### From 32 to 16 bits

In the first release with 16 bits, scores change by more than 0.001, and datasets with close scores
change places. We measured it once on a card outside the site:

| Out of 100 searches with 40 datasets each | Limit | Measured |
| --- | ---: | ---: |
| Another first dataset | 2 | 0 |
| Other datasets among the first ten | 5 | 5 |
| Scores that move across the limit for relevance, out of 4,000 | 20 | 1 |
| Largest change of a score | 0.15 | 0.06 |

The first three limits are older than the measurement. We set the last one after it, to half of the
0.30 within which the search treats two scores as equal. The measurement didn't look at the order on
the page, so the counts that begin with `shown` have no limit.

## Compare two embedding models

A language model can answer the same request in another way each time. So the second run gets the
replies that the first one got, and only the embedding differs. Keep the commit, the catalog, the
settings and the order of the questions the same. Use invented questions, because the files hold
them.

1. Make a folder that only you can open (mode 0700). For the answer model, the model of the subject
   check and the reranker, start one recorder each, with a port and a new file of its own. It needs
   Python 3.13, but no packages:

   ```sh
   PYTHONPATH=src python3 -m depositarai.operations.evaluation.model_replay \
     record "$file" "$model" --port "$port"
   ```

2. Run the search API on the same machine with the first embedding model and its vectors. Give it
   the recorders as the addresses of the other models, for example
   `SEARCH_API_ANSWER_ADDRESS=http://127.0.0.1:$port`. Ask the questions. If one ran out of time,
   ask it again, because by then the reply is there.
3. Press Ctrl+C in each recorder. It writes its file and prints its counts.
4. Start the programs again with `replay` instead of `record`, and the API with the second
   embedding model and its vectors. Ask the same questions.

In the counts of the second run, `replayed` requests got a recorded reply. `new` ones went to the
model, because the first run didn't make them, and `new_by_kind` names them by the beginning of
their instructions. That is right for the reranker, the summary and a follow-up question, which
read the datasets that were found. If the subject check has a new request, something else differs
too, so look for that first. To prove that nothing is new, leave `"$model"` out. Then a new request
gets the status 409. The program ends with 1 if a request failed.

## Keep a copy of the subject check

[Our model for the subject check](../../deploy/models/README.md#subject-check-and-answer-model)
is public in one place. If it disappears there, **we can't build our site again as it was without a
copy.** So keep one on another machine.
[What can't come back](../guide/operations/recovery.md#what-cant-come-back) has the rest of the
list.

## The machine in front

<a id="how-a-request-reaches-the-site"></a>
<a id="prepare-the-network"></a>
<a id="certificates-of-the-office-vm"></a>
<a id="go-back-to-the-old-folder"></a>
<a id="set-up-the-listener-on-the-host"></a>
<a id="check-the-listener-without-visitors"></a>
<a id="set-up-the-vm"></a>
<a id="check-a-new-office-vm"></a>
<a id="change-the-settings-of-the-vm"></a>
<a id="search-like-a-visitor"></a>
<a id="use-a-tunnel"></a>

We tried this setup on the institute's network, with certificates made separately.

See [the machine in front of the site](../guide/operations/machine-in-front.md).
That page has all steps for it, and [another one](../guide/operations/tunnel.md) those for the
tunnel.

`office_retention_steps` is a Bash script in our private notes. It makes the checks under
[Take the maintenance page off](../guide/operations/machine-in-front.md#take-the-maintenance-page-off),
and ends with an error if one fails. So on the machine in front, take the page off with this:

```bash
bash -se < "$office_retention_steps" && rm -- "$EDGE_TLS_VM_DIR/maintenance"
```

To [search like a visitor](../guide/operations/machine-in-front.md#search-like-a-visitor) on our
site, ask 「找臺灣河川水質監測資料」 and 「找花蓮縣河川水質監測資料」.

## Write down each release

The record of a release on GitHub is public. The weekly cleanup of the images reads it to see which
ones the site may still need. So write it down after each release and each way back. `COMMIT` is one
of the [names in the commands](../guide/operations.md#names-in-the-commands):

```sh
gh api 'repos/{owner}/{repo}/deployments' -f "ref=$COMMIT" -f environment=live \
  -F auto_merge=false -F 'required_contexts[]' --jq .id
```

### Old images in the registry

Every Monday at 6:17 UTC, the workflow `Old images` lists which images nobody needs any more. It
deletes them only if the repository variable `DELETE_OLD_IMAGES` is `true`. Before you set it, run
the workflow by hand and read the list. No running Pod may use one of these digests:

```sh
gh workflow run old-images.yml
gh run watch    # choose the run
gh run view --log    # choose it again
gh variable set DELETE_OLD_IMAGES --body true
```

The workflow keeps:

- what is younger than 14 days or has no tag
- the newest five versions of each package
- the images and CI image of every Git tag that starts with `v`, however old
- the images of all commits on `main` since the oldest release that the site may still need: those
  of the last 30 days, and always the running one and the one before
- all versions of `public-edge`, because `images.frontMachineListener` can stay on an old one for months
- the CI image of `main`, and the signature of every image that stays

## Leftovers

| What | When it goes away |
| --- | --- |
| `~/releases` and `~/release-tools` in the home of the refresh account. Releases ran from there until December 2026. | When no unit uses them any more. The command below shows it. |
| `imageFilesystem` in the settings of our monitoring, its claim, volume and folder, and the two checks `depositar-image-filesystem-…` in Healthchecks. | At the next update of the monitoring, with `imageFilesystem: null` and the name of our Secret as `grafana.credentialsSecret` in its settings. |

This prints the units, and then the real path of the Python that each one starts. `as_refresh` is
one of the [names in the commands](../guide/operations.md#names-in-the-commands). If the unit for
the shared searches is a user unit, read it with `systemctl --user cat` as its account:

```sh
{
  as_refresh systemctl --user cat depositarai-k3s-{refresh,visibility,find-facts}.service
  systemctl cat depositarai-trace-expiry.service
} | tee /dev/stderr | sed -En 's/^ExecStart="?([^" ]+).*/\1/p' | xargs sudo readlink -f
```

It prints four units and the path of each Python. Read all lines of the units too, because a unit
can name a folder in its arguments or in `ExecStopPost`. If `/releases/` and `/release-tools/` stand
nowhere, delete both folders and what this section says about them.

### The search user of the first installation

Do this once, after the first release of a commit from December 25, 2026 or later. The installation
used to make a search user with a fixed name. Today every index has one of its own, and nothing else
deletes the old one.

Set the [names in the commands](../guide/operations.md#names-in-the-commands), take the site lease,
and set `REFRESH_CONFIG` to the [settings file of the
refresh](../guide/operations/nightly-refresh.md#check-it-without-running-it). This deletes the user
and its role:

```bash
peer=$(kubectl --namespace "$SITE_NAMESPACE" get pod opensearch-search-0 \
  --output 'jsonpath={.status.podIP}')
as_refresh python3 -B - "$REFRESH_CONFIG" "$peer" <<'PY'
import json
import sys
from pathlib import Path

from depositarai.operations.catalog.transport import OLD_USER_PATHS, OpenSearchClient
from depositarai.secrets import read_secret

settings = json.loads(Path(sys.argv[1]).read_text())
client = OpenSearchClient(
    sys.argv[2],
    Path(settings["ca"]).read_bytes(),
    read_secret(Path(settings["admin_password"])),
)
for path in OLD_USER_PATHS:
    print(client.request("DELETE", path)[0])
PY
```

It prints three numbers. 200 means deleted, and 404 means that there was nothing to delete. Then
search on the site, and give back the lease.

### Going back to a commit from before the end of 2026

If the old chart has no `nameOverride`, go back by hand as below. A release
keeps the Pod label `depositarai-shadow` on our site. Monitoring selects both
that name and `depositarai` in the product namespace.

<!-- Remove after 2027-03-31: nobody goes back that far any more. -->

- [Take out by hand](../guide/operations/withdraw-a-dataset.md) each dataset that must stay hidden.
  The earlier version shows it again as soon as the source says that it is public, even with the old
  text.
- Keep a copy of `files.json` from the refresh root. The earlier version forgets which files it has
  tried. It also refuses `reread_per_night`, so use the settings of that time.
- [Look at the date of the refresh
  certificate](../guide/operations/k3s-update.md#4-see-that-it-worked) yourself. The earlier version
  doesn't warn you.
- The earlier version may print no `Result:`. `release_receipt` at the end then means that it runs.
- If the commit has no `scripts/operations/k3s-release-tools.sh`, this host can't release it any
  more. Undo the change on `main` and release that. Until then, you can [go back by
  hand](../guide/operations/release-by-hand.md#go-back-by-hand).
- If its `deploy/k3s/chart/values.yaml` has no `operator`, but `helm get values` shows one for the
  site, its chart refuses this setting. So go back by hand too.
- If that file has a `cutover`, its chart refuses the names that the site stores now. Go back by hand
  here too. `helm rollback` brings back the old names together with the old version. The old
  version can't list the shared records if one of them is from the newer one, so read them with the
  newer checkout until they expire. A page that is still open has to be loaded again.
- If that file has an `antibotStore`, it needs a Secret whose name newer releases don't keep. Take
  the newest one, and add it to `ARGS` in both commands with `make release` as
  `--set inputs.antibotStore=` and the name without `secret/`:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" get secrets --sort-by .metadata.creationTimestamp \
      --output name | grep antibot-store
    ```

  Older releases made these Secrets. You can delete one when no revision in `helm history` needs it.
- Names and folders were different then. Before you run any other command of that version, read its
  own guide: `git show "$COMMIT:docs/guide/operations.md"`.
