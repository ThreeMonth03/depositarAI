# A new version, and the way back

A release puts a commit of `main` on the site: its images, its settings and its programs. It takes
about ten minutes, and visitors see the maintenance page meanwhile. If the new version is bad, [go
back](#go-back) to the one before in the same way.

**For install**, use the other guide. [Get a new
version](update-the-site.md#get-a-new-version) and [go
back](update-the-site.md#go-back-to-the-version-before) with the same command.

## The steps

Do them in the order of this page, from [Prepare](#prepare) to [Finish](#finish).

**When to start.** [What runs when](../operations.md#what-runs-when) has the times in which you must
not start. Before the nightly refresh, there must be enough time left to go back. Only [a way
back](#go-back) doesn't wait for that.

The command checks that `main` has built and signed the images, that there is room, and that the
certificates are good. At the end, it checks that the new version answers with the right catalog. If
not, it goes back by itself. **Three things only you can see.** They are marked with **Look**.

### Prepare

On the host, open `tmux`, go to your own checkout, and use [`site`](../operations.md) to set the
[names](../operations.md#names-in-the-commands). The site lease ends with the shell that takes it,
and with `tmux`, the shell stays when your connection breaks.

Then take the newest commit of `main` whose run of `Container image security` is green:

```sh
git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
git switch --detach refs/remotes/origin/main
COMMIT=$(git rev-parse HEAD)
```

From now on, `as_refresh` works in the checkout of this new version. The next step makes it.

### See what would change

This downloads the images and lists what is different. It changes nothing on the site, but the
images need room on the disk. If you have an alarm about this disk, [make
room](recovery.md#the-disk-with-the-images) first:

```sh
make release ARGS="--pull-only $SITE"
```

**Look:** do you expect these images and settings to change? If the image of a model is in the list,
first read [When the image of a model changes](#when-the-image-of-a-model-changes).

### Show the maintenance page

Take the site lease in this shell. It is a lock on a file, and only whoever holds it may change the
site. If this prints nothing, [somebody else has it](#if-somebody-else-has-the-lease):

```sh
exec 8<"$SITE_LEASE"
flock --exclusive --nonblock 8 && echo "You have the site lease."
```

Tell the next operator who has the lease and why the page is on.

Then, on the [machine in front of the site](machine-in-front.md), set `EDGE_TLS_VM_DIR` to the
folder of the running proxy:

```sh
echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
```

Open the public address. You must see the page now. If you know when you will be done, write this
time in UTC in place of `unknown`, for example `2027-01-15T16:00:00Z`, and the page shows it. If you
can't reach that machine, [close the entry](alarms.md#close-or-limit-the-entry) instead, and open it
again when you take the page off.

#### If somebody else has the lease

Wait with a new version. **If the site is broken, show the page now, because that needs no lease,**
and then call the person who has it. This lists the processes that have the file open, also your own
shell. `ps -fp` with the number after `/proc/` shows whose each one is:

```sh
sudo find /proc/[0-9]*/fd -maxdepth 1 -lname "$(realpath "$SITE_LEASE")" 2>/dev/null
```

You may end the other shell only if nobody answers and `systemctl is-active depositarai-k3s-release`
prints `inactive`. Check [`site`](../operations.md) and note what you stopped. Then take the lease again:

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

On the machine in front:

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
again. Check the commit with [`site`](../operations.md) and give back the lease with `exec 8<&-`.
You can delete an old checkout in
`/var/lib/depositarai-release` when no unit names it.

If visitors can [share searches](visitor-data.md#let-visitors-share-a-search), the timer that
deletes these belongs to another account. Give it the new version yourself:

```sh
TRACE_UNIT=depositarai-trace-expiry.service
TRACE_SOURCE=/var/lib/depositarai-release/$COMMIT
sudo sed -Ei "s#[^ ]+/scripts/.* prune #$TRACE_SOURCE/scripts/depositarai.py shared-searches prune #" \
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
| `release_rollback=ok` | the version from before this release | For a refreshed slot, the search API confirmed the previous revision, catalog digest and conversation contract. Go on [below the table](#the-version-from-before-still-runs). |
| `release_slot_sync=failed` | the version from before this release, but Helm is in the middle of it | Leave the page, the timer and the lease as they are, and don't run `helm rollback`. Do [Release](#release) again. It goes on where it stopped. |
| `refresh binding update failed` | the version that you have just released | Leave page, timer and lease. Do [Release](#release) again until it prints `release_receipt`. The version stays, even if this stops with another error. |
| Any other `release_rollback`, or `timeout` after 80 minutes | unknown | Leave page, timer and lease, and [go back by hand](release-by-hand.md#go-back-by-hand). |

### The version from before still runs

**After a new version,** it is the good one. Take the page off and search at once. With results,
turn the timer on and give back the lease. Without, show the page again and [go back by
hand](release-by-hand.md#go-back-by-hand).

**On the way back, it is the bad one, so leave the page on.** When the cause of the error is gone,
do [Release](#release) again. If the command keeps failing, [go back by
hand](release-by-hand.md#go-back-by-hand). After `release_receipt`, [take the page
off](#take-the-page-off), and leave it off only if a search has good results.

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
`install`](update-the-site.md#go-back-to-the-version-before) too. An older `make release` can refuse
the settings that a newer `install` has stored.

A new release of an earlier commit uses the current settings. Helm restores its own
saved values after a failed release or when you [go back by hand](release-by-hand.md#go-back-by-hand). On the maintainers' own site, [a version from
before the end of
2026](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#going-back-to-a-commit-from-before-the-end-of-2026)
needs other steps, so read these first.

<a id="before-you-go-back"></a>

**Keep the settings of the version you want back.** Until 2027-03-31, the commands
read old names and tell you which ones to use. If both names disagree, keep one.
The earlier chart needs its own keys, Pod labels and first catalog slot. If it
doesn't know the stored names, [go back by hand](release-by-hand.md#go-back-by-hand)
with its own Helm revision.

**Before you go back** to a version of December 2026 or earlier:

- [Take out by hand](withdraw-a-dataset.md) each dataset that must stay hidden. The earlier version
  shows it again as soon as the source says that it is public, even with the old text.
- Keep a copy of `files.json` from the refresh root. The earlier version forgets which files it has
  tried.
- Go back with the settings of that time. The earlier version refuses `reread_per_night`.
- [Look at the date of the refresh certificate](k3s-update.md#4-see-that-it-worked) yourself. The
  earlier version doesn't warn you.

**Is it the program, a setting or the catalog?**

- Bad since the release: it is the program, and you are right here.
- Bad since you changed a setting: [change it back](#change-a-setting) with the version that runs
  now. An older version may not bring it to the search API.
- Good after the release, and bad since the nightly refresh. If only the catalog is wrong,
  [leave it](recovery.md#leave-a-wrong-catalog). To change both, continue below.

If the recipe changed, the earlier program may be unable to read the new catalog.
The refresh [asks before deleting an older copy](nightly-refresh.md#it-has-paused).
The first catalog stays, but after the second changed night `--use-previous` can no
longer reach it. Choose the catalog in step 3 while the new program still runs.

**What time is it?** From 19:25 to 20:48 UTC, which is 3:25 to 4:48 in Taiwan, do only the first
step, and wait with the others until the nightly refresh has ended. At any other time, begin at
once.

1. If visitors see something wrong, [show the maintenance page](#show-the-maintenance-page) now.
   This needs no lease.
2. On the host, open `tmux`, go to your own checkout, and set the [names in the
    commands](../operations.md#names-in-the-commands). [Take the site
    lease](#show-the-maintenance-page). Stop both timers, because an older version could bring back a
    catalog that you have rejected:

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-{refresh,visibility}.timer
    as_refresh systemctl --user is-active depositarai-k3s-{refresh,visibility}.service
    ```

    Repeat the second command until it prints `inactive` or `failed` twice. `activating` means that
    one of them still works.

3. **Choose the catalog.**

    - Only the program is wrong. Keep the serving catalog if the old version can read it.
    - The program and catalog are wrong before the first refresh. The release still uses
      the old catalog. Skip `--use-previous`. Go back with that catalog, then correct
      the source and refresh it with the corrected version.
    - A refresh has switched to a newer recipe. If you need the earlier recipe, [restore
      the previous catalog](recovery.md#restore-the-previous-catalog) now. Continue only
      after `restored` or `already_restored`. If that copy is gone, stop. Use a version
      that can read the serving catalog or [rebuild](recovery.md#rebuild-from-empty-storage)
      with the settings and code you need.

4. Find the version before. This prints one line for each version, with its commit at the end:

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

5. Set `GOOD_COMMIT` to that commit, and take it instead of the newest `main`:

    ```sh
    git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main &&
      git switch --detach "${GOOD_COMMIT:?}" && COMMIT=$GOOD_COMMIT && echo "Going back to $COMMIT"
    ```

    **Go on only if** the last line is `Going back to` and this commit. Otherwise, you would release
    what is checked out now, perhaps the bad version.

6. Do the steps from [See what would change](#see-what-would-change) through [Take the page
   off](#take-the-page-off), and give back the lease. Leave out [Finish](#finish), because both timers
   stay off until there is a corrected version. Meanwhile, nothing takes datasets out of the search
   that are no longer public, so [do it yourself](withdraw-a-dataset.md) if you hear of one.
7. When there is a corrected version, release it with all steps. [Finish](#finish) turns the timer of
   the refresh on. The one of the hourly check needs a command of its own:

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
    ```

If the release command itself doesn't work, [go back by hand](release-by-hand.md#go-back-by-hand).

## The index dictionary

The index reads lists of words from a folder, and a release starts only if the files there are those
of its commit. **Did `install` make your site?** Then start it again, because it copies them.
Otherwise, copy them yourself, on the host and in a checkout of the version that you release.
`DICTIONARY` is the folder `dictionary` in `storage.folder`. Without `storage.folder`, it is the
folder of the volume that belongs to the claim in `inputs.catalogDictionary`:

```sh
words=deploy/config/opensearch/dictionary
cp -a "$words/." "${DICTIONARY:?}/" &&
  (cd "$DICTIONARY" && sha256sum -c SHA256SUMS)
```

**It worked if** each line ends with `OK`. If the release says that it can't read the folder, the
volume isn't a folder of this machine, or your account may not read it.

## Change a setting

**Did `install` make your site?** Then change its settings file, and [start the command
again](update-the-site.md#change-a-setting). The rest of this section is for a site that you
release with `make release`.

The site keeps its settings from release to release. Some have [new
names](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#the-settings-of-a-new-site)
now. The old names still work until March 31, 2027, and the release stores the new ones. If your
settings have both names, their values must be the same.

To change one, add a Helm option to `ARGS` in both commands with `make release`: `--set` for one
value, or a file:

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
| `office-origin-settings`: the listener for the machine in front | `office-origin` | The site doesn't answer for a moment. |

For a [model key](models.md#replace-the-key-of-a-model-service), use `install`.
If you change a ConfigMap or Secret that you made yourself, the next release restarts `public-edge`
and `office-origin` if they read it. The switch in `inputs.entryMode` works without a restart.

You can delete old ConfigMaps of the entry when no revision in `helm history` needs them.

## Once: say who runs the site

This is only for a site that was installed before `operator` was a setting of the chart.

1. [Update the monitoring](alarms-by-e-mail.md#set-it-up) with this commit. It then tells the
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

Release the image on its own. For the answer model or reranker, record the same invented cases
twice on the old image and twice on the new one. Use a fresh model process and a new private file
for each start. Keep the weights, requests, case order and settings fixed. Avoid cached replies.

The two programs below need Python 3.13 and the packages of the search API. Install the packages
once, into a new folder:

```sh
tools=/absolute/private/comparison
bash scripts/ci/install/packages.sh "$tools" release
```

For the pinned answer model, forward the port to the model and set `SEARCH_API_ANSWER_ADDRESS`
to it. Run this once per start, with the full image digest (64 hex digits), a unique start ID
and one of `old1.jsonl`, `old2.jsonl`, `new1.jsonl` and `new2.jsonl`:

```sh
PYTHONPATH=src "$tools/release/bin/python" -m depositarai.operations.evaluation.planner_trials \
  --image-digest "$digest" --start-id "$start" "$file"
```

For the reranker, record the exact request bodies and replies from the same ranking trials on
each start. Use the [record format](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/evaluation/model_swap.py).
Write one JSON object per line. Start with `image_digest`, `model_digest`, `start_id` and
`request_count` (all requests in the file). For each case give `case_id`, `case_digest` (SHA-256
of the same case input), `requests` (the bodies as strings, each with a list of `passages`) and
the actual `decision`. In `ranking`, map each dataset ID to its score in `scores`, give all IDs
in descending score order in `order`, and the IDs shown to the visitor in order in `shown`.

```sh
PYTHONPATH=src "$tools/release/bin/python" -m depositarai.operations.evaluation.model_swap \
  old1.jsonl old2.jsonl new1.jsonl new2.jsonl
```

**0** means continue. Both old runs must agree exactly. On each new run, the text and decisions
must agree, and the reranker must keep the shown order and the same datasets above the relevance
cutoff. Scores may differ by at most 0.001. **1** means [go back](#go-back) because a result
changed or was incomplete. **2** means the recordings can't be compared. Fix the inputs and
record again before continuing. Keep the files private.

### After a change of the embedding image

The search compares the vectors of a question with those of the index. Both must come from the same
program. So the file `compared-embedding-digest` in the refresh root names the image that made the
vectors of the index. If another image runs, [Finish](#finish) refuses to turn on the timer.

Compute the vectors of the same texts before and after the release. Each number may differ by at most 0.00001. Write the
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
but [make the catalog anew](update-the-site.md#make-the-catalog-anew).

<a id="restart-one-part"></a>
<a id="remove-a-value-that-the-chart-no-longer-has"></a>
<a id="go-back-by-hand"></a>

## Work without a release

[Change a running site by hand](release-by-hand.md) says how you restart one part, remove a value
that the chart no longer has, and go back if the release command itself doesn't work.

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
  `K3S_IMAGE_STORE` to a folder on [that disk](recovery.md#the-disk-with-the-images). Set it for
  `depositarai site` and in `heartbeat-disk.env` too. The disk must be less than 80% full. All
  images together have about 12 GB, and if one of them is missing on the node, there must be room
  for all of them below these 80%.
- If the registry answers 403, the package isn't public or doesn't exist yet.
- The release checks no signature for `images.frontMachineListener`, because it comes from your values.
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
