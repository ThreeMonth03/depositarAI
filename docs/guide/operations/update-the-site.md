# Update, change or remove the site

This page is for a site that the command [`install`](install.md) made. Before you use the commands
here, [set the names](install.md#set-the-names). If other people use your site, also do [what comes
before each change](../operations.md#before-you-change-the-site).

## Change a setting

Change `~/my-site/site.yaml`. What comes next depends on the setting:

- **Your catalog**, which is everything below the key `site`, such as the address or the name of a
  field: [make the catalog anew](#make-the-catalog-anew).
- **Everything else**, such as the title below `page` or a language model: [start `install`
  again](install.md#start-the-installation). It keeps the catalog, and the site may stop answering
  for a minute.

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
the commit, so that you can [go back](#go-back-to-the-version-before). **Stop if** `git rev-parse
HEAD` isn't the commit that the site runs:

```sh
backup=$(mktemp -d "$HOME/my-site-before.XXXXXXXX") &&
  cp -a ~/my-site "$backup/site" &&
  git -C ~/depositarAI rev-parse HEAD > "$backup/commit" &&
  printf '%s\n' "$backup"
```

Write down the folder that it prints. If your settings are still in `~/my-site.yaml`, first make the
folder `~/my-site`, and move the file there as `site.yaml`, together with the files that it names.

## Get a new version

Only the newest release gets security fixes. First [keep what runs now](#keep-what-runs-now). Then
this takes the newest release, or `main` until there is a first one, and installs it:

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

If visitors use your site, then [write down the settings](visitor-data.md#what-was-in-force).

If you already get alarms by e-mail, [replace the two old checks](alarms-by-e-mail.md#set-it-up),
keep the existing Secret and go straight from step 2 to the monitoring upgrade in step 5.
If you used `imageFilesystem`, delete only the old probe's claim, retained volume and empty
folder by hand after the upgrade.

The [log timer](open-to-visitors.md#limit-the-logs-of-the-machine) covers only your site's
namespace. To include monitoring in `metrics` and the Traefik ingress in `kube-system`, replace
the `-path` test in `depositarai-k3s-expiry.service` with this group before installing it.
Use your own namespace and Pod names.

```text
( -path "/var/log/pods/depositarai_*/*/*" \
  -o -path "/var/log/pods/metrics_*/*/*" \
  -o -path "/var/log/pods/kube-system_traefik-*/*/*" )
```

### After the first refresh

The new version still searches the old catalog. The next refresh makes a new one, so [look at its
result](nightly-refresh.md#see-whether-it-worked) before you rely on something new. Some versions
change many datasets at once, and then the refresh can stop and keep the old catalog:

- With `refresh_recipe_changed`, [check both catalogs before you approve deleting the
  previous one](nightly-refresh.md#it-has-paused).
- With `refresh_changed_limit`, [compare the number and accept
  it](nightly-refresh.md#after-a-version-that-fills-a-new-field).
- With `catalog_datasets_to_embed_limit`, more than 50 datasets and more than 5% of all need new
  vectors, which is too much for one night. [Make the catalog anew](#make-the-catalog-anew).

## Go back to the version before

First [check what to save](release.md#before-you-go-back). Use the settings of the
version you want back. Follow steps 1 and 2, then choose the catalog in step 3.

1. [Take the site lease and show the maintenance page](release.md#show-the-maintenance-page).
   Without a machine in front, [stop the way in](../operations.md#on-a-site-from-install)
   instead of showing the page.
2. Stop both timers, because an older version could bring back a catalog that you have rejected.
   A site with `refresh: {enabled: false}` has no timers, so skip this step there.

    ```sh
    systemctl --user disable --now depositarai-k3s-{refresh,visibility}.timer
    systemctl --user is-active depositarai-k3s-{refresh,visibility}.service
    ```

    Repeat the second command until it prints `inactive` or `failed` twice. `activating` means that
    one of them still works.

3. **Choose the catalog while the new program still runs.**

    - Only the program is wrong. Keep the serving catalog if the old version can read it.
    - The program and catalog are wrong before the first refresh. The release still uses
      the old catalog. Skip `--use-previous`. If the catalog itself needs rebuilding, use
      the old version and its settings in step 5.
    - A refresh has switched to a newer recipe. If you need the old recipe, [restore the
      previous catalog](recovery.md#restore-the-previous-catalog) now. Continue only after
      `restored` or `already_restored`. If that copy is gone, rebuild in step 5.

4. Set `backup` to the folder you wrote down before the upgrade. Copy the settings and
   set `refresh: {enabled: false}` in the copy so the timers stay off.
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

**It worked if** the last lines say `Site: reachable (web and web-nginx ready)`, and a search gives
results.
If you showed a maintenance page, [take it off](release.md#take-the-page-off). Otherwise,
open the way in again. Give back the lease with `exec 8<&-`.
Leave both timers off until you have a corrected version. Nothing takes datasets out of the search then that are no
longer public, so [do it yourself](withdraw-a-dataset.md) if you hear of one. When there is a
corrected version, [check the serving catalog](recovery.md#see-what-is-running), and [get
the new version](#get-a-new-version) with your usual settings. That turns the timers on again.

**If you have no copy of the settings,** Helm still knows the last versions. This prints one line for
each:

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r '.[] | "\(.revision) \(.status) \(.updated)"' |
  while read -r revision state; do
    commit=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" \
      --revision "$revision" --output json </dev/null | jq -r .sourceRevision)
    echo "$revision $state $commit"
  done
```

The version that runs is `deployed`. From there, go up to the first line that says `superseded` and
has another commit. This is the commit from before, and the number at its start is the revision.
`helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision` with this number shows
the settings of that time. Copy only what you know from your own file into a new `site.yaml`.
For a listener, keep `images.frontMachineListener`. Leave out the other images and
`sourceRevision`. Take the present logo and agents.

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
sudo k3s certificate rotate &&
sudo systemctl start k3s &&
sudo install -m 0600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/config &&
cd ~/depositarAI &&
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

If the second command fails, k3s is still off. Start it with the third one, and read the message. The
[listener and the public address](machine-in-front.md#renew-the-certificates) have certificates of
their own.

## Make the catalog anew

You need this after a change under `site`, if the index is damaged, and if
[the refresh asks for it](nightly-refresh.md#when-the-index-must-be-built-again). These commands
stop the refresh, remove the programs and the index, copy the metadata, and compute all vectors
again. Nobody can search until they have ended. [Set the names](install.md#set-the-names) first:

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
kept, so these stay out.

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

The monitoring, the machine in front, your backups and the keys at other services stay. [Take them
away too](visitor-data.md#take-a-part-away-for-good), and revoke the keys.

To remove Kubernetes too, run `k3s-uninstall.sh`.
