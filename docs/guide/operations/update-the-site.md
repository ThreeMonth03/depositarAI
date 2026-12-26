# Update, change or remove the site

This page is for a site that the command [`install`](install.md) made. Before you use the commands
here, [set the names](install.md#set-the-names).

## Change a setting

Change `~/my-site/site.yaml`. For a change under `site`, [make the catalog anew](#make-the-catalog-anew).
For other changes, [start install again](install.md#start-the-installation). The site keeps its
catalog and may stop answering for a minute.

## See which release runs

Read the commit from Helm and look for its tag. If only the commit appears,
the site runs a version without a release tag.

```sh
cd ~/depositarAI
git fetch --tags origin
commit=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" \
  --output json | jq -er .sourceRevision)
echo "$commit"
git tag --points-at "$commit" --list 'v*'
```

## Keep what runs now

Before each new version, save the settings and the commit together. If you still use
`~/my-site.yaml`, first create `~/my-site` and move the file there as `site.yaml`. Move any files
that it names by relative paths with it, keeping the same layout.

```sh
backup=$(mktemp -d "$HOME/my-site-before.XXXXXXXX") &&
  cp -a ~/my-site "$backup/site" &&
  git -C ~/depositarAI rev-parse HEAD > "$backup/commit" &&
  printf '%s\n' "$backup"
```

Keep the printed folder name. Each run creates a fresh folder.

## Get a new version

Only the newest release gets security fixes.
[Keep what runs now](#keep-what-runs-now) and change `~/my-site/site.yaml`
if needed. Take the newest release by version number, or `main` until the
first release:

```sh
cd ~/depositarAI
git fetch --tags origin
version=$(git for-each-ref --sort=-version:refname \
  --format='%(refname)' refs/tags |
  sed -nE '/^refs\/tags\/v[0-9]+\.[0-9]+\.[0-9]+$/p' | sed -n '1p')
git switch --detach "${version:-refs/remotes/origin/main}"
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

### After the first refresh

If the catalog recipe changed, the refresh reads all metadata again. It can
reuse vectors for unchanged titles and text, but may need hours to compute
new ones. Check the [result](nightly-refresh.md#see-whether-it-worked) before
you rely on new fields.

If the refresh stops at the
[limit for changed datasets](nightly-refresh.md#after-a-version-that-fills-a-new-field),
review the changes before you accept them. If more than 50 datasets and more
than 5% need new vectors, [make the catalog anew](#make-the-catalog-anew).
Until a new catalog is ready, searches use the old one.

## Go back to the version before

First read [what to save and check before you go back](release.md#before-you-go-back).

If the new version doesn't work, install the one that ran before, with its settings. If your site is
open to visitors, first [show the maintenance page](release.md#show-the-maintenance-page).
Set `backup` to the folder printed before this upgrade. Stop both timers and wait for both services
to finish. An older version can serve a rejected catalog again.

```sh
systemctl --user disable --now depositarai-k3s-{refresh,visibility}.timer
systemctl --user is-active depositarai-k3s-{refresh,visibility}.service
```

When both have stopped, make a working copy. In its `site.yaml`, set `refresh: {enabled: false}`
before you run `install`. Otherwise it starts the timers again.

```sh
work=$(mktemp -d "$HOME/my-site-rollback.XXXXXXXX") &&
  cp -a "${backup:?}/site" "$work/site"
```

```sh
cd ~/depositarAI &&
  git switch --detach "$(cat "${backup:?}/commit")" &&
  bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools &&
  python3 scripts/depositarai.py install "${work:?}/site/site.yaml"
```

**It worked if** its last lines are those of [the first
installation](install.md#start-the-installation), and a search gives results. Keep both timers off
until you have a corrected version. Check the source and compare `active` in `refresh.json` with
[the serving slot](recovery.md#see-what-is-running). If the serving catalog was rejected,
[restore the previous one](recovery.md#leave-a-wrong-catalog) before enabling the refresh.

**If the backup is missing,** this prints one line for each version that Helm still knows:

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
has another commit. Use that commit and the settings from that revision. `helm get values` with
`--revision` and the number at the start of the line shows those settings.

In two cases, the old version doesn't start. Then [make the catalog anew](#make-the-catalog-anew)
with the old version, and write `"$work/site/site.yaml"` in its last command:

- A refresh has already made a catalog that the old version can't read. `install` fails, and the new
  version runs on.
- The new version has brought a newer OpenSearch. The old one can't read the files of the index any
  more, and its Pod never gets ready.

Don't use `helm rollback`. After a [certificate has ended](#renew-the-certificates), `install`
removes the programs and starts them anew, and Helm then knows no earlier version.

## Renew the certificates

**Do this twice a year.** The certificates of Kubernetes and of the parts of the site are valid for
one year. Without valid ones, the search finds nothing. These commands renew all of them, also if
they have already ended. The site doesn't answer for some minutes.

```sh
sudo systemctl stop k3s
sudo k3s certificate rotate
sudo systemctl start k3s
sudo install -m 0600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/config
cd ~/depositarAI
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

## Make the catalog anew

You need this after a change under `site`, if the index is damaged, and if
[the refresh asks for it](nightly-refresh.md#when-the-index-must-be-built-again). These commands
stop the refresh, remove the programs and the index, copy the metadata, and compute all vectors
again. Nobody can search until they have ended. [Set the names](install.md#set-the-names) first:

```sh
systemctl --user stop 'depositarai-k3s-*'
helm uninstall "$HELM_RELEASE" --namespace "$SITE_NAMESPACE"
kubectl --namespace "$SITE_NAMESPACE" delete deployments,pods --all
sudo rm -rf "${REFRESH_ROOT:?}"/{index/*,cache,catalog.json,refresh.json}
cd ~/depositarAI
python3 scripts/depositarai.py install ~/my-site/site.yaml
```

The list of the datasets that you have [taken out by hand](withdraw-a-dataset.md) is
kept, so these stay out.

## Remove the site

This deletes everything for good, also the passwords and the catalog. [Set the
names](install.md#set-the-names) of the site that you want to remove.

### See that the names are right

```sh
kubectl get namespace --selector "depositarai-folder=$(cat "$REFRESH_ROOT/mark")"
```

**Go on only if** it shows the namespace that you have set. Otherwise the folder belongs to
another site.

### Delete everything

If another disk is mounted at the folder `models`, unmount it first, or you lose the models on it.

```sh
systemctl --user stop 'depositarai-k3s-*'
rm -f ~/.config/systemd/user/{,timers.target.wants/}depositarai-k3s-*
systemctl --user daemon-reload
kubectl delete namespace "$SITE_NAMESPACE"
kubectl delete persistentvolume --ignore-not-found \
  "$SITE_NAMESPACE"-{models,catalog,cache,dictionary,index,sessions,quota}
sudo rm -r "$REFRESH_ROOT"
rm -f ~/model-key.txt
```

To remove Kubernetes too, run `k3s-uninstall.sh`.
