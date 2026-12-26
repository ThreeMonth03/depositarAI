# A new version, and the way back

A release puts a commit of `main` on the site: its images, its settings and its programs. It takes
about ten minutes, and visitors see the maintenance page meanwhile. If the new version is bad, [go
back](#go-back) to the one before in the same way.

## The steps

Do them in the order of this page, from [Prepare](#prepare) to [Finish](#finish).

**When to start.** [What runs when](../operations.md#what-runs-when) has the times in which you must
not start. Before the nightly refresh, there must be enough time left to go back. Only [a way
back](#go-back) doesn't wait for that.

The command checks that `main` has built and signed the images, that there is room, and that the
certificates are good. At the end, it checks that the new version answers with the right catalog. If
not, it goes back by itself. **Three things only you can see.** They are marked with **Look**.

### Prepare

On the host, open `tmux`, go to your own checkout, and set the [names in the
commands](../operations.md#names-in-the-commands). The site lease ends with the shell that takes it,
and with `tmux`, the shell stays when your connection breaks.

Then take the newest commit of `main` whose run of `Container image security` is green:

```sh
git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
git switch --detach refs/remotes/origin/main
COMMIT=$(git rev-parse HEAD)
```

From now on, `as_refresh` works in the checkout of this new version. The next step makes it.

### See what would change

This gets the images and lists what is different. It changes nothing on the site:

```sh
make release ARGS="--pull-only $SITE"
```

**Look:** do you expect these images and settings to change? If the image of a model is in the list,
first read [When the image of a model changes](#when-the-image-of-a-model-changes).

### Show the maintenance page

Take the site lease in this shell. If this prints nothing, [somebody else has
it](#if-somebody-else-has-the-lease):

```sh
exec 8<"$SITE_LEASE"
flock --exclusive --nonblock 8 && echo "You have the site lease."
```

Write into the [site record](recovery.md#the-site-record) that you have the lease, and why the page
is on. Whoever comes later must know whether it may be taken off.

Then, on the office VM, set `EDGE_TLS_VM_DIR` to the folder of the running proxy:

```sh
echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
```

Open the public address. You must see the page now. If you can't reach the VM, [close the
entry](alarms.md#close-or-limit-the-entry) instead, and open it again when you take the page off.

#### If somebody else has the lease

Wait with a new version. **If the site is broken, show the page now, because that needs no lease,**
and then call the person who has it. This lists the processes that have the file open, also your own
shell. `ps -fp` with the number after `/proc/` shows whose each one is:

```sh
sudo find /proc/[0-9]*/fd -maxdepth 1 -lname "$(realpath "$SITE_LEASE")" 2>/dev/null
```

You may end the other shell only if nobody answers and `systemctl is-active depositarai-k3s-release`
prints `inactive`. Write into the site record that you do it, and see there what the other person
was doing. Then take the lease again:

```sh
other_shell=    # the number after /proc/
sudo kill -HUP "${other_shell:?}"
```

### Release

```sh
as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
make release ARGS="$SITE"
```

**If the last result is `release_receipt`,** go on. If not, look it up under [How it
ended](#how-it-ended).

### Compare the models

Only if the image of a model has changed: [ask it the same
again](#when-the-image-of-a-model-changes).

### Take the page off

On the office VM:

```sh
rm -- "$EDGE_TLS_VM_DIR/maintenance"
```

**Look:** search at once through the public address. If there are no results, show the page again
and [go back](#go-back).

### Finish

`COMMIT` must be the version that runs now. If another page sent you here, set the [names in the
commands](../operations.md#names-in-the-commands) first. This gives the refresh and the hourly check
that version, turns the timer of the refresh on, and prints when it runs next:

```sh
as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units
```

If something doesn't fit, it stops, and one or both timers stay off. Repair the cause and run it
again. Then give back the lease with `exec 8<&-`, and write down the commit in your [site
record](recovery.md#the-site-record). You can delete an old checkout in
`/var/lib/depositarai-release` when no unit names it.

If visitors can [share searches](visitor-data.md#let-visitors-share-a-search), the timer that
deletes these belongs to another account. Give it the new version yourself:

```sh
TRACE_UNIT=depositarai-trace-expiry.service
TRACE_SOURCE=/var/lib/depositarai-release/$COMMIT
sudo sed -Ei "s#[^ ]+/scripts/.* prune #$TRACE_SOURCE/scripts/depositarai.py search-traces prune #" \
  "/etc/systemd/system/$TRACE_UNIT"
sudo systemctl daemon-reload && sudo systemctl start "$TRACE_UNIT"
```

If it is a user unit in `~/.config/systemd/user`, run the same `sed` on that file and use
`systemctl --user`, as its account and without `sudo`. `systemctl list-timers 'depositarai*'` shows
its name.

On the maintainers' own site, also [write down the release on
GitHub](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#write-down-each-release).

## How it ended

| Last result in the output | The site runs | What to do |
| --- | --- | --- |
| `release_receipt` | the version that you have just released | Go on with [Compare the models](#compare-the-models). |
| An error, and none of the lines below | the version from before this release | Nothing has changed. [Messages and codes](messages.md#a-release-refuses-to-start) explains the error. Go on [below the table](#the-version-from-before-still-runs). |
| `release_rollback=ok` | the version from before this release | The other one didn't work. Go on [below the table](#the-version-from-before-still-runs). |
| `release_slot_sync=failed` | the version from before this release, but Helm is in the middle of it | Leave the page, the timer and the lease as they are, and don't run `helm rollback`. Do [Release](#release) again. It goes on where it stopped. |
| `refresh binding update failed` | the version that you have just released | Leave page, timer and lease. Do [Release](#release) again until it prints `release_receipt`. The version stays, even if this stops with another error. |
| Any other `release_rollback`, or `timeout` after 80 minutes | unknown | Leave page, timer and lease, and [go back by hand](#go-back-by-hand). |

### The version from before still runs

**After a new version,** it is the good one. Take the page off and search at once. With results,
turn the timer on and give back the lease. Without, show the page again and [go back by
hand](#go-back-by-hand).

**On the way back, it is the bad one, so leave the page on.** When the cause of the error is gone,
do [Release](#release) again. If the command keeps failing, [go back by hand](#go-back-by-hand).
After `release_receipt`, [take the page off](#take-the-page-off), and leave it off only if a search
has good results.

This turns the timer on without a new release:

```sh
as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
```

### If your shell was closed

The release goes on without your shell, but the lease is gone. Wait until the first command prints
`inactive`. The second one shows how it ended:

```sh
systemctl is-active depositarai-k3s-release
sudo journalctl -eu depositarai-k3s-release
```

Then set the [names in the commands](../operations.md#names-in-the-commands), take the lease again,
and look up the result in the table above.

## Go back

**Did `install` make your site?** Then [go back with
`install`](install.md#go-back-to-the-version-before) too. An older `make release` can refuse the
settings that a newer `install` has stored.

You release the version before once more. The catalog and your settings stay as they are. On the
maintainers' own site, [a version from before the end of
2026](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#going-back-to-a-commit-from-before-the-end-of-2026)
needs other steps, so read these first.

**Is it the program, a setting or the catalog?**

- Bad since the release: it is the program, and you are right here.
- Bad since you changed a setting: [change it back](#change-a-setting) with the version that runs
  now. An older version may not bring it to the search API.
- Good after the release, and bad since the nightly refresh: it is [the
  catalog](recovery.md#leave-a-wrong-catalog). The refresh moves the searches to it at about 20:40
  UTC, which is 4:40 in Taiwan. Before that, it can't be tonight's catalog.

**Is the catalog newer than the version before?** This is so if the bad version has a higher
`RECIPE_VERSION` in `src/depositarai/catalog/build/identity.py`, and the nightly refresh has [built a
new catalog](nightly-refresh.md#after-a-version-that-fills-a-new-field) since. The older version can't
read it. So first [go back to the old catalog](recovery.md#leave-a-wrong-catalog), which exists only
until the next refresh. After that, only a corrected version helps.

**What time is it?** From 19:25 to 20:48 UTC, which is 3:25 to 4:48 in Taiwan, do only the first
step, and wait with the others until the nightly refresh has ended. At any other time, begin at
once.

1. If visitors see something wrong, [show the maintenance page](#show-the-maintenance-page) now.
   This needs no lease.
2. On the host, open `tmux`, go to your own checkout, and set the [names in the
    commands](../operations.md#names-in-the-commands). [Take the site
    lease](#show-the-maintenance-page). Then turn the timer of the refresh off. If you are still
    working at 19:30 UTC, this night has no refresh:

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    ```

3. Find the version before. This prints one line for each version, with its commit at the end:

    ```sh
    helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
      jq -r '.[] | "\(.revision) \(.status) \(.updated)"' |
      while read -r revision state; do
        commit=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" \
          --revision "$revision" --output json </dev/null | jq -r .sourceRevision)
        echo "$revision $state $commit"
      done
    ```

    The version that runs is `deployed`. From there, go up to the first line that says `superseded`
    and has another commit. This is the version before.

4. Set `GOOD_COMMIT` to that commit, and take it instead of the newest `main`:

    ```sh
    git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main &&
      git switch --detach "${GOOD_COMMIT:?}" && COMMIT=$GOOD_COMMIT && echo "Going back to $COMMIT"
    ```

    **Go on only if** the last line is `Going back to` and this commit. Otherwise, you would release
    what is checked out now, perhaps the bad version.

5. Do all steps from [See what would change](#see-what-would-change) to [Finish](#finish). The first
   one makes the checkout of the older version, so don't leave it out. If the release stops at the
   lock, the hourly check has it, from five past every hour for up to 21 minutes. Try again then.

If the release command itself doesn't work, [go back by hand](#go-back-by-hand).

## Change a setting

**Did `install` make your site?** Then change its settings file, and [start the command
again](install.md#change-a-setting-or-the-version). The rest of this section is for a site that you
release with `make release`.

The site keeps its settings from release to release. Some have
[new names](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#the-settings-of-a-new-site)
now. Until March 31, 2027, the release and
`install` also accept the old ones, and the release stores the new ones. If your settings have both
names, their values must agree. Helm itself knows only the new names. If you go back, the site gets
its previous settings back too, with their old names.

To change one, add a Helm option to `ARGS` in
both commands with `make release`: `--set` for one value, or a file:

```sh
make release ARGS="$SITE -f $NEW_VALUES"
```

A list replaces the whole list from before. In `entryPolicy`, the fields that you leave out stay as
they are.

The release writes the settings of the entry into ConfigMaps, and a part restarts only if its own
have changed:

| Settings | What restarts | What visitors notice |
| --- | --- | --- |
| `entry-settings`: quotas, limits, the browser check, the public entry | `public-edge`, `quota-redis` | New searches are refused for a moment. |
| `gateway-settings`: the gateway of the website | `web-nginx` | |
| `sessions-settings`: the Redis of the open conversations | `session-redis` | |
| `office-origin-settings`: the listener for the VM | `office-origin` | The site doesn't answer for a moment. |

For a [model key](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#replace-the-key-of-a-model-service), use `install`.
If you change a ConfigMap or Secret that you made yourself, the next release restarts `public-edge`
and `office-origin` if they read it. The switch in `inputs.entryMode` works without a restart.

You can delete old ConfigMaps of the entry when no revision in `helm history` needs them.

## Once: say who runs the site

This is only for a site that was installed before `operator` was a setting of the chart.

1. [Update the monitoring](alarms.md#get-the-alarms-by-e-mail) with this commit. It then tells the
   website for how many days it keeps its data.
2. Put `operator.name` and `operator.email` into a file, and add it to `ARGS` in the next
   release, as in [Change a setting](#change-a-setting).
3. The address for deletions used to be `trace-deletion-contact` in the Secret `site-notice`. The
   website doesn't read it any more, but without it, the Pod `web` of the release before doesn't
   start if visitors can share searches there. So delete this entry only after the release that
   follows.

Before you go back to a commit without `operator`, see that the Secret still has the old entry:

```sh
kubectl --namespace "$SITE_NAMESPACE" get secret site-notice \
  --output jsonpath='{.data.trace-deletion-contact}' | grep -q . && echo "has the entry"
```

If this prints nothing, put the entry back first.

<!-- Remove after 2027-03-31: every site that needs this step has done it. -->

## Once: confirm that old logs are deleted

This is only for a site with a public entry. [See that the timer for the old logs
works](visitor-data.md#see-that-it-is-deleted), and add `--set logCleanupConfirmed=true` to the next
release, as in [Change a setting](#change-a-setting). The chart refuses the release without it.

<!-- Remove after 2027-03-31: every site that needs this step has done it. -->

## Tell visitors about the work

A notice at the top of the website can announce the work. It appears within about a minute, and goes
away by itself at the end. `kubeconfig` is the file of the [user of the nightly
refresh](nightly-refresh.md#rights-in-the-cluster), who may change the notice:

```sh
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" --namespace "$SITE_NAMESPACE" \
  set --start 2030-01-15T21:30:00+08:00 --end 2030-01-15T22:00:00+08:00 \
  --kind scheduled --text "系統更新期間將暫停搜尋。"
```

`--kind degraded` says that the service is reduced. The end may be 30 days away, and the text may
have 120 characters. To see or remove the notice, write `show` or `clear` in place of `set` and its
options. A notice doesn't stop any search. Only the [maintenance page](#show-the-maintenance-page)
does.

A visitor whose page is open can go on after the release. A conversation lasts 30 minutes from its
start, and the restart doesn't change that. If a release changes what is saved of a conversation,
all of them end, and the page offers a new search.

## When the image of a model changes

Release it without other changes, and keep some of its answers from before. Ask the model itself
through `kubectl port-forward`, because the site doesn't show its answers. For a language model, use
temperature 0 and a fixed seed. After the release, ask the same again.

**Look:** are the texts identical, and does the reranker give the same order? Its scores may differ
by 0.001, and the numbers of a vector by 0.00001. If not, [go back](#go-back).

### After a change of the embedding image

The search compares the vectors of a question with those of the index. Both must come from the same
program. So the file `compared-embedding-digest` in the refresh root names the image that made the
vectors of the index. If another image runs, [Finish](#finish) refuses to turn on the timer.

Compute the vectors of the same texts before and after the release, and compare them. Write the
result and the full digests of both images into this new file:

```sh
COMPARISON_RESULT=$(mktemp /var/tmp/embedding-comparison.XXXXXX) && echo "$COMPARISON_RESULT"
```

Then add the file to the command of [Finish](#finish):

```sh
chmod 0644 "$COMPARISON_RESULT"
as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units \
  "$COMPARISON_RESULT"
```

The command only checks that the file names both digests. Whether the vectors are the same, you must
see yourself. If they differ, go back to the image from before. This needs no comparison, unless you
have accepted the new one already.

If [`install`](install.md) made your site, it leaves the refresh off then. Don't compare anything,
but [make the catalog anew](install.md#make-the-catalog-anew).

## Restart one part

Do [all steps before a repair](recovery.md#before-you-repair-something), with the lock on the
refresh root.

**Stop if** one of these is true, and do a release instead:

- The newest line of `helm history` doesn't say `deployed`.
- `refresh.slot` in its values, the slot in the record of the refresh and the slot that the
  Service `conversation-api` names aren't all the same.
- The node has no room for a second Pod of this part.

Set `RELEASE` and `NAMESPACE` to those of the site, `INCUMBENT_CHART` to the path of the chart that
is installed, and `DEPLOYMENT` to the part, for example `web`:

```bash
nonce=$(date -u +%Y%m%dT%H%M%S%NZ)
helm upgrade "$RELEASE" "$INCUMBENT_CHART" --namespace "$NAMESPACE" \
  --reuse-values --set-string "restartNonce.$DEPLOYMENT=$nonce" \
  --atomic --wait --timeout 5m --history-max 10 &&
  kubectl --namespace "$NAMESPACE" rollout status "deployment/$DEPLOYMENT" --timeout=5m
```

When the last command says that the part is ready, [finish as after a
repair](recovery.md#when-you-are-done). Keep the new `restartNonce` in your values. Without it, the
next release restarts the part once more.

## Remove a value that the chart no longer has

Helm stores the values of the site and gives them to each new chart. So if a chart no longer knows a
name, it isn't enough to delete it from your own file.

Prepare as in [Restart one part](#restart-one-part), with the same variables. Leave out the
maintenance page and the wait, because nothing restarts after these two comparisons.

**Stop if** the newest line of `helm history` doesn't say `deployed`, or if the record of the
refresh and the Service `conversation-api` name different slots. Put the old names into `del`. This
changes nothing yet, and it also brings the slot of the catalog up to date:

```bash
values=$(mktemp) manifest=$(mktemp)
slot=$(kubectl --namespace "$NAMESPACE" get service conversation-api --output json |
  jq -r '.spec.selector["depositarai-catalog-slot"] // ""')
helm get values "$RELEASE" --namespace "$NAMESPACE" --output json |
  jq --arg slot "$slot" 'del(.cpuOnly, .inputs.fixtureCatalog)
    | .refresh.slot = $slot' >"$values"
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

## Go back by hand

Do this only if the release command itself doesn't work. Helm keeps the last ten revisions, and each
way back counts as one too. If [`install`](install.md) had to remove the programs, for example after
a certificate had ended, Helm knows only the revisions since then.

1. **Prepare.** Do [all steps before a repair](recovery.md#before-you-repair-something). Keep the
   lock until the record of the refresh is correct.
2. **Choose the revision.** `helm history` lists them. Set `GOOD_REVISION` to its number, and look
    at what is in it and at what runs now:

    ```sh
    helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision "$GOOD_REVISION"
    helm get manifest "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision "$GOOD_REVISION"
    kubectl --namespace "$SITE_NAMESPACE" get service conversation-api -o yaml
    as_refresh python3 -B -m depositarai.operations.deployment.release.preflight --active-refresh-slot "$REFRESH_ROOT"
    ```

    Set `GOOD_API_IMAGE` to `images.conversation-api` in the values, `GOOD_COMMIT` to
    `sourceRevision`, and `ACTIVE_SLOT` to the slot that the last command prints.

    **Stop if** one of these is true:

    - The Service `conversation-api` has another selector in that revision than now. Compare all its
      lines, not only the slot.
    - Its `depositarai-catalog-slot` isn't `ACTIVE_SLOT`, or the last command prints no slot.
    - The API container in that revision has another image than `GOOD_API_IMAGE`.
    - The models, the index or the volumes of Redis don't fit that revision any more.
    - Its values have no `operator`, and the command in [Say who runs the
      site](#once-say-who-runs-the-site) doesn't find the old entry. Put the entry back first.

    Then release the older commit, or [repair the
    refresh](recovery.md#finish-an-interrupted-refresh) first.

3. **Put the search API back,** if the slot isn't `seed`. Helm doesn't know this Deployment, because
    the refresh made it. Write down the two UIDs, and look for the revision with `GOOD_API_IMAGE`.
    If there is more than one, take the one whose commit is `GOOD_COMMIT`:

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

    **Stop if** none fits, for example because the refresh made a new slot since then, or if the
    Pods of this Deployment don't have all labels of the selector. Otherwise:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" rollout undo \
      "deployment/conversation-api-$ACTIVE_SLOT" --to-revision="${GOOD_SLOT_REVISION:?}"
    ```

4. **Put back everything else:**

    ```sh
    helm rollback "$HELM_RELEASE" "$GOOD_REVISION" --namespace "$SITE_NAMESPACE" --wait --timeout 10m
    ```

    The newest line of `helm history` must say `deployed`, and `helm get values` must show
    `GOOD_COMMIT` as `sourceRevision`.

5. **Check the search API.** Wait with `kubectl rollout status` for `conversation-api-$ACTIVE_SLOT`,
   or for `conversation-api` if the slot is `seed`. It must run `GOOD_API_IMAGE`, and
   `readyReplicas` must be as large as `spec.replicas`. The two UIDs must be the same as before.
   Then [compare the whole selector and the labels of the Pods](recovery.md#see-what-is-running)
   with what you saved while you prepared.
6. **Correct the record of the refresh.** It still names the newer commit. This keeps a copy and
    writes the older one:

    ```sh
    as_refresh bash -euc '
      umask 077
      cp -p -- "$1/refresh.json" "$1/refresh.before"
      jq --arg commit "$2" ".active.revision = \$commit" "$1/refresh.before" >"$1/refresh.new"
      mv -- "$1/refresh.new" "$1/refresh.json"' _ "$REFRESH_ROOT" "$GOOD_COMMIT"
    ```

    Then let go of the lock.

7. **Check the route** with [the check of the
   refresh](nightly-refresh.md#check-it-without-running-it). It passes only if the Service leads to
   exactly one ready API, with this commit and the right catalog.
8. Take the page off, and search at once. If there are no results, show it again. Then [read the
   check](alarms.md#read-both-checks) of the office VM. It must say `ok`.
9. Do [Finish](#finish) with `COMMIT` set to that commit. If its checkout is gone, [See what would
   change](#see-what-would-change) makes it again. This turns the timer on. Give back the lease.

**If a step fails, show the page again, and leave the timer off.**

Don't delete the volumes of Redis on the way back. If a Redis doesn't start, [Messages and
codes](messages.md#a-line-in-a-log) explains the line in its log.

## What the host needs

Everything that a release runs as root is in `/var/lib/depositarai-release`, where only root can
write: a checkout of your commit from the public repository, and `tools` with Python, Helm and the
GitHub CLI in the versions that the commit names. The release runs in the systemd unit
`depositarai-k3s-release`. What belongs to the refresh account, it reads and writes with the rights
of that account.

The host needs git, jq, `kubectl` in `/usr/local/bin`, a way to the addresses of the Services, and
these places on the internet:

| Host name | What for |
| --- | --- |
| `github.com`, `release-assets.githubusercontent.com` | The checkout and the tools |
| `ghcr.io`, `pkg-containers.githubusercontent.com` | The images and their signatures |
| `tuf-repo-cdn.sigstore.dev`, `tuf-repo.github.com` | The keys that check the signatures |
| `releases.astral.sh`, `pypi.org`, `files.pythonhosted.org`, `get.helm.sh` | The tools |

If one of them doesn't answer, the release stops before it changes the site. The running site
doesn't need them.

- The kubeconfig is `/etc/rancher/k3s/k3s.yaml`.
- The images are on the disk of `/var/lib/rancher/k3s`. If yours are somewhere else, set
  `K3S_IMAGE_STORE` to a folder on [that disk](recovery.md#the-disk-with-the-images). All images
  together have about 12 GB, but the node gets only the parts that it doesn't have.
- If the registry answers 403, the package isn't public or doesn't exist yet.
- The release checks no signature for `images.office-origin`, because it comes from your values.
  Check this digest yourself when you set it.

**On a host without a refresh,** the refresh root is empty, and the release runs as you. Set
`K3S_IMAGE_STORE`, and a `KUBECONFIG` that can read nodes and Secrets, list all Pods, and create and
delete Pods in the namespace of the site. `make` drops an empty argument, so run the script itself.
[`install`](install.md) does all of this for you. `SITE_VALUES` is a file with the settings that you
change:

```sh
RELEASE_TOOLS=    # the absolute path of a directory for the tools
bash scripts/operations/k3s-release-tools.sh "$RELEASE_TOOLS"
export PATH="$RELEASE_TOOLS/tools/bin:$PATH"
bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" -f "$SITE_VALUES"
```
