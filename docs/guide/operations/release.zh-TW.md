# 發行新版與退回舊版

退回舊版的步驟請見下方中文段落。其他說明暫以英文提供。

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

<a id="go-back"></a>

## 退回上一版

**如果你用 `install` 安裝網站，** 請[用 `install` 退回上一版](update-the-site.zh-TW.md#go-back-to-the-version-before)。舊版的 `make release` 可能無法讀取新版 `install` 儲存的設定。

重新發行舊版會使用目前的設定。發行失敗或[手動退回舊版](release-by-hand.md#go-back-by-hand)時，Helm 會還原先前儲存的值。維護團隊自己的網站如果要退回 2026 年底之前的版本，請先看[另外的步驟](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#going-back-to-a-commit-from-before-the-end-of-2026)。

<a id="before-you-go-back"></a>

**保留舊版的設定。** 在 2027 年 3 月 31 日之前，指令會讀取舊名稱，並提示你改用哪些名稱。兩個名稱的值如果不同，請只保留一個。舊版 chart 需要原來的設定名稱、Pod 標籤和第一份資料集目錄的 slot。如果舊版無法讀取目前的設定，請用當時的 Helm 版本[手動退回](release-by-hand.md#go-back-by-hand)。

**如果你要退回 2026 年 12 月或更早的版本，** 請先做以下幾件事。

- [手動移除](withdraw-a-dataset.md)所有必須隱藏的資料集。舊版會重新顯示來源標示為公開的資料集。
- 複製每晚更新資料夾中的 `files.json`。舊版會忘記已嘗試讀取哪些檔案。
- 使用當時的設定。舊版無法讀取 `reread_per_night`。
- 自行[確認每晚更新憑證的到期日](k3s-update.md#4-see-that-it-worked)。舊版不會提醒你。

**問題出在程式、設定，還是資料集目錄？**

- 發行後就出現問題，請依下方步驟退回上一版。
- 更改設定後才出現問題，請用目前的版本[改回原來的設定](#change-a-setting)。
- 發行後正常，每晚更新後才出現問題。如果只有資料集目錄有問題，請[換回前一份](recovery.zh-TW.md#leave-a-wrong-catalog)。如果兩者都要換，請繼續往下做。

如果資料集目錄的建置方式改變，舊版程式可能無法讀取新的資料集目錄。更新要刪除建置方式較舊的資料集目錄前，會[先請你確認](nightly-refresh.zh-TW.md#it-has-paused)。第一份資料集目錄會保留，但第二次有變更的夜間更新完成後，`--use-previous` 就無法再換回它。請趁新版程式還在執行時，依第 3 步選擇資料集目錄。

**先確認時間。** 台灣時間 3:25 到 4:48 之間，只做第一步。等每晚更新結束後再繼續。其他時間可以直接開始。

1. 如果訪客看到異常，請立即[顯示維護頁](#show-the-maintenance-page)。這一步不需要先取得網站的鎖。
2. 在主機上開啟 `tmux`，進入你的程式碼資料夾，設定[指令中的名稱](../operations.zh-TW.md#names-in-the-commands)，並[取得網站的鎖](#show-the-maintenance-page)。停用兩個排程，以免舊版重新使用你已停用的資料集目錄。

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-{refresh,visibility}.timer
    as_refresh systemctl --user is-active depositarai-k3s-{refresh,visibility}.service
    ```

    重複執行第二個指令，直到兩行都顯示 `inactive` 或 `failed`。如果顯示 `activating`，代表還有工作在執行。

3. **選擇資料集目錄。**

    - 只有程式有問題。只要舊版能讀取目前的資料集目錄，就繼續使用它。
    - 第一次更新前，程式和資料集目錄都有問題。網站仍在使用原來的資料集目錄，請略過 `--use-previous`。先保留這份資料集目錄並退回舊版，再修正來源，用修正版更新資料集目錄。
    - 每晚更新已切換到以新方式建立的資料集目錄。如果你需要舊的建置方式，請現在[換回前一份資料集目錄](recovery.zh-TW.md#restore-the-previous-catalog)。看到 `restored` 或 `already_restored` 才能繼續。如果前一份已經無法使用，請停止。改用能讀取目前資料集目錄的版本，或用需要的程式和設定[重新建立](recovery.zh-TW.md#rebuild-from-empty-storage)。

4. 找出上一版。以下指令會列出各版本，行尾是該版本的 commit。

    ```sh
    helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
      jq -r '.[] | "\(.revision) \(.status) \(.updated)"' |
      while read -r revision state; do
        commit=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" \
          --revision "$revision" --output json </dev/null | jq -r .sourceRevision)
        echo "$revision $state $commit"
      done
    ```

    從 `deployed` 往上找第一個標示 `superseded` 且 commit 不同的版本。這就是上一版。

5. 將 `GOOD_COMMIT` 設為該 commit，並切換到這個版本。

    ```sh
    git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main &&
      git switch --detach "${GOOD_COMMIT:?}" && COMMIT=$GOOD_COMMIT && echo "Going back to $COMMIT"
    ```

    **最後一行顯示 `Going back to` 和正確的 commit，才能繼續。** 否則你可能會再次發行有問題的版本。

6. 從[查看變更的內容](#see-what-would-change)做到[關閉維護頁](#take-the-page-off)，再釋放網站的鎖。略過[完成發行](#finish)，讓兩個排程維持停用。修正版推出前，如果你發現資料集不再公開，請[手動移除](withdraw-a-dataset.md)。
7. 有了修正版，請照完整步驟發行。[完成發行](#finish)會啟用每晚更新。每小時的檢查需要另外執行以下指令。

    ```sh
    as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
    ```

如果發行指令本身無法運作，請[手動退回舊版](release-by-hand.md#go-back-by-hand)。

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
  `K3S_IMAGE_STORE` to a folder on [that disk](recovery.md#the-disk-with-the-images). It must be less
  than 80% full. All images together have about 12 GB, and if one of them is missing on the node,
  there must be room for all of them below these 80%.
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
