# 更新、變更或移除網站

退回舊版的步驟請見下方中文段落。其他說明暫以英文提供。

This page is for a site that the command [`install`](install.md) made. Before you use the commands
here, [set the names](install.md#set-the-names).

## Change a setting

Change `~/my-site/site.yaml`. If you changed something under `site`, [make the catalog
anew](#make-the-catalog-anew). For everything else, [start `install`
again](install.md#start-the-installation). It keeps the catalog, and the site may stop answering for
a minute.

## See which release runs

[`site`](../operations.md) prints the commit that the site runs. This prints the name of its release,
such as `v0.1.0`, or nothing if the site runs a version between two releases:

```sh
cd ~/depositarAI
git fetch --tags origin
commit=$(python3 scripts/depositarai.py site --json | jq -er .commit)
git tag --points-at "$commit" --list 'v*'
```

## Keep what runs now

Do this before each new version. It copies your settings and notes the commit, so that you can [go
back](#go-back-to-the-version-before). **Stop if** `git rev-parse HEAD` isn't the commit that the site
runs:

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
cd ~/depositarAI
git fetch --tags origin
version=$(git for-each-ref --sort=-version:refname \
  --format='%(refname)' refs/tags |
  sed -nE '/^refs\/tags\/v[0-9]+\.[0-9]+\.[0-9]+$/p' | sed -n '1p')
git switch --detach "${version:-refs/remotes/origin/main}"
bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools
python3 scripts/depositarai.py install --check ~/my-site &&
  python3 scripts/depositarai.py install ~/my-site/site.yaml
```

### After the first refresh

The new version still searches the old catalog. The next refresh makes a new one, so [look at its
result](nightly-refresh.md#see-whether-it-worked) before you rely on something new. Some versions
change many datasets at once, and then the refresh can stop and keep the old catalog:

- With `refresh_changed_limit`, [compare the number and accept
  it](nightly-refresh.md#after-a-version-that-fills-a-new-field).
- With `catalog_datasets_to_embed_limit`, more than 50 datasets and more than 5% of all need new
  vectors, which is too much for one night. [Make the catalog anew](#make-the-catalog-anew).

<a id="go-back-to-the-version-before"></a>

## 退回上一版

先[確認要保存的資料](release.zh-TW.md#before-you-go-back)，並準備舊版的設定。完成前兩步後，依第 3 步選擇要使用的資料集目錄。

1. [取得網站的使用權並顯示維護頁](release.zh-TW.md#show-the-maintenance-page)。如果沒有前置機器，請[暫停讓訪客連入](../operations.zh-TW.md#on-a-site-from-install)。
2. 停用兩個排程，以免舊版重新使用你已停用的資料集目錄。

    ```sh
    systemctl --user disable --now depositarai-k3s-{refresh,visibility}.timer
    systemctl --user is-active depositarai-k3s-{refresh,visibility}.service
    ```

    重複執行第二個指令，直到兩行都顯示 `inactive` 或 `failed`。如果顯示 `activating`，代表還有工作在執行。

3. **趁新版程式還在執行時，選擇資料集目錄。**

    - 只有程式有問題。只要舊版能讀取目前的資料集目錄，就繼續使用它。
    - 第一次更新前，程式和資料集目錄都有問題。網站仍在使用原來的資料集目錄，請略過 `--use-previous`。如果需要重新建立資料集目錄，請在第 5 步使用舊版及其設定。
    - 每晚更新已切換到以新方式建立的資料集目錄。如果你需要舊的建置方式，請現在[換回前一份資料集目錄](recovery.zh-TW.md#restore-the-previous-catalog)。看到 `restored` 或 `already_restored` 才能繼續。如果前一份已經無法使用，請在第 5 步重新建立。

4. 將 `backup` 設為升級前記下的資料夾。複製設定，並在副本中設定 `refresh: {enabled: false}`，讓兩個排程維持停用。

    ```sh
    work=$(mktemp -d "$HOME/my-site-rollback.XXXXXXXX") &&
      cp -a "${backup:?}/site" "$work/site" && nano "$work/site/site.yaml"
    ```

5. 安裝上一版。如果需要重新建立資料集目錄，請先依下方指令切換到舊版並取得工具，接著[重新建立資料集目錄](#make-the-catalog-anew)，將最後一個指令的設定檔改為 `"$work/site/site.yaml"`。

    ```sh
    cd ~/depositarAI &&
      git switch --detach "$(cat "${backup:?}/commit")" &&
      bash scripts/operations/k3s-release-tools.sh ~/depositarai-tools &&
      python3 scripts/depositarai.py install "${work:?}/site/site.yaml"
    ```

**最後幾行顯示 `The site runs`，而且搜尋有結果，才算成功。** 如果你顯示了維護頁，請[關閉維護頁](release.zh-TW.md#take-the-page-off)，否則就重新開放連入。用 `exec 8<&-` 釋放網站的鎖。修正版推出前，請讓兩個排程維持停用。這段期間如果有資料集不再公開，請[手動移除](withdraw-a-dataset.md)。有了修正版，請[確認目前的資料集目錄](recovery.zh-TW.md#see-what-is-running)，再用原本的設定[取得新版](#get-a-new-version)，讓排程恢復運作。

**如果你沒有設定的副本，** 可以從 Helm 查詢歷史版本。

```sh
helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r '.[] | "\(.revision) \(.status) \(.updated)"' |
  while read -r revision state; do
    commit=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" \
      --revision "$revision" --output json </dev/null | jq -r .sourceRevision)
    echo "$revision $state $commit"
  done
```

從 `deployed` 往上找第一個標示 `superseded` 且 commit 不同的版本。用行首的版本號搭配 `helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision` 查看當時的設定。只把你原先設定的項目複製到新的 `site.yaml`。像是 `images` 和 `sourceRevision` 由 `install` 自行設定。標誌和代理程式請使用目前的檔案。

如果舊版無法讀取新資料集目錄，或舊版 OpenSearch 無法讀取索引，請用舊版[重新建立資料集目錄](#make-the-catalog-anew)。請勿使用 `helm rollback`。憑證過期後，`install` 會重新安裝程式，Helm 就沒有先前的版本紀錄了。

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
