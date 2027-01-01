# A new version, and the way back

A release puts a commit of `main` on the site: its images, its settings and its programs. It takes
about ten minutes, and visitors see the maintenance page meanwhile. If the new version is bad, [go
back](#go-back) to the one before in the same way.

**For install**, use the other guide. [Get a new
version](update-the-site.md#get-a-new-version) and [go
back](update-the-site.md#go-back-to-the-version-before) with the same command.

## The steps

Do them in the order of this page, from [Prepare](#prepare) to [Finish](#finish). Without a nightly
refresh, use [the script](#without-a-refresh) in place of `make release`, and leave out the commands
with `as_refresh`.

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

This downloads the images and lists those that would be different. It also names each setting that
would change, but not its value. It changes nothing on the site, but the images need room on the
disk. If you have an alarm about this disk, [make room](recovery.md#the-disk-with-the-images) first:

```sh
make release ARGS="--pull-only $SITE"
```

**Look:** do you expect these images and settings to change? If the image of a model is in the list,
first read [When the image of a model changes](#when-the-image-of-a-model-changes). A new version may
also restart programs whose image stays the same. If this includes the language models, the release
takes some minutes longer.

### Show the maintenance page

**If visitors see something wrong, [shut them out](open-to-visitors.md#shut-visitors-out-at-once)
first,** because that needs no lease.

Take the site lease in this shell. It is a lock on a file, and only whoever holds it may change the
site. If this prints nothing, [somebody else has it](#if-somebody-else-has-the-lease):

```sh
exec 8<"$SITE_LEASE"
flock --exclusive --nonblock 8 && echo "You have the site lease."
```

Tell the next operator who has the lease and why the page is on.

Then, on the [machine in front of the site](machine-in-front.md), [set
`EDGE_TLS_VM_DIR`](../operations.md#on-the-machine-in-front) and write the end into its folder:

```sh
date -u -d '10 minutes' +%Y-%m-%dT%H:%M:%SZ >"${EDGE_TLS_VM_DIR:?}/maintenance"
```

Open the public address. The page should show the estimated end in UTC, ten minutes from now
in this example. Change the estimate to fit your release. If you can't estimate it, write
`unknown` instead. The page shows a time only while it is still in the future.

If you can't reach that machine, [close the entry](alarms.md#close-or-limit-the-entry) or stop the
[tunnel](tunnel.md) instead. Open the public address to see that nobody gets in, and undo this when
you take the page off.

#### If somebody else has the lease

Wait with a new version. **If the site is broken, show the page now, because that needs no lease,**
and then call the person who has it. This shows who holds the lock: the number of the process, its
account, when it began and its command. A program that this shell has started comes on a line of its
own:

```sh
sudo find /proc/[0-9]*/fd -maxdepth 1 -lname "$(realpath "$SITE_LEASE")" 2>/dev/null |
  sed 's#/fd/#/fdinfo/#' | xargs -r sudo grep -ls ^lock: | cut -d/ -f3 |
  xargs -rn1 ps -o pid=,user=,lstart=,args= -p
```

You may end the other shell only if nobody answers and `systemctl is-active depositarai-k3s-release`
prints `inactive`. Check [`site`](../operations.md) and note what you stopped. Then take the lease again:

```sh
other_shell=    # the number of the shell
sudo kill -HUP "${other_shell:?}"
```

### Release

```sh
as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
make release ARGS="$SITE"
```

After the refresh, AI may be [looking for missing
entries](nightly-refresh.md#let-ai-look-for-missing-entries). Then the release stops, and its message
has the command that ends this program. Type it, and release again.

If its report shows `"office_origin_template_changed": true`, the listener for the machine in front
restarts too, and the site doesn't answer for a moment.

The command says at its end what happened, in a line that begins with `Result:`.

**If it says `the new version runs`,** go on. If not, look it up under [How it
ended](#how-it-ended).

### Compare the models

Only if the image of a model has changed: [search for the same
again](#when-the-image-of-a-model-changes).

### Take the page off

On the machine in front:

```sh
rm -- "$EDGE_TLS_VM_DIR/maintenance"
```

**Look:** search at once through the public address. After a way back, also repeat what was wrong. If
there are no results, or it is still wrong, show the page again and [go back](#go-back).

### Finish

`COMMIT` must be the version that runs now. If another page sent you here, set the [names in the
commands](../operations.md#names-in-the-commands) first. This gives the refresh and the hourly check
that version, turns the timer of the refresh on, and prints when it runs next:

```sh
as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units
```

If something doesn't fit, it stops, and some of the timers stay off. Repair the cause and run it
again. If a service `is not installed`, add
`/var/lib/depositarai-release/tools/bin/python3 "$REFRESH_CONFIG"` to the command, and it makes all
services anew. Then turn on the timer of the hourly check too, with the last command of [Go
back](#go-back). Check the commit with [`site`](../operations.md).

A release doesn't change the [machine in front](machine-in-front.md). [Make its settings
again](machine-in-front.md#change-the-settings-of-the-machine-in-front), and look at what is different.
If you have the monitoring, update [the small one](monitoring.md#update-it) or [the full
one](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#change-a-setting)
too. Until then, its alarms can miss a number that the new version calls by another name.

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

Now give back the lease with `exec 8<&-`. You can delete an old checkout in
`/var/lib/depositarai-release` when no unit names it.

## How it ended

The line that begins with `Result:` says what this release did to the site.

| `Result:` | What to do |
| --- | --- |
| `the new version runs` | Go on with [Compare the models](#compare-the-models). |
| `the site is as it was before this release` | The release changed nothing, or it went back by itself. Go on [below the table](#the-site-is-as-it-was-before). |
| `it isn't sure which version runs` | Leave page, timer and lease. Repair [what the error names](messages.md#a-release-refuses-to-start), and do [Release](#release) again. It goes on where it stopped. If the release doesn't succeed then either, [go back by hand](release-by-hand.md#go-back-by-hand). But if `release_slot_sync=failed` stands above, the version from before still answers, so don't run `helm rollback`. |

### The site is as it was before

**If the release before this one ended with `it isn't sure`,** that is still so. Do what the table
says about it.

**After a new version,** the good one still runs. [Messages and
codes](messages.md#a-release-refuses-to-start) explains the error. Take the page off and search at
once. With results, turn the timer on and give back the lease. Without, show the page again and [go
back by hand](release-by-hand.md#go-back-by-hand).

**On the way back, the bad one still runs, so leave the page on.** When the cause of the error is
gone, do [Release](#release) again. If the command keeps failing, [go back by
hand](release-by-hand.md#go-back-by-hand). When the good one runs, [take the page
off](#take-the-page-off), and leave it off only if a search has good results.

This turns the timer on without a new release, and sets `COMMIT` to the version that runs:

```sh
COMMIT=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r '.sourceRevision // empty')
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
and look up the line with `Result:` in the table above. If there is none, take the row `it isn't
sure`.

## Go back

**Did `install` make your site?** Then [go back with
`install`](update-the-site.md#go-back-to-the-version-before) too. An older `make release` can refuse
the settings that a newer `install` has stored.

**You needn't save any settings.** The older version gets those of today. If it doesn't know one of
them, the release says `Unknown setting` or `site file: unknown key 'country'`, and changes nothing.
Then [go back by hand](release-by-hand.md#go-back-by-hand), because that also brings back the
settings of that time.

**Is it the program, a setting or the catalog?**

- Bad since the release: it is the program, and you are right here. If a setting has changed with it,
  [change that back](#change-a-setting) first, because the older version gets the settings of today.
  Step 3 shows how you compare them.
- Bad since you changed a setting: [change it back](#change-a-setting) with the version that runs
  now. An older version may not bring it to the search API.
- Good after the release, and bad since the nightly refresh: it is the catalog, so [leave
  it](recovery.md#leave-a-wrong-catalog). To change both, continue below.
- Only the summaries are wrong. Type `python3 scripts/depositarai.py entry summaries-on-request`
  first. The search stays open, and [a summary comes only after a
  click](alarms.md#close-or-limit-the-entry), until you type `summaries-automatic`.

**What time is it?** During [the nightly refresh](../operations.md#what-runs-when), which is from
19:25 to 20:48 UTC by default, do only the first step, and wait with the others until it has ended.
At any other time, begin at once.

1. If visitors see something wrong, [show the maintenance
   page](open-to-visitors.md#shut-visitors-out-at-once) now. This needs no lease.
2. On the host, open `tmux`, go to your own checkout, and set the [names in the
    commands](../operations.md#names-in-the-commands). [Take the site
    lease](#show-the-maintenance-page). If the site has a refresh, stop its timers, because an older
    version could bring back a catalog that you have rejected:

    ```sh
    for name in refresh visibility find-facts; do
      as_refresh systemctl --user disable --now "depositarai-k3s-$name.timer"
    done
    as_refresh systemctl --user stop depositarai-k3s-find-facts.service
    as_refresh systemctl --user is-active depositarai-k3s-{refresh,visibility,find-facts}.service
    ```

    An older site has no `find-facts`, so errors about it don't matter. Repeat the last command until
    it prints `inactive` or `failed` three times. `activating` means that one of them still works.

3. Find the version before. This prints a line for each version, with the time at which it came and
    its commit:

    ```sh
    git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
    helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
      jq -r '.[] | "\(.revision) \(.status) \(.updated)"' |
      while read -r revision state updated; do
        commit=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" \
          --revision "$revision" --output json </dev/null | jq -r '.sourceRevision // empty')
        echo "$revision $state $updated ${commit:-unknown}"
      done
    ```

    The version that runs is `deployed`. From there, go up to the first line that says `superseded`
    and has another commit. This is the version before. If a line on the way ends with `unknown`, Helm
    couldn't read it, so type the command again before you choose. Keep the commit:

    ```sh
    GOOD_COMMIT=    # the commit at the end of that line
    ```

    Two lines with the same commit differ in a setting, or only in `refresh.slot`, the catalog. If the
    site was still good with the earlier one, compare what `helm get values "$HELM_RELEASE" --namespace
    "$SITE_NAMESPACE" --revision` shows for both numbers. If a setting is different, stop here and
    [change it back](#change-a-setting).

4. **Choose the catalog.** Each catalog has a recipe, the number of the program that built it. An
    older version may not understand a catalog with a higher number. This prints the recipe of both
    versions, at the end of each line:

    ```sh
    git grep '^RECIPE_VERSION' "${GOOD_COMMIT:?}" "$COMMIT" -- src/depositarai/catalog/build/identity.py
    ```

    - The numbers are the same, or no night since the release has ended with `refreshed`: keep the
      serving catalog. [`site`](../operations.md) shows its day.
    - The numbers differ, and a night has ended with `refreshed` since: [restore the previous
      catalog](recovery.md#restore-the-previous-catalog) now, while the new program still runs. Go on
      only after `restored` or `already_restored`, and open the site only after `checked`. If that
      copy is gone, stop. Use a version that can
      read the serving catalog, or [rebuild](recovery.md#rebuild-from-empty-storage).
    - The catalog is wrong too: after such a night, restore the previous one in the same way. Before
      it, go back with the wrong one, and refresh it with the corrected version.

5. Take this commit instead of the newest `main`:

    ```sh
    git switch --detach "${GOOD_COMMIT:?}" && COMMIT=$GOOD_COMMIT && echo "Going back to $COMMIT"
    ```

    **Go on only if** the last line is `Going back to` and this commit. Otherwise, you would release
    what is checked out now, perhaps the bad version.

6. [See what would change](#see-what-would-change), [release](#release) and [take the page
   off](#take-the-page-off), and give back the lease. Without a refresh, use [the
   script](#without-a-refresh) in place of `make release`. Don't take the lease a second time: this
   shell has it. If you changed the [machine in
   front](machine-in-front.md#change-the-settings-of-the-machine-in-front) after the release, put
   its `nginx.conf.before` back and load it. Leave out [Finish](#finish), because the timers stay
   off until there is a corrected version. Meanwhile, [take out a dataset
   yourself](withdraw-a-dataset.md) if you hear that it is no longer public.
7. When there is a corrected version, release it with all steps. [Finish](#finish) turns the timer of
   the refresh on. The one of the hourly check needs a command of its own:

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
    ```

    If AI looked for missing entries before, do the same with `depositarai-k3s-find-facts.timer`.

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

Before upgrading, [check for retired settings](#retired-settings).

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
| `sessions-settings`: the Redis of the open conversations | `session-redis` | New searches fail for a moment. |
| `office-origin-settings`: the listener for the machine in front | `office-origin` | The site doesn't answer for a moment. |

For a [model key](models.md#replace-the-key-of-a-model-service), use `install`.
If you change a ConfigMap or Secret that you made yourself, the next release restarts `public-edge`
and `office-origin` if they read it. The switch in `inputs.entryMode` works without a restart.

You can delete old ConfigMaps of the entry when no revision in `helm history` needs them.

## Retired settings

Delete these settings from your file before you update.

| Setting | What to do |
| --- | --- |
| `cutover.enabled`, `cutover.gpuEnabled`, `cutover.redisEnabled` | Delete the switches. They have no effect. |
| `storage.className`, `route.enabled` | Delete both settings. |
| `refresh.root` | Delete the chart setting. Install supplies the folder. For a release by hand, keep `REFRESH_ROOT` in the [commands](../operations.md#names-in-the-commands). |
| `refresh.capacityReader`, `eligibility.writer`, `notice.writer` | Set [`refresh.user`](nightly-refresh.md#rights-in-the-cluster) to the Kubernetes user of the nightly refresh. This account reads capacity and writes withdrawals. |

<!-- Remove after 2027-03-31: the release no longer reads these settings. -->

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

Before going back, [check the deletion contact](recovery.md#check-the-deletion-contact).

<!-- Remove after 2027-03-31: every site that needs this step has done it. -->

## Once: confirm that old logs are deleted

This is only for a site with a public entry. [See that the timer for the old logs
works](visitor-data.md#see-that-it-is-deleted), and add `--set logCleanupConfirmed=true` to the next
release, as in [Change a setting](#change-a-setting). The chart refuses the release without it.

<!-- Remove after 2027-03-31: every site that needs this step has done it. -->

## Tell visitors about the work

A notice at the top of the website can announce the work. It appears within about a minute, and goes
away by itself at the end. `kubeconfig` is the file of the [user of the nightly
refresh](nightly-refresh.md#rights-in-the-cluster), who may change the notice. This one is for
half an hour tomorrow evening in Taiwan:

```sh
day=$(TZ=Asia/Taipei date -d tomorrow +%F)
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" --namespace "$SITE_NAMESPACE" \
  set --start "${day}T21:30:00+08:00" --end "${day}T22:00:00+08:00" \
  --kind scheduled --text "系統更新期間將暫停搜尋。"
```

`--kind degraded` says that the service is reduced. The end may be 30 days away, and the text may
have 120 characters. To see or remove the notice, write `show` or `clear` in place of `set` and its
options. A notice doesn't stop any search. Only the [maintenance page](#show-the-maintenance-page)
does.

A restart keeps the deadline of a search in Redis, including extensions. Searches in
memory end. If a release changes the saved format, visitors may need to start again.

## When the image of a model changes

Release the image together with other changes only if you have compared it with the old one
beforehand, as below, and can set it back alone. Otherwise, release it on its own, so that you know
the cause if something changes. Before the release, search for three things that you know, and note
the first five datasets of each. After the release, search for the same again.

**Look:** the same datasets should come first, in the same order. If they don't, [go
back](#go-back). We compare each new image with the old one more closely before we recommend it.
[Compare a new model image](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#compare-a-new-model-image)
shows how.

For the comparison, ask the model itself through `kubectl port-forward`. Keep the weights,
requests and settings fixed. Record the same cases after each fresh start.

- **A language model:** start it three times per image. Before the cases, send a different prompt
  on each start. Use the same three prompts on both images. Set the temperature to 0 and fix the seed.
- **The reranker:** start it twice per image.

| Model | What to check before accepting the image |
| --- | --- |
| Subject check | Each new start gives each question one of the JSON answers from before. |
| Answer model | Each new start gives each question the choices and citations of an earlier answer. Free sentences may use other words. Check that each citation supports its sentence. Neither refusals nor unreadable replies may increase. |
| Reranker | Keep the order, the shown datasets and their relevance. Each score may differ by at most 0.001. |
| Embedding | Each number may differ by at most 0.00001. This compares invented texts and doesn't search your catalog, so also repeat the three searches from above. |

Use [`model_swap`](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#compare-a-new-model-image)
to compare the recordings. It counts reworded replies in `wording_changed`, and first replies of the
planner that nobody could read in `unreadable_before` and `unreadable_after`.
If it returns 2, correct the recordings and compare again. After 0 too, check the refusals and the
citations as the table says, because the command doesn't judge them.

**If the command returns 1, [go back](#go-back) unless the release notes name the change.**
Then continue only if every case is `same` or `new_differs`. Go back for `failed` or `old_differs`.
The exception covers only the change in the notes, and rankings may change only within the limits
that the notes give. Go back if any other check above fails.

### After a change of the embedding image

The search compares the vectors of a question with those of the index. Both must come from the same
program. So the file `compared-embedding-digest` in the refresh root names the image that made the
vectors of the index. If another image runs, [Finish](#finish) refuses to turn on the timer, and a
refresh pauses.

So compare the vectors that both images give for the same invented texts. The program asks them as
the search and the nightly refresh do, one at a time and several at once. It needs the packages of
[Compare a new model
image](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#compare-a-new-model-image)
in the folder `tools`, and a folder `private` that only you can open (mode 0700). Run it on the
machine of the site, and use the same commit for all three commands. While it records, a search may
wait for one of its requests.

1. **Before the release,** forward the port of the embedding in one terminal:

    ```sh
    kubectl -n "$SITE_NAMESPACE" port-forward deployment/filtered-embedding 11434
    ```

    In another one, record the vectors together with the digest of the image:

    ```sh
    image=$(kubectl -n "$SITE_NAMESPACE" get deployment filtered-embedding \
      -o jsonpath='{.spec.template.spec.containers[0].image}')
    PYTHONPATH=src "$tools/release/bin/python" -m depositarai.operations.evaluation.vectors \
      record --address http://127.0.0.1:11434 --image-digest "${image##*@}" "$private/old.json"
    ```

2. **After the release,** forward the port again, because the Pod is a new one. Run both commands
   once more, with `new.json` in place of `old.json`. Then compare:

    ```sh
    PYTHONPATH=src "$tools/release/bin/python" -m depositarai.operations.evaluation.vectors \
      compare "$private/old.json" "$private/new.json" "$private/result.json"
    ```

    **Go on only if** it says `The vectors are the same`, and `version` under `new` is the version of
    Ollama that you expect. No number may differ by more than 0.00001. If they do, the program names
    the text and leaves no `result.json`, not even an earlier one. [Go back](#go-back) then, or [make
    the catalog anew](update-the-site.md#make-the-catalog-anew) with the new image.

3. Give the result to the command of [Finish](#finish). It accepts only a passed comparison of these
   two images with the model of the refresh. It notes the new image, and then turns on the timer:

    ```sh
    COMPARISON_RESULT=$(mktemp /var/tmp/embedding-comparison.XXXXXX) &&
      install -m 0644 "$private/result.json" "$COMPARISON_RESULT" &&
      as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units \
        "$COMPARISON_RESULT"
    ```

Going back needs no comparison. Leave out [Finish](#finish) there, but keep `result.json`. If you
have accepted the new image already, the next Finish with the old one asks for this file.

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
- k3s keeps the images in `/var/lib/rancher/k3s/agent/containerd`, and the release and `depositarai
  install` measure the disk of this folder. Only root may enter it, so for you `install` measures the
  folder above. If the images have a disk of their own, `install` stops until you [let your account
  pass](recovery.md#the-disk-with-the-images). If they are somewhere else, `export K3S_IMAGE_STORE`
  with a folder on the right disk before each of these commands and `depositarai site`, and set it in
  `heartbeat-disk.env`. The disk must be less than 80% full. All images together have about 12 GB,
  and if one of them is missing on the node, there must be room for all of them below these 80%.
- If the registry answers 403, the package isn't public or doesn't exist yet.
- The release checks no signature for `images.frontMachineListener`, because it comes from your values.
  Check this digest yourself when you set it.

<a id="without-a-refresh"></a>

**On a host without a refresh,** the refresh root is empty, and the release runs as you. Export
`K3S_IMAGE_STORE`, and a `KUBECONFIG` that can read nodes and Secrets, list all Pods, and create and
delete Pods in the namespace of the site. `make` drops an empty argument, so run the script itself.
To [see what would change](#see-what-would-change), write `--pull-only` in front of
`"$HELM_RELEASE"`. [`install`](install.md) does all of this for you. `SITE_VALUES` is a file with the
settings that you change:

```sh
RELEASE_TOOLS=    # the absolute path of a directory for the tools
bash scripts/operations/k3s-release-tools.sh "$RELEASE_TOOLS"
export PATH="$RELEASE_TOOLS/tools/bin:$PATH"
bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" -f "$SITE_VALUES"
```
