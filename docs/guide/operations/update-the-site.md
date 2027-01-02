# Update, change or remove the site

This page is for a site that the command [`install`](install.md) made. Before you use the commands
here, [set the names](install.md#set-the-names). If other people use your site, also do [what comes
before each change](../operations.md#before-you-change-the-site).

## Change a setting

Change `~/my-site/site.yaml`. What comes next depends on the setting:

- **`address`, `filter`, `types` or `fields` below `site`**: [make the catalog
  anew](#make-the-catalog-anew).
- **`storage`**: leave it as it is. The folder and the sizes can't change later, and the sizes don't
  limit the disk.
- **`identity.embeddingManifest`**, the model that compares the meaning: [exchange the
  model](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/models/README.md#use-r07-instead).
- **Everything else**, such as `name`, `country` and `timezone` below `site`, the title below `page`
  or a language model: [start `install` again](install.md#start-the-installation). It keeps the
  catalog, and the site may stop answering for a minute. If a service is to read the questions for
  the first time, [close the site first](models.md#before-a-service-gets-the-questions).

## See which release runs

[`site`](../operations.md) prints the commit that the site runs. This prints the name of its release,
such as `v0.1.0`, or nothing if the site runs a version between two releases:

```sh
cd ~/depositarAI &&
git fetch --tags origin &&
commit=$(python3 scripts/depositarai.py site --json | jq -er .commit) &&
git tag --points-at "$commit" --list 'v*'
```

## Keep what runs now

Do this before each new version, and before you change a setting. It copies your settings and notes
the commit that the site runs, so that you can [go back](#go-back-to-the-version-before):

```sh
cd ~/depositarAI &&
  commit=$(python3 scripts/depositarai.py site --json | jq -er .commit) &&
  test "$commit" = "$(git rev-parse HEAD)" &&
  backup=$(mktemp -d "$HOME/my-site-before.XXXXXXXX") &&
  cp -a ~/my-site "$backup/site" &&
  echo "$commit" > "$backup/commit" &&
  echo "$backup"
```

The last line prints the new folder. **If it prints none,** your checkout isn't the version that the
site runs. Type `git switch --detach "$commit"`, and start again.

If your settings are still in `~/my-site.yaml`, first make the folder `~/my-site`, and move the file
there as `site.yaml`, together with the files that it names.

## Get a new version

Only the newest release gets security fixes. First [keep what runs now](#keep-what-runs-now). Then
read the [notes of the releases](https://github.com/ThreeMonth03/depositarAI/releases) since your
version, and [check for retired settings](release.md#retired-settings).

**A site older than January 2, 2027 needs a version in between.** First update it to exactly the
commit `0cbd765ef500d10e00c136ec99a535800c1e643a`: put this in place of
`"${version:-refs/remotes/origin/main}"` in the commands below. Then
[finish that release](release.md#finish), because this writes the services of the timers again, with
the commands that newer versions know. If you have the monitoring, update it to this commit, too:
an older one loses an alarm about the models without a message. After that, go on with the newest
version.

These commands take the newest release, or `main` until there is a first one, and install it:

```sh
cd ~/depositarAI &&
git fetch --tags origin &&
version=$(git for-each-ref --sort=-version:refname \
  --format='%(refname)' refs/tags |
  sed -nE '/^refs\/tags\/v[0-9]+\.[0-9]+\.[0-9]+$/p' | sed -n '1p') &&
git switch --detach "${version:-refs/remotes/origin/main}" &&
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools &&
python3 scripts/depositarai.py install --check ~/my-site &&
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

**The site can stop answering for some minutes,** because a new version may restart every program,
and the language models take the longest to load. If `install` stops, start it again, or the next
night has no refresh. The commands also bring [the right Helm](../operations.md#the-version-of-helm).

**A version with another image of the embedding needs a new catalog.** If the refresh is on,
`install --check` warns you. Then `install` ends with `the timers of the refresh don't start`, and
it doesn't help to start it again. The site runs, but the nightly refresh and the hourly check for
withdrawn datasets stay off until you [make the catalog anew](#make-the-catalog-anew).

If visitors use your site, then [write down the settings](visitor-data.md#what-was-in-force). If a
[machine in front](machine-in-front.md) leads to it, `install` doesn't change that machine. [Make its
settings again](machine-in-front.md#change-the-settings-of-the-machine-in-front), and look at what is
different.

If you have the monitoring, update [the small one](monitoring.md#update-it) or [the full
one](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#change-a-setting)
too. Until then, its alarms can miss a number that the new version calls by another name. If more
alarms are on afterwards, each of them needs [its check](alarms-by-e-mail.md#set-it-up) for the e-mails.

The timer that deletes old logs covers only the namespace of your site. [Limit the
logs](open-to-visitors.md#limit-the-logs-of-the-machine) shows how you add the monitoring, and
Traefik if your cluster has it.

### After the first refresh

The new version still searches the old catalog. The next refresh makes a new one, so [look at its
result](nightly-refresh.md#see-whether-it-worked) before you rely on something new. If the refresh
has never been on, there is nothing to wait for: `install` itself has made the catalog anew if the
new version needs that. Some versions change many datasets at once, and then the refresh can stop
and keep the old catalog:

- With `refresh_recipe_changed`, [check both catalogs before you approve deleting the
  previous one](nightly-refresh.md#it-has-paused).
- With `refresh_changed_limit`, [compare the number and accept
  it](nightly-refresh.md#after-a-version-that-fills-a-new-field).
- With `catalog_datasets_to_embed_limit`, more than 50 datasets and more than 5% of all need new
  vectors, which is too much for one night. [Make the catalog anew](#make-the-catalog-anew).

## Go back to the version before

[Set the names](install.md#set-the-names). Helm knows which version ran before. This prints the
number, state, time and commit of each:

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r '.[] | "\(.revision) \(.status) \(.updated)"' |
  while read -r revision state updated; do
    commit=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" \
      --revision "$revision" --output json </dev/null | jq -r '.sourceRevision // empty')
    echo "$revision $state $updated ${commit:-unknown}"
  done
```

The version that runs is `deployed`. From there, go up to the first line that says `superseded` and
has another commit. This is the commit from before. If a line on the way ends with `unknown`, Helm
couldn't read it, so type the command again before you choose. Now find the copy that you made
[before the new version](#keep-what-runs-now). This shows the time and the commit of each copy, the
newest first:

```sh
for copy in $(ls -t ~/my-site-before.*/commit); do
  echo "$(date -ur "$copy" '+%F %R') $copy $(cat "$copy")"
done
```

`backup` is the newest folder with the commit from before. If there is none, [take the settings from
Helm](#no-copy-of-the-settings). If Helm knows no earlier version, because a [certificate had
ended](#renew-the-certificates), take the newest folder with another commit than the version that
runs, and check that the site was still good at that time:

```sh
backup=     # the folder, without /commit
running=    # the commit of the line with "deployed"
```

1. [Take the site lease and show the maintenance page](release.md#show-the-maintenance-page).
   Without a machine in front, [stop the way in](../operations.md#on-a-site-from-install)
   instead of showing the page.
2. Stop the timers, because an older version could bring back a catalog that you have rejected.
   A site with `refresh: {enabled: false}` has no timers, so skip this step there.

    ```sh
    for name in refresh visibility find-facts; do
      systemctl --user disable --now "depositarai-k3s-$name.timer"
    done
    systemctl --user stop depositarai-k3s-find-facts.service
    systemctl --user is-active depositarai-k3s-{refresh,visibility,find-facts}.service
    ```

    An older site has no `find-facts`, so errors about it don't matter. Repeat the last command until
    it prints `inactive` or `failed` three times. `activating` means that one of them still works.

3. **Choose the catalog while the new program still runs.**

    This prints the recipe of both versions. The old one can read the serving catalog if you see two
    lines with the same number at the end:

    ```sh
    git -C ~/depositarAI grep '^RECIPE_VERSION' "$(cat "${backup:?}/commit")" "${running:?}" \
      -- src/depositarai/catalog/build/identity.py
    ```

    - The refresh has never been on. Go on with step 4, because `install` makes the catalog anew if
      the old version needs that.
    - Only the program is wrong. Keep the serving catalog if the old version can read it.
    - The program and catalog are wrong before the first refresh. The release still uses
      the old catalog. Skip `--use-previous`. If the catalog itself needs rebuilding, use
      the old version and its settings in step 5.
    - A refresh has switched since, and the new catalog is wrong or the old version can't read
      it. [Restore the previous catalog](recovery.md#restore-the-previous-catalog) now. Continue
      only after `restored` or `already_restored`, and open the site only after `checked`. If that
      copy is gone, rebuild in step 5.

4. Copy the settings from before, and set `refresh: {enabled: false}` in the copy, without `start`,
   so that the timers stay off.
   If you have renamed the catalog since, keep the present `site.name` in the copy, because the
   version before compares it with the name of the first copy.
   If the listener stays open, look at the settings of the old version. This shows them in your
   checkout: `git show "$(cat "${backup:?}/commit"):deploy/k3s/chart/values.yaml"`
   Only if the `refresh` section there mentions `withdrawals: manual`, add that line
   under `refresh` in the copy. In both cases, remove withdrawn datasets by hand.

    ```sh
    work=$(mktemp -d "$HOME/my-site-rollback.XXXXXXXX") &&
      cp -a "${backup:?}/site" "$work/site" && nano "$work/site/site.yaml"
    ```

5. Install the version from before. If you need to rebuild, switch to the old commit
   and get its tools as below, then [make the catalog anew](#make-the-catalog-anew)
   using `"$work/site/site.yaml"` in place of the usual file.

    ```sh
    cd ~/depositarAI &&
      git switch --detach "$(cat "${backup:?}/commit")" &&
      bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools &&
      python3 scripts/depositarai.py install "${work:?}/site/site.yaml"
    ```

    If it says `The catalog needs a newer version of the program`, the site still searches the new
    catalog. Switch back to the commit in `running`, restore the previous catalog as in step 3, and
    then repeat this step.

    If `install` calls `country` or `timezone` unknown, the old version doesn't have these settings
    yet. Take both out of the copy, and start `install` again.

**It worked if** the last lines say `Site: reachable (web and web-nginx ready)`, and the search that
was wrong gives good results.
A visitor whose open search has a count may have to start again, because the old version can't read
such a search from the new one.
The old version also leaves out some shared searches when you [read them](../reference/logs.md#read-a-record):
those that the new one recorded without conditions, because the model couldn't read them.
If you changed the [machine in
front](machine-in-front.md#change-the-settings-of-the-machine-in-front) for the new version, put its
`nginx.conf.before` back and load it.
If you showed a maintenance page, [take it off](release.md#take-the-page-off). Otherwise,
open the way in again. Give back the lease with `exec 8<&-`.
Leave the timers off until you have a corrected version. Nothing takes datasets out of the search then that are no
longer public, so [do it yourself](withdraw-a-dataset.md) if you hear of one. When there is a
corrected version, [check the serving catalog](recovery.md#see-what-is-running), and [get
the new version](#get-a-new-version) with your usual settings. That turns the timers on again.

<a id="no-copy-of-the-settings"></a>**If you have no copy of the settings,** Helm still has them.
`helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision` with the number of the
version from before shows them. Make a copy of your folder, and change its `site.yaml` to these
settings. Take only what you know from your own file. For a listener, keep
`images.frontMachineListener`. Leave out the other images and `sourceRevision`. The present logo and
agents stay:

```sh
good_commit=    # the commit from before
backup=$(mktemp -d "$HOME/my-site-before.XXXXXXXX") &&
  echo "${good_commit:?}" >"$backup/commit" &&
  cp -a ~/my-site "$backup/site" && nano "$backup/site/site.yaml"
```

In two cases, the old version doesn't start. Then [make the catalog anew](#make-the-catalog-anew)
with the old version, but give `"$work/site/site.yaml"` to its last command:

- A refresh has already made a catalog that the old version can't read. `install` fails, and the new
  version runs on.
- The new version has brought a newer OpenSearch. The old one can't read the files of the index any
  more, and its Pod never gets ready.

Don't use `helm rollback`. After a [certificate has ended](#renew-the-certificates), `install`
removes the programs and starts them anew, and Helm then knows no earlier version.

## Renew the certificates

**Do this twice a year.** The certificates of Kubernetes and of the parts of the site are valid for
one year. Without valid ones, the search finds nothing. These commands renew all of them, also if
they have already ended. The site doesn't answer for some minutes. If the certificate of the index has
ended and the refresh has already worked here, [replace that
one](certificates.md#replace-an-ended-certificate-of-the-index) first.

```sh
sudo systemctl stop k3s &&
sudo "$(command -v k3s)" certificate rotate &&
sudo systemctl start k3s &&
sudo install -m 0600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/config &&
cd ~/depositarAI &&
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

If the second command fails, k3s is still off. Start it with the third one, and read the message. The
[listener and the public address](machine-in-front.md#renew-the-certificates) have certificates of
their own.

## Make the catalog anew

You need this after a change to `site.address`, `site.filter`, `site.types`
or `site.fields`, if the index is damaged, or if
[the refresh asks for it](nightly-refresh.md#when-the-index-must-be-built-again). These commands
stop the refresh, remove the programs, erase the index and the catalogs in `$REFRESH_ROOT`, copy the
metadata, and compute all vectors again. Nobody can search until they have ended.

If the index gets a new disk of its own, first mount this at `$REFRESH_ROOT/index`, give the folder
to your account, and see with `findmnt --target "$REFRESH_ROOT/index"` that it is on the new disk.

Nothing brings the erased files back. So [set the names](install.md#set-the-names), and [see that
they are right](#see-that-the-names-are-right). Then run:

```sh
systemctl --user stop 'depositarai-k3s-*' &&
helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --ignore-not-found &&
kubectl --namespace "$SITE_NAMESPACE" delete deployments,pods --all &&
sudo rm -rf "${REFRESH_ROOT:?}"/{index/*,catalog/*,cache,catalog.json,refresh.json} &&
cd ~/depositarAI &&
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

If only `install` fails, repair the cause and start it alone again. After any other failure, run all
of them again.

The list of the datasets that you have [taken out by hand](withdraw-a-dataset.md) is
kept, so these stay out. The commands also work after a first `install` that you have stopped. They
leave out what isn't there yet.

## Remove the site

This deletes the site for good, also the passwords and the catalog. [Set the
names](install.md#set-the-names) of the site that you want to remove.

### See that the names are right

```sh
kubectl get namespace --selector "depositarai-folder=$(cat "${REFRESH_ROOT:?}/mark")"
```

**Go on only if** it shows the namespace that you have set. Otherwise the folder belongs to
another site.

### Delete everything

If another disk is mounted at the folder `models`, unmount it first, or you lose the models on it.

```sh
systemctl --user stop 'depositarai-k3s-*' &&
rm -f ~/.config/systemd/user/{,timers.target.wants/}depositarai-k3s-* &&
systemctl --user daemon-reload &&
kubectl delete namespace --ignore-not-found "${SITE_NAMESPACE:?}" &&
kubectl delete persistentvolume --ignore-not-found \
  "$SITE_NAMESPACE"-{models,catalog,cache,dictionary,index,sessions,quota} &&
sudo rm -r "${REFRESH_ROOT:?}" &&
rm -f ~/model-key.txt
```

To remove Kubernetes too, run `k3s-uninstall.sh`.

**A site from `make release`** has no `mark`. There, turn off all timers as the account of the
refresh, uninstall the release with `helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"`,
and [delete each claim, volume and folder](visitor-data.md#take-a-part-away-for-good).

### What stays

We have never removed a whole public site, so go through this list yourself:

- **The machine in front:** stop its container, its [tunnel](tunnel.md) and its check. Delete its
  folders, because they hold private keys.
- **The monitoring:** uninstall it, and [delete its data](visitor-data.md#take-a-part-away-for-good).
- **The [deletion](visitor-data.md#set-up-the-deletion) of logs and shared searches:** leave its
  timers on until both are gone.
- **Other services:** revoke the keys of the models, and delete the checks at Healthchecks.
- **Your backups:** they hold keys too. Keep the log of [what was in
  force](visitor-data.md#what-was-in-force) as long as somebody can ask about their data.
