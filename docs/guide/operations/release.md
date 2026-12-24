# Release the site

A release puts a commit of `main` on the site: its images, its settings and its programs.
It takes about ten minutes, and visitors see the maintenance page while it runs.

| What you want to do | Go to |
| --- | --- |
| Release a new version | [The steps](#the-steps) |
| Go back to an older version | [Go back](#go-back) |
| Understand how a release ended | [How it ended](#how-it-ended) |
| Find out why it doesn't start | [Why a release refuses to start](#why-a-release-refuses-to-start) |
| Go on after your connection broke | [If your shell was closed](#if-your-shell-was-closed) |
| Announce the work to visitors | [Tell visitors about the work](#tell-visitors-about-the-work) |
| Change a setting | [Change a setting](#change-a-setting) |
| Remove an old setting | [Remove a value that the chart no longer has](#remove-a-value-that-the-chart-no-longer-has) |
| Restart one part | [Restart one part](#restart-one-part) |
| Release for the first time on a host | [What the host needs](#what-the-host-needs) |

## The steps

Don't start between 17:45 and 20:48 UTC. The nightly refresh works from 19:25, and before
it you may still have to go back. Don't start in the first ten minutes of an hour either. At
five past, the hourly check for withdrawn datasets takes the lock. The release then refuses
to start, and visitors see the maintenance page for nothing.

The command checks what a program can check: that `main` contains the commit and signed
the images, that there is room, that the certificates are good, and at the end that the
new version answers with the right catalog. If not, it goes back by itself. **Three things
only you can see**, and they are marked with **Look**.

### Prepare

Log in to the host with your own account, and work in your own checkout. Use `tmux`,
because the site lease belongs to the shell that takes it. The commands ask `sudo` for
what they need. Take the newest commit of `main` whose run of `Container image security`
is green:

```sh
git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
git switch --detach refs/remotes/origin/main
```

For an older commit, give the second command its full ID from
`git log refs/remotes/origin/main`. Then set these names. Type the refresh root from your
own notes. Don't copy it from the settings of the refresh, because the refresh account can
change that file, and your shell would run what is in it:

```sh
REFRESH_ROOT=    # the directory of the refresh record
SITE="$HELM_RELEASE $SITE_NAMESPACE $REFRESH_ROOT"
COMMIT=$(git rev-parse HEAD)
as_refresh() { # works only after step 1, which makes the checkout
  sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
    cd /var/lib/depositarai-release/"$0" &&
    export PATH=/var/lib/depositarai-release/tools/bin:/usr/local/bin:/usr/bin &&
    PYTHONPATH=src XDG_RUNTIME_DIR=/run/user/$UID exec "$@"' "$COMMIT" "$@"
}
```

### 1. See what would change

This changes nothing on the site. It gets the images and lists what is different: the
images, and the settings of the entry. It stops if the chart refuses
[a value of the site](#why-a-release-refuses-to-start).

```sh
make release ARGS="--pull-only $SITE"
```

**Look:** are these the images and settings that you expect to change?

If the image of a model changes, release it without other changes, and keep some of its
answers for step 4. Ask the model itself through `kubectl port-forward`, because the site
doesn't show its answers. For a language model, use temperature 0 and a fixed seed. For `filtered-embedding`, see
[After a change of the embedding image](#after-a-change-of-the-embedding-image).

### 2. Show the maintenance page

Take the site lease in this shell. Then, on the office VM, set `EDGE_TLS_VM_DIR` to the
folder of the running proxy:

```sh
echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
```

Open the public address. You must see the page now. If you can't reach the VM,
[close the entry](alarms.md#close-or-limit-the-entry) instead, and open it again in step 5.

### 3. Release

```sh
as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
make release ARGS="$SITE"
```

If the last result is `release_receipt`, go on with step 4. If not, look it up under
[How it ended](#how-it-ended).

### 4. Compare the models

Only if the image of a model changed: ask the model the same again.
**Look:** are the texts identical, and does the reranker give the same order? Its scores may
differ by 0.001, and the numbers of a vector by 0.00001. If not, [go back](#go-back).

### 5. Take the page off

On the office VM:

```sh
rm -- "$EDGE_TLS_VM_DIR/maintenance"
```

**Look:** search for something through the public address. If no results appear, show the
page again and [go back](#go-back).

### 6. Finish

This gives the timers of the refresh and of the hourly check the new version, turns them
on, and prints when the refresh runs next:

```sh
as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units
```

If something doesn't fit, it stops and leaves the timer of the refresh off, and sometimes
the hourly one too. Fix the cause and run it again. Then both start. For the first time on
a host, see [Turn it on for the first time](nightly-refresh.md#turn-it-on-for-the-first-time).

If visitors can [share searches](visitor-data.md#let-visitors-share-a-search), the timer
that deletes these belongs to another account. Give it the new version yourself. If its
service has another name on your host, `systemctl list-timers 'depositarai*'` shows it:

```sh
TRACE_UNIT=depositarai-trace-expiry.service
TRACE_SOURCE=/var/lib/depositarai-release/$COMMIT
sudo sed -Ei "s#[^ ]+/scripts/.* prune #$TRACE_SOURCE/scripts/depositarai.py search-traces prune #" \
  "/etc/systemd/system/$TRACE_UNIT"
sudo systemctl daemon-reload && sudo systemctl start "$TRACE_UNIT"
```

If it is a user unit in `~/.config/systemd/user`, run the same `sed` on that file and use
`systemctl --user`, as its account and without `sudo`.

At last, give back the lease and write down the release. The record is public. The
[weekly cleanup](#old-images-in-the-registry) reads it to see which images the site may
still need:

```sh
gh api 'repos/{owner}/{repo}/deployments' -f "ref=$COMMIT" -f environment=live \
  -F auto_merge=false -F 'required_contexts[]' --jq .id
```

You can delete an old checkout in `/var/lib/depositarai-release` when no unit names it.

## Tell visitors about the work

A notice at the top of the website can announce the work. It appears within about a minute, and goes
away by itself at the end. `kubeconfig` is the file of the
[user of the nightly refresh](nightly-refresh.md#rights-in-the-cluster), who may change the notice:

```sh
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" --namespace "$SITE_NAMESPACE" \
  set --start 2030-01-15T21:30:00+08:00 --end 2030-01-15T22:00:00+08:00 \
  --kind scheduled --text "系統更新期間將暫停搜尋。"
```

`--kind degraded` says that the service is reduced. The end may be 30 days away, and the text may have
120 characters. To see or remove the notice, write `show` or `clear` in place of `set` and its options.
A notice doesn't stop any search. Only the [maintenance page](#2-show-the-maintenance-page) does.

A visitor whose page is open can go on after the release. A conversation lasts 30 minutes from its
start, and the restart doesn't change that. If a release changes what is saved of a conversation, all
of them end, and the page offers a new search.

## How it ended

| Last result in the output | The site runs | What to do |
| --- | --- | --- |
| `release_receipt` | the new version | Go on with step 4. |
| An error, and none of the lines below | the old version | Take the page off, turn the timer on, give back the lease. |
| `release_rollback=ok` | the old version | Take the page off and search. With results: turn the timer on and give back the lease. Without: show the page again and [go back by hand](#go-back-by-hand). |
| `release_slot_sync=failed` | the old version, but Helm is in the middle of a release | Leave the page, the timer and the lease as they are, and don't run `helm rollback`. Do step 3 again. It goes on where it stopped. |
| `refresh binding update failed` | the new version | Leave page, timer and lease. Do step 3 again until it prints `release_receipt`. The new version stays, even if this stops with another error. |
| Any other `release_rollback`, or `timeout` after 80 minutes | unknown | Leave page, timer and lease, and [go back by hand](#go-back-by-hand). |

This turns the timer on without a new release:

```sh
as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
```

### If your shell was closed

The release goes on without your shell, but the lease is gone. Wait until the first
command prints `inactive`. The second one shows how it ended:

```sh
systemctl is-active depositarai-k3s-release
sudo journalctl -eu depositarai-k3s-release
```

Then take the lease again, do [Prepare](#prepare) again, and go on with the table above.

## Go back

Do [the steps](#the-steps) with the older commit, and write down that release too. The
catalog stays the same. To leave a wrong catalog, see
[Recovery](recovery.md#leave-a-wrong-catalog).

If that commit has no `scripts/operations/k3s-release-tools.sh`, this host can't release
it any more. Then undo the change on `main` and release that. Until then, you can
[go back by hand](#go-back-by-hand).

<!-- Remove after 2027-03-31: nobody goes back that far any more. -->

If `deploy/k3s/chart/values.yaml` of that commit has an `antibotStore`, the commit needs a
Secret whose name newer releases don't keep. Look it up, and use the newest one:

```sh
kubectl --namespace "$SITE_NAMESPACE" get secrets --sort-by .metadata.creationTimestamp \
  --output name | grep antibot-store
```

Add it to `ARGS` in steps 1 and 3, as `--set inputs.antibotStore=` and the name without
`secret/`.

To run any other command in an older checkout, read the guide of that commit first,
because names and folders were different. It is the page `docs/guide/operations.md`, and in
newer commits also the folder `docs/guide/operations/`:

```sh
git show "$COMMIT:docs/guide/operations.md"
```

### Go back by hand

This is only for when the release command itself doesn't work. Helm keeps the last ten
revisions, and each release and each way back counts as one.

1. **Prepare.** Do [all steps before a repair](recovery.md#before-you-repair-something):
   the page is on, no search runs any more, the timer is off, and you have the lease and
   the lock on the refresh root. Keep the lock until step 6.
2. **Choose the revision.** `helm history` lists them. Set `GOOD_REVISION` to its number,
    and look at what is in it and at what runs now:

    ```sh
    helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision "$GOOD_REVISION"
    helm get manifest "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision "$GOOD_REVISION"
    kubectl --namespace "$SITE_NAMESPACE" get service conversation-api -o yaml
    as_refresh python3 -B -m depositarai.operations.deployment.release.preflight --active-refresh-slot "$REFRESH_ROOT"
    ```

    Set `GOOD_API_IMAGE` to `images.conversation-api` in the values, `GOOD_COMMIT` to
    `sourceRevision`, and `ACTIVE_SLOT` to the slot that the last command prints.

    **Stop if** one of these is true:

    - The Service `conversation-api` has another selector in that revision than now.
      Compare all its lines, not only the slot.
    - Its `depositarai-catalog-slot` isn't `ACTIVE_SLOT`, or the last command prints no
      slot.
    - The API container in that revision has another image than `GOOD_API_IMAGE`.
    - The models, the index or the volumes of Redis don't fit that revision any more.

    Then release the older commit, or
    [repair the refresh](recovery.md#finish-an-interrupted-refresh) first.

3. **Put the search API back,** if the slot isn't `seed`. Helm doesn't know this
    Deployment, because the refresh made it. Write down the two UIDs, and look for the
    revision with `GOOD_API_IMAGE`. If there is more than one, take the one whose commit is
    `GOOD_COMMIT`:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" get service/conversation-api \
      "deployment/conversation-api-${ACTIVE_SLOT:?}" \
      -o custom-columns=NAME:.metadata.name,UID:.metadata.uid
    ```

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" get replicasets \
      --selector "depositarai-catalog-slot=${ACTIVE_SLOT:?}" --output json |
      jq '.items[] | .metadata.annotations["deployment.kubernetes.io/revision"] as $revision
        | .spec.template.spec.containers[0]
        | {$revision, image, commit: ((.env[] | select(.name == "SOURCE_REVISION").value) // null)}'
    ```

    **Stop if** none fits, for example because the refresh made a new slot since then, or
    if the Pods of this Deployment don't have all labels of the selector. Otherwise:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" rollout undo \
      "deployment/conversation-api-$ACTIVE_SLOT" --to-revision="${GOOD_SLOT_REVISION:?}"
    ```

4. **Put back everything else:**

    ```sh
    helm rollback "$HELM_RELEASE" "$GOOD_REVISION" --namespace "$SITE_NAMESPACE" --wait --timeout 10m
    ```

    The newest line of `helm history` must say `deployed`, and `helm get values` must show
    `GOOD_COMMIT` as `sourceRevision`. If you had restarted a part with
    `kubectl rollout restart`, check that its Pods still have the note `restartedAt`.

5. **Check the search API.** Wait with `kubectl rollout status` for
   `conversation-api-$ACTIVE_SLOT`, or for `conversation-api` if the slot is `seed`. It
   must run `GOOD_API_IMAGE`, and `readyReplicas` must be as large as `spec.replicas`. The
   two UIDs must be the same as before. Then
   [compare the whole selector and the labels of the Pods](recovery.md#see-what-is-running)
   with what you saved in step 1.
6. **Correct the record of the refresh.** It still names the newer commit. This keeps a
    copy and writes the older one:

    ```sh
    as_refresh bash -euc '
      umask 077
      cp -p -- "$1/refresh.json" "$1/refresh.before"
      jq --arg commit "$2" ".active.revision = \$commit" "$1/refresh.before" >"$1/refresh.new"
      mv -- "$1/refresh.new" "$1/refresh.json"' _ "$REFRESH_ROOT" "$GOOD_COMMIT"
    ```

    Then let go of the lock.

7. **Check the route** with
   [the check of the refresh](nightly-refresh.md#check-it-without-running-it). It passes
   only if the Service leads to exactly one ready API, with this commit and the right
   catalog.
8. Take the page off, search, and
   [read the check](alarms.md#read-both-checks) of the office VM. It must say `ok`.
9. Do [step 6 of the release](#6-finish) with `COMMIT` set to that commit. If its checkout
   is gone, [step 1](#1-see-what-would-change) makes it again. This turns the timer on. Give
   back the lease.

**If one of these steps fails, show the page again, and leave the timer off.** The check of
the nightly refresh can still fail now. Look at it after the next refresh.

Don't delete the volumes of Redis on the way back. Redis 8.2 and 8.4 read the same files.
Redis 8.6 writes a new format. If an older one then stops with
`Can't handle RDB format version`, go back to the newer image of Redis.

## Why a release refuses to start

If one of these checks fails, the site stays as it is:

| The output names | What it means | What to do |
| --- | --- | --- |
| the timer, the service or the lock of the refresh | The refresh is on or still runs. Or the hourly check for withdrawn datasets has the lock. It starts at five past and can take 21 minutes. | Turn the timer off, wait until the services have ended, and start again. |
| `k3s_release_refresh_slot_mismatch` | The record of the refresh, the chart and the Service `conversation-api` name different slots, or a refresh was cut off. | If the record has a `pending` slot, [finish the refresh](recovery.md#finish-an-interrupted-refresh). Otherwise find out which of them is wrong. |
| `"capacity_preflight": "refused"` | There is no room on the node. For a short time, an old and a new Pod run side by side. | Read `reasons`. For `cpu` and `memory`, compare `required_cpu_m` and `required_memory_mi` with what is free. For `pending_pods`, find out why a Pod of the site doesn't start. With `gpu_surge` or `gpu_capacity`, the release needs a GPU that another Pod uses. |
| `k3s_certificate_preflight_blocked` | A certificate ends within 14 days, or can't be read. Within 30 days, there is only a warning. | [Renew it](certificates.md). The output names the Secret, the key and the date. |
| an image without a signature | `main` didn't build this image. | Run `Container image security` again for that push to `main`. It builds and signs what is missing. |
| `additional properties '…' not allowed` | The stored values of the site have a name that the new chart doesn't know. | [Remove it](#remove-a-value-that-the-chart-no-longer-has). |
| a setting whose path isn't absolute | The units start in another folder after each release. | Write the full path into the settings of the refresh. |

`refresh_unit_drift` is only a message: step 6 will replace these units.

The images come first and may take as long as they need. After that, the release has
35 minutes. Before each change, it checks that there is enough time left for this change
and for the way back.

## Change a setting

The site keeps its values. To change one, add a Helm option to `ARGS` in step 1 and in
step 3: `--set` for one value, or a file:

```sh
make release ARGS="$SITE -f $NEW_VALUES"
```

A list replaces the whole list from before. In `entryPolicy`, the fields that you leave
out stay as they are.

The settings of the entry come from the commit, not from your values. The release writes
them into ConfigMaps. Each has a hash of its content in its name, so a part restarts only
after a real change:

| Settings | What restarts | What visitors notice |
| --- | --- | --- |
| `entry-settings`: quotas, limits, the browser check, the public entry | `public-edge`, `quota-redis` | New searches are refused for a moment. |
| `gateway-settings`: the gateway of the website | `web-nginx` | |
| `sessions-settings`: the Redis of the running searches | `session-redis` | |
| `office-origin-settings`: the listener for the VM | `office-origin` | The site doesn't answer for a moment. |

The ConfigMaps and Secrets that you made yourself keep their names. A release restarts
`public-edge` and `office-origin` if one that they read was changed since the last release,
even if only a label changed. The maintenance switch (`inputs.entryMode`) doesn't count,
because the entry reads it while it runs. If its ConfigMap is missing, the release still
stops.

Two values that differ between sites must be there, or the release stops:

- `entryPolicy`: the quotas, and `abuse_allowlist` and `observability_access` if you need
  them.
  [`profile.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/public_entry/profile.py)
  has all names and limits.
- `cutover.office.clientFingerprints`: the SHA-256 of the VM's client certificate, in
  small letters and without colons. While you replace that certificate, write the old one
  and the new one.

You can delete old ConfigMaps of this kind when no revision in `helm history` needs them.
The same is true for Secrets whose name starts with `antibot-store`, which older releases
made.

## Remove a value that the chart no longer has

A release passes the values that Helm stored for the site to the new chart. So it isn't
enough to delete an old name from your own file or to set it to `null`. `helm upgrade`
keeps the stored values too, with `--reuse-values` or if you give it no new ones.

Prepare as in [Restart one part](#restart-one-part), with the same variables. Leave out the
maintenance page and the wait, because nothing restarts after these two comparisons.

**Stop if** the newest line of `helm history` doesn't say `deployed`, or if the record of the
refresh and the Service `conversation-api` name different slots. The stored values may name an
older slot, because each new catalog gets a new one. So these commands also store the slot
that the Service names now. Put the old names into `del`. This changes nothing yet:

```bash
values=$(mktemp) manifest=$(mktemp)
slot=$(kubectl --namespace "$NAMESPACE" get service conversation-api --output json |
  jq -r '.spec.selector["depositarai-catalog-slot"] // ""')
helm get values "$RELEASE" --namespace "$NAMESPACE" --output json |
  jq --arg slot "$slot" 'del(.cpuOnly, .inputs.fixtureCatalog)
    | .cutover.refreshSlot = $slot' >"$values"
helm template "$RELEASE" "$INCUMBENT_CHART" --namespace "$NAMESPACE" \
  --values "$values" >"$manifest"
helm get manifest "$RELEASE" --namespace "$NAMESPACE" |
  diff --ignore-blank-lines - "$manifest"
kubectl diff --namespace "$NAMESPACE" -f "$manifest"
echo "kubectl diff: $?"
```

| What you see | What it means | What to do |
| --- | --- | --- |
| Only `kubectl diff: 0` | Helm and the cluster already have what the remaining values make. No Pod will restart. | Go on. |
| Only `depositarai-catalog-slot` above, and `kubectl diff: 0` | The refresh has made a new catalog since the last release. | Go on. |
| Other lines above, and `kubectl diff: 0` | The old name still had an effect, or the chart isn't the installed one. | Stop, and find out which. |
| `kubectl diff: 1` | Somebody changed the site by hand. `-` is what runs now, and `+` is what the upgrade would put back. That could restart Pods. | Stop. Undo the change, or put it into the site's values with a release. |
| A higher number | `kubectl` couldn't compare. | Stop, and read its message. |

Now store the remaining values:

```bash
helm upgrade "$RELEASE" "$INCUMBENT_CHART" --namespace "$NAMESPACE" \
  --reset-values --values "$values" \
  --atomic --wait --timeout 5m --history-max 10
```

Then [finish as after a repair](recovery.md#when-you-are-done).

## After a change of the embedding image

The search compares the vectors of a question with those of the index. Both must come from
the same program. So the file `compared-embedding-digest` in the refresh root names the
image that made the vectors of the index. If another image runs, step 6 refuses to turn on
the timer.

Compute the vectors of the same texts before and after the release, and compare them.
Write the result and the full digests of both images into this new file:

```sh
COMPARISON_RESULT=$(mktemp /var/tmp/embedding-comparison.XXXXXX) && echo "$COMPARISON_RESULT"
```

Then add the file to the command of step 6:

```sh
chmod 0644 "$COMPARISON_RESULT"
as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units \
  "$COMPARISON_RESULT"
```

The command only checks that the file names both digests. Whether the vectors are the same,
you must see yourself. If they differ, go back to the image from before. This needs no
comparison, unless you have accepted the new one already.

On a new site, you write this file yourself when you
[turn on the refresh](nightly-refresh.md#write-down-the-image-of-the-vectors).

<!-- Remove after 2027-03-31: every site that needs this step has done it. -->

## Once: delete the search user of the first installation

This is only for a site that was installed before December 25, 2026. Do it after its first
release of a commit from that day or later. Today every index has a search user of its own.
The installation used to make one with a fixed name. No index needs it any more, and nothing
else deletes it.

Set the names of [Prepare](#prepare), take the site lease, and set `REFRESH_CONFIG` to the
[settings file of the refresh](nightly-refresh.md#check-it-without-running-it). This deletes
the user and its role:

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

It prints three numbers. 200 means deleted, and 404 means that there was nothing to delete.
Then search on the site, and give back the lease.

## Restart one part

Do [all steps before a repair](recovery.md#before-you-repair-something), with the lock on
the refresh root.

**Stop if** one of these is true, and do a release instead:

- The newest line of `helm history` doesn't say `deployed`.
- `cutover.refreshSlot` in its values, the slot in the record of the refresh and the slot
  that the Service `conversation-api` names aren't all the same.
- The node has no room for a second Pod of this part.

Set `RELEASE` and `NAMESPACE` to those of the site, `INCUMBENT_CHART` to the path of the
chart that is installed, and `DEPLOYMENT` to the part, for example `web`:

```bash
nonce=$(date -u +%Y%m%dT%H%M%S%NZ)
helm upgrade "$RELEASE" "$INCUMBENT_CHART" --namespace "$NAMESPACE" \
  --reuse-values --set-string "restartNonce.$DEPLOYMENT=$nonce" \
  --atomic --wait --timeout 5m --history-max 10 &&
  kubectl --namespace "$NAMESPACE" rollout status "deployment/$DEPLOYMENT" --timeout=5m
```

When the last command says that the part is ready,
[finish as after a repair](recovery.md#when-you-are-done). Keep the new `restartNonce` in
your values. Without it, the next release restarts the part once more.

## What the host needs

Everything that a release runs as root is in `/var/lib/depositarai-release`, where only
root can write: a checkout of your commit from the public repository, and `tools` with
Python, Helm and the GitHub CLI in the versions that the commit names. The release runs in
the systemd unit `depositarai-k3s-release`. What belongs to the refresh account, it reads
and writes with the rights of that account.

The host needs git, jq, `kubectl` in `/usr/local/bin`, a way to the addresses of the
Services, and these places on the internet:

| Host name | What for |
| --- | --- |
| `github.com`, `release-assets.githubusercontent.com` | The checkout and the tools |
| `ghcr.io`, `pkg-containers.githubusercontent.com` | The images and their signatures |
| `tuf-repo-cdn.sigstore.dev`, `tuf-repo.github.com` | The keys that check the signatures |
| `releases.astral.sh`, `pypi.org`, `files.pythonhosted.org`, `get.helm.sh` | The tools |

If one of them doesn't answer, the release stops before it changes the site. The running
site doesn't need them.

- The kubeconfig is `/etc/rancher/k3s/k3s.yaml`.
- The images are on the disk of `/var/lib/rancher/k3s`. If yours are somewhere else, set
  `K3S_IMAGE_STORE` to a folder on [that disk](recovery.md#the-disk-with-the-images). All
  images together have about 12 GB, but the node gets only the parts that it doesn't have.
- If the registry answers 403, the package isn't public or doesn't exist yet.
- The release checks no signature for `images.office-origin`, because it comes from your
  values. Check this digest yourself when you set it.

**On a host without a refresh,** the refresh root is empty, and the release runs as you.
Set `K3S_IMAGE_STORE`, and a `KUBECONFIG` that can read nodes and Secrets, list all Pods,
and create and delete Pods in the namespace of the site. `make` drops an empty argument, so
run the script itself. For the first release, add your values:

```sh
RELEASE_TOOLS=    # the absolute path of a directory for the tools
bash scripts/operations/k3s-release-tools.sh "$RELEASE_TOOLS"
export PATH="$RELEASE_TOOLS/tools/bin:$PATH"
bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" -f "$SITE_VALUES"
```

## Old images in the registry

The workflow `Old images` lists every week which images nobody needs any more. It deletes
them only if the repository variable `DELETE_OLD_IMAGES` is `true`. Before you set it, run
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
- the images of all commits on `main` since the oldest release that the site may still
  need: those of the last 30 days, and always the running one and the one before
- all versions of `public-edge`, because `images.office-origin` can stay on an old one for
  months
- the CI image of `main`, and the signature of every image that stays

It knows about releases only from the record of step 6. If you go back, write down that
release at once, because otherwise the workflow doesn't know that the site needs the older
images.
