# 部署與維護

私有測試站跑在單一節點的 k3s 上，用 Helm 部署。這份手冊正在分成幾頁。已經分出去的
有七頁：

| Page | What it is for |
| --- | --- |
| [Install the site](operations/install.md) | From an empty host to the first search |
| [Alarms](operations/alarms.md) | What each alarm means, and what to do first |
| [Recovery](operations/recovery.md) | Interrupted refresh, full storage, rebuild |
| [Certificates](operations/certificates.md) | What expires when, and how to renew it |
| [The office entry](operations/office-entry.md) | The way of a visitor to the host: VM, tunnel, notice, limits |
| [Visitor data](operations/visitor-data.md) | What is kept, for how long, and how it is deleted |
| [Only on our own machine](operations/depositar-site.md) | CPUs, GPUs and folders of the test site |

其他內容暫時還在這一頁。

<a id="start-here"></a>

## 從這裡開始

先認識幾個名詞：

- **Helm release**：站台在 k3s 裡的一套安裝，名稱記在交接紀錄。每次升級或
  回退都會留下一個編號，稱為 **Helm revision**。
- **catalog slot**：一套建好的搜尋索引。每日 **refresh** 排程會建出新的 slot，
  驗證通過後才把搜尋流量切過去。這次切換稱為 **promotion**。
- **站台 lease**：協調者持有的排他鎖，避免兩個人同時變更站台。

服務異常時，先看[告警說明](operations/alarms.md)和[復原](operations/recovery.md)。
新版本上線後出錯，就[回退到前一版](#k3s-release-rollback)。

<a id="k3s-release-rollback"></a>

#### 回退相容的 Helm 版本

依交接紀錄取得已驗證的 Git revision、Helm values 及 digest-pinned 映像。
優先使用 [release 交易](#k3s-release-transaction)重新發行該版本。交易會將
已提交的 refresh slot 帶入渲染，更新現役 slot 的 API 映像，並等待 Helm
和 API 就緒。升級交易若回報 `release_rollback=ok`，核對下列還原結果後即可
驗收入口。有 pending 或需回到另一個 catalog 時，先依[復原 catalog](operations/recovery.md#finish-an-interrupted-refresh)
處理，再核對 API 版本與 catalog 相容。

如果須人工回到 Helm 歷史中的 `GOOD_REVISION`，依本節的維護和鎖定條件操作。Helm 只保留
最近十個 revision，每次發行和每次回退各算一個。要回到更早的版本，就重新發行那個 commit。

<a id="k3s-older-checkout"></a>

**在較舊的 checkout 執行指令。** 先把 `COMMIT` 設為那個版本，再依它自己的指南操作：

```sh
git show "$COMMIT:docs/guide/operations.md"
```

本頁的 `as_refresh` 和模組名稱只配合這個版本。
[#1229](https://github.com/ThreeMonth03/depositarAI/pull/1229) 之前套件叫 `search`，
所以那時的收尾指令是 `python3 -B -m search.operations.deployment.k3s_release --refresh-units`。
`as_refresh` 使用的資料夾也可能不同，因此要從同一份指南取得它的定義。

1. 以 `helm history`、`helm get values --revision` 及 `helm get manifest --revision`
   核對目標。確認模型、catalog、索引與 Redis claims 相容。把目標 values 中
   `images.conversation-api` 的 digest-pinned 映像和交接紀錄比對後設為
   `GOOD_API_IMAGE`，並確認等於目標 manifest 中 API 容器的映像。確認目標 manifest 中 `conversation-api` Service 的完整 selector
   和現役 Service 一致。已啟用 refresh 時，用
   `as_refresh python3 -B -m depositarai.operations.deployment.k3s_preflight --active-refresh-slot "$REFRESH_ROOT"`
   取得已提交的 slot（`as_refresh` 見[發行步驟](#k3s-release-transaction)的 Prepare），與兩份 selector 的 `depositarai-catalog-slot` 核對。
   若不一致，停止人工回退，改走上述 release 交易或先復原相容的 catalog。

   Redis 8.2 和 8.4 的檔案格式相同，升級和回退都沿用原本的 claim。8.6 起改用
   新格式，8.2 讀不到，Pod 會反覆重啟，日誌出現 `Can't handle RDB format version`。
   這時改回原本寫入檔案的 Redis 映像就能恢復。刪除 claim 或改動裡面的檔案，會失去
   進行中的對話和配額計數。
2. 若 slot 為已 promotion 的非 `seed` slot，先記錄 Service 與現役 API Deployment 的
   UID，核對 Pod template labels 符合 Service selector。將 `ACTIVE_SLOT` 設為已核對的
   slot，再列出 Kubernetes 為這個 Deployment 保留的修訂。

   ```sh
   kubectl --namespace "$SITE_NAMESPACE" get replicasets \
     --selector "depositarai-catalog-slot=${ACTIVE_SLOT:?}" --output json |
     jq '.items[] | .metadata.annotations["deployment.kubernetes.io/revision"] as $revision
       | .spec.template.spec.containers[0]
       | {$revision, image, commit: ((.env[] | select(.name == "SOURCE_REVISION").value) // null)}'
   ```

   將 `GOOD_SLOT_REVISION` 設為映像等於 `GOOD_API_IMAGE` 的修訂。若有多個相符，
   選 commit 等於目標 values 的 `sourceRevision` 那一個。若沒有相符的修訂，例如
   每日 refresh 已換過 slot，停止人工回退，改走上述 release 交易。下列指令會一次
   還原 API 與 `private-files` 的映像、commit、preStop 和 termination grace。

   ```sh
   kubectl --namespace "$SITE_NAMESPACE" rollout undo \
     "deployment/conversation-api-$ACTIVE_SLOT" --to-revision="${GOOD_SLOT_REVISION:?}"
   ```

3. 在同一 namespace 回退 Helm。從 Helm 讀回 `deployed` 狀態及目標 values，
   核對各 Helm-managed Deployment 的 Pod template annotations，保留回退前
   已確認需沿用的設定（包括 `restartedAt`）。

   ```sh
   helm rollback "$HELM_RELEASE" "$GOOD_REVISION" --namespace "$SITE_NAMESPACE" --wait --timeout 10m
   ```

4. 對現役 API Deployment 執行 `kubectl rollout status`，有 promotion 時使用
   `conversation-api-$ACTIVE_SLOT`，否則用 Helm 管理的 `conversation-api`。
   重新讀取 Deployment，核對映像等於 `GOOD_API_IMAGE`、`readyReplicas` 達到
   `spec.replicas`，並核對 Service selector、Deployment labels 及 EndpointSlices
   仍指向預期 slot，Service 與 promoted Deployment 的 UID 仍相符。依[現役身分](operations/recovery.md#see-what-is-running)驗證具認證的 readiness、
   API release、catalog manifest、辦公室 HTTPS 與瀏覽器搜尋，以及[兩條心跳](operations/alarms.md#read-both-checks)的 `code` 都是 `ok`。
   任一步失敗時維持入口維護和停排程。全部通過後解除維護、啟用單一 k3s refresh 排程。

<a id="k3s-release-transaction"></a>

#### Release the site

Release outside 19:25–20:48 UTC, when the nightly refresh runs. Before the
first release on a host, read [what the host needs](#k3s-release-tools).

| Who decides | What |
| --- | --- |
| The command | Whether the release may start: images that `main` signed, a commit on `main`, disk space, a stopped refresh, certificates, and room for the new Pods. Afterwards, whether the Pods are ready and the API serves the new commit with the right catalog. If not, it goes back by itself. |
| **You, with your own eyes** | Whether the listed images and settings are the ones that you expect to change (step 1), whether the models still answer the same (step 4), and whether a search through the office entry shows results (step 5). |

**Prepare.** On the k3s node, use your own account and your own checkout, not a
root shell. The commands ask `sudo` for what they need. Work in `tmux`, because
the site lease belongs to the shell that takes it. Check out the latest commit
of `main` whose `Container image security` run has passed. Use the full names as
they are here:

```sh
git fetch --no-tags origin +refs/heads/main:refs/remotes/origin/main
git switch --detach refs/remotes/origin/main
```

For an older commit, give the second command its full ID from
`git log refs/remotes/origin/main`. Then set these names. Type the refresh root
from your own notes and don't read it from the refresh configuration: the
refresh account can change that file, and your shell evaluates these names.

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

**1. Pull** the images. This changes nothing on the site, and the refresh timer
can stay on. The command makes a checkout of your commit, installs the release
tools if they changed, and lists the images and the lines of the
[entry's settings](#k3s-entry-settings) that change. If one of the images runs a
model, record the model's outputs for a fixed set of inputs now. For
`filtered-embedding`, read [how to compare the vectors](#k3s-embedding-comparison)
first. **Look:** do the lists contain only what you expect?

```sh
make release ARGS="--pull-only $SITE"
```

**2. Page on.** Take the site lease in this shell. On the office VM, set `EDGE_TLS_VM_DIR` to
the active generation and show the maintenance page:

```sh
echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
```

**3. Release.** Stop the refresh timer and release:

```sh
as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
make release ARGS="$SITE"
```

The site keeps its installed values. To change one, add a Helm option such as
`--set` to `ARGS`. The release goes on if your shell ends, but the lease doesn't.
Then [reconnect](#k3s-release-reconnect) before you do anything else.

| Last result in the output | The site runs | What to do |
| --- | --- | --- |
| `release_receipt` | the new release | Go on with step 4. |
| An error without any line below | the previous release | Page off, timer on, give back the lease. |
| `release_slot_sync=failed` | the previous release, with an unfinished Helm revision | Page, timer and lease stay as they are. Don't run `helm rollback`. Run step 3 again, which resumes the slot sync. |
| `release_rollback=ok` | the previous release | Page off, then search through the office entry. With results: timer on, give back the lease. Without: page on, and [go back by hand](#k3s-release-rollback). |
| `refresh binding update failed` | the new release | Page, timer and lease stay as they are. Run step 3 again until it prints a `release_receipt`. The new release stays live, even if that run stops early with another error. |
| Any other `release_rollback`, or `timeout` after 80 minutes | unknown | Page, timer and lease stay as they are. [Go back by hand](#k3s-release-rollback). |

"Timer on" without a new release is this command:

```sh
as_refresh systemctl --user enable --now depositarai-k3s-refresh.timer
```

**4. Compare.** If a model image changed, record the outputs for the same inputs
again and compare them. **Look:** read the result yourself, because step 6 only
checks that the file names both embedding images. If the outputs differ, roll
back.

**5. Page off.** On the office VM, remove the page:

```sh
rm -- "$EDGE_TLS_VM_DIR/maintenance"
```

**Look:** search through the office entry in a browser. If no results appear,
put the page back and roll back.

**6. Accept.** This starts the refresh timer and prints the time of the next
run. After a change of the embedding image, add the
[file with the comparison](#k3s-embedding-comparison):

```sh
as_refresh python3 -B -m depositarai.operations.deployment.k3s_release --refresh-units
```

It also moves the hourly visibility check to the new release. The unit that
deletes expired search traces belongs to another account, so move that one
yourself. Its account can read the checkout of the release. These commands are
for a system unit in `/etc/systemd/system`. If you installed it as a user unit
in `~/.config/systemd/user`, run the same `sed` on that file and use
`systemctl --user`, both as its account and without `sudo`:

```sh
TRACE_SOURCE=/var/lib/depositarai-release/$COMMIT
sudo sed -Ei "s#[^ ]+/scripts/.* prune #$TRACE_SOURCE/scripts/depositarai.py search-traces prune #" \
  /etc/systemd/system/depositarai-trace-expiry.service
sudo systemctl daemon-reload && sudo systemctl start depositarai-trace-expiry
```

Delete an old checkout in `/var/lib/depositarai-release` only when no unit
names it.

Then give back the lease, and record the release:

```sh
gh api 'repos/{owner}/{repo}/deployments' -f "ref=$COMMIT" -f environment=live \
  -F auto_merge=false -F 'required_contexts[]' --jq .id
```

The record is public, and it tells the [weekly cleanup](#k3s-old-images) which
images the site can still use.

**Roll back** with the same steps and the older commit, and record that release
too. If the older commit has no `scripts/operations/k3s-release-tools.sh`, it
releases in another way that this host no longer supports. Then
[go back by hand](#k3s-release-rollback), or revert the change on `main` and
release that commit.

<a id="k3s-release-reconnect"></a>

**If your shell was closed,** first wait until the unit has finished. Then the
first command prints `inactive`, and the second one shows how it ended:

```sh
systemctl is-active depositarai-k3s-release
sudo journalctl -eu depositarai-k3s-release
```

Take the lease again, repeat "Prepare", and go on with the table in step 3.

<a id="k3s-release-tools"></a>

#### Release tools and requirements

The administrator's kubeconfig controls the whole node. So the release runs as
root, in the systemd unit `depositarai-k3s-release`, and everything that it runs
comes from `/var/lib/depositarai-release`, where only root can write:

- a checkout of your commit, from the public repository. The unit first checks
  that `main` contains the commit.
- `tools`, with Python, Helm and the GitHub CLI in the versions that the commit
  pins. The unit installs them when a pin changes, and the old ones stay until
  the new ones are complete.

The refresh record, the API key and the user units belong to the refresh
account. The release reads and writes them with that account's rights, and
checks every value that it reads. Paths in the refresh settings must be
absolute, because each release starts the units in another folder. If one isn't,
the release stops and names the setting.

The release also accepts only images that the workflow on `main` built. That
workflow signs the digest of each image, and `gh attestation verify` checks the
signature. If an image has none, the release stops and names it. Then re-run the
`Container image security` run of the push to `main`. It builds, scans and signs
what is missing. There is one exception: `images.office-origin` comes from the
installed values, and the release doesn't check a signature for it. Check that
digest yourself when you set it.

The host needs git, jq, `kubectl` in `/usr/local/bin`, direct access to
ClusterIP addresses, and HTTPS access to these places:

| Host name | What for |
| --- | --- |
| `github.com`, `release-assets.githubusercontent.com` | The checkout and the tools |
| `ghcr.io`, `pkg-containers.githubusercontent.com` | The images and their signatures |
| `tuf-repo-cdn.sigstore.dev`, `tuf-repo.github.com` | The public keys that check the signatures |
| `releases.astral.sh`, `pypi.org`, `files.pythonhosted.org`, `get.helm.sh` | The tools |

If one of them doesn't answer, the release stops before it changes the site.
The running site doesn't need them.

The kubeconfig is `/etc/rancher/k3s/k3s.yaml`. The disk check looks at
`/var/lib/rancher/k3s`. If the [image filesystem](operations/recovery.md#the-disk-with-the-images) is
somewhere else, export `K3S_IMAGE_STORE` with a directory on it.

Earlier releases ran from `~/releases` and `~/release-tools` in the home of the
refresh account. A release doesn't use these folders any more. Delete them only
after a release has reached step 6, and only if no unit needs them. This command
prints the units and then the real path of the Python that each one starts:

```sh
{
  as_refresh systemctl --user cat depositarai-k3s-{refresh,visibility}.service
  systemctl cat depositarai-trace-expiry.service
} | tee /dev/stderr | sed -En 's/^ExecStart="?([^" ]+).*/\1/p' | xargs sudo readlink -f
```

**Look:** the output has three units and three paths, and `/releases/` and
`/release-tools/` appear nowhere in it. If the trace unit is a user unit, read it
with `systemctl --user cat` as its account.

A 403 answer from the registry means that a package doesn't exist yet or isn't
public. All images together are about 12 GB, but the node downloads only the
layers that it lacks.

On a host without a refresh timer, the refresh root is empty and the release
runs as the calling account. Export `K3S_IMAGE_STORE` there, and a `KUBECONFIG`
that can read nodes and Secrets, list Pods in every namespace, and create and
delete Pods in the site's namespace. `make` drops an empty argument, so run the
script itself. The first installation also needs the site's values:

```sh
RELEASE_TOOLS=    # the absolute path of a directory for the tools
bash scripts/operations/k3s-release-tools.sh "$RELEASE_TOOLS"
export PATH="$RELEASE_TOOLS/tools/bin:$PATH"
bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" -f "$SITE_VALUES"
```

<a id="k3s-old-images"></a>

#### Old images in the registry

The `Old images` workflow runs every week and lists the versions that nobody
needs. It deletes them only if the repository variable `DELETE_OLD_IMAGES` is
`true`. Before you set that, run the workflow by hand and read its list. It
names digests, and none of them may belong to a running Pod.

```sh
gh workflow run old-images.yml
gh run watch    # choose the run
gh run view --log    # choose it again
gh variable set DELETE_OLD_IMAGES --body true
```

The workflow keeps:

- every version that is younger than 14 days or has no tag
- the newest five versions of each package
- every image of a commit on `main` since the oldest release that the site can
  still use. Those are the releases of the last 30 days, and always the current
  one and the one before.
- every version of `public-edge`, because `images.office-origin` can stay on an
  old one for months
- the CI image that `main` uses
- the signature of every image that stays

It learns about releases only from the records of step 6. A missing record keeps
more images, except after a rollback: record that one at once.

<a id="k3s-release-refusals"></a>

#### Why a release refuses to start

If one of these checks fails, the site stays as it is:

| The output names | What it means | What to do |
| --- | --- | --- |
| the timer, the service or the lock of the refresh | The refresh is on or still running. | Turn the timer off, wait until the service has ended, and start again. |
| `k3s_release_refresh_slot_mismatch` | The refresh record, the chart and the `conversation-api` Service name different catalog slots, or a refresh was interrupted. | If the record has a `pending` slot, [recover it](operations/recovery.md#finish-an-interrupted-refresh) first. Otherwise find out which of them is wrong. |
| `"capacity_preflight": "refused"` | The node has no room. During the update an old and a new Pod run side by side for a short time, and all Pods must also fit afterwards. | Read `reasons`. For `cpu` and `memory`, compare what the release needs (`required_cpu_m`, `required_memory_mi`) with what is free. For `pending_pods`, find out why a Pod of the site doesn't start. `gpu_surge` and `gpu_capacity` mean that the release needs a GPU that another Pod uses. |
| `k3s_certificate_preflight_blocked` | A certificate that the release mounts has 14 days or less left, or can't be read. With 30 days or less, there is only a warning. | [Renew it](operations/certificates.md). The output names the Secret, the key and the date, but never a secret value. |

`refresh_unit_drift` is only a report. It lists the refresh units that step 6
replaces. A release has 35 minutes from the check of the free room, without the
download of the images. Before each step that changes something, it checks that
the time is enough for that step and for going back.

#### What step 6 does

The command checks that the checkout has no changes and is the commit in the
refresh record. It then installs the units of the refresh and of the visibility
check, reads them back, and starts the timer. It prints `refresh_units=installed`
or `unchanged`, and a receipt with the next run.

If something doesn't fit, there is no receipt and the refresh timer stays off. The
hourly visibility check pauses only while its unit changes. If the command fails
during that, this timer stays off too. Fix the cause and run it again: then both
start.

It keeps using the Python and the settings file of the installed service. The
first time on a host, add the paths of both files to the command, in this order.

<a id="k3s-entry-settings"></a>

**The settings of the entry.** A site with an office entry takes the settings of
the public entry, the website gateway, both Redis stores, Anubis and the office
listener from the commit of the release. The release stores them as ConfigMaps,
and those of Anubis as a Secret, because they hold a password. Each name ends
with a hash of the content, so a restart follows only from a real change:

| Changed settings | Pods that restart once |
| --- | --- |
| `entry-settings`: quotas and limits, APISIX, the public entry | `public-edge` and `quota-redis` |
| `antibot-store`: Anubis | `public-edge` and `quota-redis` |
| `gateway-settings`: the website gateway | `web-nginx` |
| `sessions-settings`: the Redis of the sessions | `session-redis` |
| `office-origin-settings`: the office listener | `office-origin` |

While `quota-redis` restarts, new searches are refused. While `office-origin`
restarts, the office entry doesn't answer.

The objects stay, and a Helm rollback uses the earlier ones again. You can
delete those that `helm history` no longer needs.

What differs between sites is in the Helm values that the site keeps. The
release stops if one of the two is missing or empty:

- `entryPolicy` has the quotas, and if you need them `abuse_allowlist` and
  `observability_access`. The names and limits are those of a
  [profile](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/deployment/public_entry/profile.py).
- `cutover.office.clientFingerprints` has the SHA-256 of the office VM's client
  certificate, in lowercase and without colons. While you replace that
  certificate, it has the old and the new one.

To change one, give the release a file, for example with
`ARGS="$SITE -f $NEW_VALUES"`. A list replaces the installed list, and in
`entryPolicy` the fields that you leave out stay as they are.

<a id="k3s-embedding-comparison"></a>

**After a change of the embedding image.** The file `compared-embedding-digest`
in the refresh root names the image that computed the vectors of the index.
While another image runs, the finishing command refuses to start the timer.
Embed the same texts before and after the release, compare the vectors, and
write the result and both full digests to one file. The refresh account must be
able to read it, so put it in `/var/tmp`. Then add it to the command:

```sh
COMPARISON_RESULT=/var/tmp/embedding-comparison-$COMMIT.txt
chmod 0644 "$COMPARISON_RESULT"
as_refresh python3 -B -m depositarai.operations.deployment.k3s_release --refresh-units \
  "$COMPARISON_RESULT"
```

It checks only that the file names both digests, and then records the new one.
If the vectors differ, go back to the previous image. That needs no comparison,
unless you have already accepted the new one.

On a new site, record the running image yourself:

```sh
kubectl --namespace "$SITE_NAMESPACE" get deployment filtered-embedding --output json |
  jq -r '.spec.template.spec.containers[0].image | split("@")[1]' \
  >"$REFRESH_ROOT/compared-embedding-digest"
```

**After a `helm rollback` by hand,** the refresh record still names the newer
commit. Hold the lock on the refresh root and check the route. Put the earlier
commit back into `.active.revision`, and run the command of step 6 from the
checkout of that commit ([older checkouts](#k3s-older-checkout)).

**To check the refresh without running it,** use the command below at any time
when the timer isn't running it. It checks the certificates in the `ca` file and
those that the index sends, with the same limits of 14 and 30 days. It also reads
the index and checks the route of the API. Set `REFRESH_PYTHON` to the Python 3.13
that the refresh service uses.

```sh
PATH=/usr/local/bin:/usr/bin:/bin \
  "$REFRESH_PYTHON" -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --preflight
```

<a id="k3s-helm-restart"></a>

#### Restart a Helm-managed Deployment

Take the site lease, stop the timer as for a [release](#k3s-release-transaction),
and hold the lock on the refresh root with `flock`. Confirm the installed release is `deployed` and use its exact chart
with `restartNonce` support. On a refresh-enabled site, confirm the Helm revision's
`cutover.refreshSlot` matches the journal's active slot and the live Service
selector. If they differ, use the release procedure above to sync the slot first.
Check scheduler headroom for the target Deployment's update strategy.

Set `RELEASE`, `NAMESPACE`, and `INCUMBENT_CHART` to the installed release,
namespace and chart path. Set `DEPLOYMENT` to the Helm-managed Deployment to
restart, for example `web`. A new nonce changes that Deployment's Pod template.

```bash
nonce=$(date -u +%Y%m%dT%H%M%S%NZ)
helm upgrade "$RELEASE" "$INCUMBENT_CHART" --namespace "$NAMESPACE" \
  --reuse-values --set-string "restartNonce.$DEPLOYMENT=$nonce" \
  --atomic --wait --timeout 5m --history-max 10 &&
  kubectl --namespace "$NAMESPACE" rollout status "deployment/$DEPLOYMENT" --timeout=5m
```

Verify readiness before restoring the timer. Helm records the nonce in the new
revision and uses the preceding value on rollback. Carry the nonce forward in
the approved values for subsequent releases to keep the same Pod template.

<a id="k3s-pod-cpu"></a>

### Pod CPU 設定與回復

由主機管理者在已核准的窗口執行。Kubernetes v1.36 的
`strict-cpu-reservation` 自 v1.35 即為 GA。與 `static`、
`reserved-cpus=0-15` 搭配時，共享池從 16–31 開始，BestEffort、
Burstable 及使用共享池的 Guaranteed 容器都只能排到這個範圍。
獨占配置也只能從 16–31 分配。[Kubernetes v1.36 CPU Manager 文件](https://v1-36.docs.kubernetes.io/docs/tasks/administer-cluster/cpu-management-policies/)

v1.36 的 CPU Manager 更新 workload 容器 cpuset，CRI sandbox 的
pause 行程沿用 Pod cgroup。只改 CPU Manager 仍可能讓 pause 跑到 0–15。
kubelet 會管理自己的 `kubepods.slice`。在其上一層建立專用的 systemd
父 slice，透過 kubelet 的 `cgroup-root` 把 Pod 子樹放入其中。
父 slice 的 `AllowedCPUs=16-31` 同時約束 sandbox 和 workload，且
由 k3s unit 的依賴確保每次啟動前已建立。
[v1.36 CPU Manager reconcile](https://github.com/kubernetes/kubernetes/blob/v1.36.7/pkg/kubelet/cm/cpumanager/cpu_manager.go#L449)
與 [sandbox 資源設定](https://github.com/kubernetes/kubernetes/blob/v1.36.7/pkg/kubelet/kuberuntime/kuberuntime_sandbox_linux.go#L44)。

- *`準備。`* 確認 systemd cgroup driver、cgroup v2、CPU 0–31 online、
  k3s 正在執行、只有一個 Ready 節點、現役探測通過。
  從實效的 k3s service 參數與設定取得 `K3S_CONFIG` 及 CRI Unix endpoint
  `K3S_RUNTIME_ENDPOINT`，用 shim 的 `-namespace` 核對 `K3S_RUNTIME_NAMESPACE`。
  從 kubelet 啟動參數確認實效的 `--root-dir`，將 checkpoint 完整路徑填入
  `CPU_CHECKPOINT`，預設為 `/var/lib/kubelet/cpu_manager_state`。從 cgroup v2
  掛載及現有 Pod 核對原本的 Pod 根，記下其路徑和新 slice 預期的 cgroup
  路徑 `CPU_SLICE_CGROUP`，啟動後與 systemd 的 `ControlGroup` 核對。
  確認新 slice 尚未使用，兩個新增 unit 檔皆不存在，並在 checkpoint 同一
  檔案系統的私人目錄 `CPU_BACKUP` 內建立本次紀錄。先確認 drain 的中斷
  範圍、DaemonSet／static Pod 以及可拋棄的 `emptyDir`。
- **套用。** 預先將版本庫中的 `phase2.yaml` 合併到暫存檔 `PHASE2_CONFIG`，
  保留既有 disable 項目及其他 kubelet 參數，移除衝突的同名參數。
  `HOST_ASSETS` 指向三個 unit／設定來源檔的目錄，`SYSTEM_UNIT_DIR` 和
  `K3S_DROPIN_DIR` 指向實效的 systemd unit 和 k3s drop-in 目錄。
  保留原有 `CPUAffinity`。以 `phase2_window` 確認重啟、驗證與回復預算後，
  逐一執行下列 Bash 步驟，遇錯即停。每個 `.done` 記號在步驟成功後寫入。
  若指令中斷或回傳失敗，先比對實際狀態與備份，將已發生的變更補記，再回復。

```sh
set -euo pipefail
umask 077
test ! -e "$SYSTEM_UNIT_DIR/depositaraipods.slice"
test ! -e "$K3S_DROPIN_DIR/phase2-slice.conf"
K3S_CONFIG=$(realpath -e -- "$K3S_CONFIG")
CPU_STATE=$(mktemp -d "$CPU_BACKUP/cpu.XXXXXXXX")
kubectl get node "$K3S_NODE" -o json |
  jq -er '(.spec.unschedulable // false) | tostring' > "$CPU_STATE/unschedulable"
printf '%s\n' "$CPU_CHECKPOINT" > "$CPU_STATE/checkpoint-path"
if test -f "$CPU_CHECKPOINT"; then
  touch "$CPU_STATE/checkpoint-present"
fi
cp -a -- "$K3S_CONFIG" "$CPU_STATE/k3s-config.yaml"
cpu_done() { touch "$CPU_STATE/$1.done"; }

recorded_unschedulable=$(cat "$CPU_STATE/unschedulable") || exit 1
case "$recorded_unschedulable" in
  true) ;;
  false)
    kubectl cordon "$K3S_NODE"
    cpu_done cordon ;;
  *)
    printf '%s\n' 'Invalid recorded node schedulability' >&2
    exit 1 ;;
esac
kubectl drain "$K3S_NODE" --ignore-daemonsets --delete-emptydir-data --timeout="$DRAIN_TIMEOUT"
cpu_done drain
systemctl stop k3s
cpu_done stop
cp -- "$PHASE2_CONFIG" "$K3S_CONFIG"
cpu_done config
install -m 0644 "$HOST_ASSETS/depositaraipods.slice" "$SYSTEM_UNIT_DIR/depositaraipods.slice"
cpu_done slice
if test ! -d "$K3S_DROPIN_DIR"; then
  install -d -m 0755 "$K3S_DROPIN_DIR"
  cpu_done dropin-dir
fi
install -m 0644 "$HOST_ASSETS/phase2-slice.conf" "$K3S_DROPIN_DIR/phase2-slice.conf"
cpu_done dropin
systemctl daemon-reload
if test -f "$CPU_STATE/checkpoint-present"; then
  mv -- "$CPU_CHECKPOINT" "$CPU_STATE/before-checkpoint"
  cpu_done checkpoint
else
  test ! -e "$CPU_CHECKPOINT"
fi
cpu_done start-attempted
systemctl start k3s
cpu_done start
```

- *`驗證。`* 確認 k3s active、kubelet 的節點 Lease 已更新、節點 Ready
  及 checkpoint 為 `policyName=static`。`defaultCpuSet` 應為 16–31 扣除
  獨占配置。確認父 slice 的 `EffectiveCPUs` 為 16–31，且現役探測通過後，
  僅在原先可排程時解除 cordon，讓 drain 驅逐的系統 Pods 能重新排程。
  確認系統 Pods 恢復，再執行 CPU 預檢。把新 Pod 根填入
  `K3S_POD_CGROUP`。舊 Pod 根仍存在時，追加
  `--pod-cgroup` 傳入舊根。預檢走訪指定 Pod 子樹及符合 endpoint／namespace
  的 containerd shim 後代，再用 CRI 的 sandbox 和 workload 清單核對 live
  PID。行程樹與 cgroup 掃描找到的每個 PID 都會檢查，且 CRI 列出的每個執行中物件
  都必須對應到可解析的存活 PID。
  每個 thread 的遮罩須落在 16–31，所有盤點行程都須位於新 Pod 樹，
  缺少 PID、清單空白或前後盤點不一致即停止。若舊 sandbox 仍在原樹，
  由操作者用下面的 CRI 清理方法讓控制器以新 cgroup 重建並重驗。
  無法通過就回復。

```sh
systemctl show depositaraipods.slice --property=EffectiveCPUs
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight --pod-affinity \
  --runtime-endpoint "$K3S_RUNTIME_ENDPOINT" \
  --runtime-namespace "$K3S_RUNTIME_NAMESPACE" --pod-cgroup "$K3S_POD_CGROUP"
```

- *回復。* 使用同一份 `CPU_STATE`，依記號回復已發生的變更。每項回復成功後才
  清除對應記號。遇錯即停，修正問題後用原變數與同一份紀錄重跑。若仍有
  `start-attempted.done`，API 可用時先確保節點 cordoned，再以套用時的條件 drain。
  確認 k3s 已停止後才還原設定及 checkpoint。若在首次停止 k3s 前就失敗，
  跳過所有主機回復步驟。保留已存在的原始設定和與本次無關的 drop-ins。
  drain 所驅逐的 Pod 由控制器重建，已丟棄的 `emptyDir` 無法還原。

```sh
set -euo pipefail
cpu_has() { test -f "$CPU_STATE/$1.done"; }
CPU_CHECKPOINT=$(cat "$CPU_STATE/checkpoint-path")
if cpu_has start-attempted; then
  service_state=$(systemctl show k3s --property=ActiveState --value)
  case "$service_state" in
    inactive|failed) ;;
    active|activating|deactivating|reloading) systemctl stop k3s ;;
    *) exit 1 ;;
  esac
fi
if cpu_has config; then
  cp -a -- "$CPU_STATE/k3s-config.yaml" "$K3S_CONFIG"
  rm -- "$CPU_STATE/config.done"
fi
if cpu_has dropin; then
  rm -f -- "$K3S_DROPIN_DIR/phase2-slice.conf"
  rm -- "$CPU_STATE/dropin.done"
fi
if cpu_has dropin-dir; then
  if test -e "$K3S_DROPIN_DIR" || test -L "$K3S_DROPIN_DIR"; then
    rmdir -- "$K3S_DROPIN_DIR"
  fi
  rm -- "$CPU_STATE/dropin-dir.done"
fi
if test -f "$CPU_STATE/before-checkpoint" ||
   { cpu_has start-attempted && test ! -e "$CPU_STATE/checkpoint-present"; }; then
  if test -e "$CPU_CHECKPOINT"; then
    mv -- "$CPU_CHECKPOINT" "$CPU_STATE/phase2-checkpoint"
  fi
  if test -f "$CPU_STATE/before-checkpoint"; then
    mv -- "$CPU_STATE/before-checkpoint" "$CPU_CHECKPOINT"
  fi
fi
rm -f -- "$CPU_STATE/checkpoint.done"
# Retire the phase-2 start marker before the original service can write a checkpoint.
rm -f -- "$CPU_STATE/start-attempted.done"
if cpu_has stop; then
  systemctl daemon-reload
  systemctl start k3s
  rm -- "$CPU_STATE/stop.done"
fi
```

`systemctl stop k3s` 後，containerd shim 與其 sandbox 仍可能存活，且
drain 會略過 DaemonSet 與 static Pods。以原設定啟動 k3s 來恢復 CRI，
期間保留新 slice，節點維持 cordoned。從新 slice 的整棵子樹盤點所有
PID，用同一 endpoint 的 `k3s crictl pods`、`ps -a`、`inspectp` 與
`inspect` 對應到仍在新 slice 的 sandbox ID。逐一核對 Pod 身分及當下
PID（含工作容器），只對已確認的舊 sandbox 執行 `stopp`、`rmp`，等待
控制器或 static Pod 來源以原 cgroup 重建。任何 PID 無法歸屬時保留
slice 並停止回復。只使用該 k3s CRI，不對主機或其他 runtime 批次終止
行程。[k3s 停止行為](https://docs.k3s.io/upgrades/killall)

本次建立過 slice 時，核對 `CPU_SLICE_CGROUP` 指向實效的 cgroup v2
掛載位置。只有 `cgroup.events` 顯示 `populated 0`（包含所有後代），
或該路徑已不存在且 unit inactive，才可退役。確認 kubelet Lease 本次
已更新、節點 Ready、現存 Pod 回到原 Pod 樹且現役探測通過後，
才執行下列回復尾段。再核對系統 Pods 和現役探測。

```sh
set -euo pipefail
if test -f "$CPU_STATE/slice.done"; then
  test "$(stat -f -c %T -- "$(dirname -- "$CPU_SLICE_CGROUP")")" = cgroup2fs
  slice_state=$(systemctl show depositaraipods.slice --property=ActiveState --value)
  if test -d "$CPU_SLICE_CGROUP"; then
    test "$(awk '$1 == "populated" { print $2 }' "$CPU_SLICE_CGROUP/cgroup.events")" = 0
  else
    test "$slice_state" = inactive
  fi
  if test "$slice_state" != inactive; then
    systemctl stop depositaraipods.slice
  fi
  rm -f -- "$SYSTEM_UNIT_DIR/depositaraipods.slice"
  systemctl daemon-reload
  rm -- "$CPU_STATE/slice.done"
fi
case "$(cat "$CPU_STATE/unschedulable")" in
  true) kubectl cordon "$K3S_NODE" ;;
  false) kubectl uncordon "$K3S_NODE" ;;
  *) exit 1 ;;
esac
rm -f -- "$CPU_STATE/cordon.done"
```

<a id="k3s-refresh-retention"></a>

#### 安裝每日更新與紀錄輪替

- **協調者的 root 步驟。** 將 `deploy/k3s/host/phase2.yaml` 的
  `container-log-max-size=10Mi` 與 `container-log-max-files=3` 合併到既有
  `kubelet-arg` 列表。於批准窗口重啟 k3s，核對節點 Ready，並讀取 kubelet
  `configz` 的 `containerLogMaxSize=10Mi` 與 `containerLogMaxFiles=3`。
  在隔離 namespace 以合成輸出超過 30 MiB，核對實際輪替與檔數，移除測試 Pod。
  繼續執行上節限定 namespace 的 archive 清除。閒置的現用 CRI 檔仍按大小輪替。
- 依[來源與應用程式保存期限](operations/visitor-data.md)核對 k3s Redis rewrite。啟用搜尋紀錄前，執行
  [k3s 搜尋紀錄保存檢查](operations/visitor-data.md#let-visitors-share-a-search)。
- Collector 沿用[觀測資料保存規則](operations/visitor-data.md)。節點來源
  日誌、存取權及中央收集驗收通過前，保持 `rawQuestionEvents=false`。
  啟用未遮蔽提問時，須先核對並設定 `sourceLogExpiryReady=true`。

**安裝單一 refresh 排程。** 設定 `cutover.refreshSlot=seed` 並使用此
release 的 API 映像。Deployment 首次增加不可變 selector，須在流量切換前
重建 seed API。備妥操作帳號所有的 0700 refresh root，以其中的 `cache`
目錄作為專用、預綁 Retain PVC 的 volume root。API 使用相同 UID 唯讀掛載
已封存的 bundle 子目錄。確認索引卷能容納 seed、active 與 standby 三代，
並為 cache 設磁碟配額。每月檢查 cache；在 128 次收據上限前暫停排程，
依私有備份流程封存 cache，保留 active/standby bundle、最新觀測及其證據。
On a node without filesystem quotas, use a fixed-size local filesystem image
and require its mount before starting the refresh service.

- 從同一份 staging 收據填私有 JSON 的 `seed` 欄位 `bundle_id`、
  `manifest`（manifest SHA-256）、`vectors_sha256`、`documents`、
  `bundle_path`（操作帳號可驗證的封存目錄）與 `revision`（現役 API
  映像與操作 checkout 的同一 revision）。外層填 `root`、`cache_claim`、
  `embedding`（原 staging inputs 的 embedding 區塊）、`kubeconfig`，
  及 `api_key`、`admin_password`、`ca` 的檔案路徑。JSON 與憑證用 0600。
- 使用專用 namespace 的操作憑證，允許讀 Pods、EndpointSlices、Deployments
  和 Service，建立／清除 standby Deployments、ConfigMaps、Secrets，及
  patch standby Deployments 的 replicas 和 conversation API Service。
  零副本的 seed 復原時也須允許 patch seed Deployment 的 replicas。
  The host provisions this namespaced Role. At release time, set
  `--set-string "refresh.capacityReader=$REFRESH_USER"`, where `REFRESH_USER`
  is the Kubernetes username in the refresh kubeconfig. Before enabling the
  timer, set `REFRESH_KUBECONFIG` to that kubeconfig and verify the permissions.
  Both list checks must return `yes`, and the cluster-wide Secret creation check
  must return `no`.

  ```bash
  kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i list nodes
  kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i list pods --all-namespaces
  kubectl --kubeconfig "$REFRESH_KUBECONFIG" auth can-i create secrets --all-namespaces
  ```

  [憑證預檢](operations/certificates.md)沿用 refresh 的
  CA 檔和索引連線。先驗收節點到兩個後端與 API 的私有路徑。
  同一 root 的 flock 涵蓋準備、等候及切換。維護者須停用 timer、確認 service
  結束並取得同一目錄鎖後才執行 Helm 或 staging。
- Create the [refresh status directory](operations/install.md#refresh-status-folder) before the first run.
- 先設定[發行步驟](#k3s-release-transaction)中 Prepare 的名稱，並執行步驟 1 的
  `make release ARGS="--pull-only $SITE"`。它會建立 `as_refresh` 使用的
  checkout 和工具，不會更動站台。
- 以[發行收尾指令](#k3s-release-transaction)安裝 user unit，確認收據的下次
  觸發時間是 19:30 UTC。Timer 啟動的 service 帶有 `--scheduled`，在
  19:30–19:32 UTC 之外啟動時不執行 refresh，輸出 `failed` 與
  `outside_start_window`，以退出碼 1 結束，unit 記為失敗。不帶
  `--scheduled` 的手動執行仍回報 `skipped`，退出碼為 0。
  `TimeoutStartSec=76min` 從 service 啟動起算，涵蓋兩階段、等候與收尾。
  準備階段最長 65 分鐘，20:35 前完成雙掃描一致性檢查、bundle 與索引驗證，
  並確認 standby 完全就緒。20:40 UTC 開始五分鐘切換窗口。重新確認 standby，
  20:43 前才允許切換，20:44 前經 Service 驗證版本、catalog manifest 與
  具認證的 `/readyz`，保留最後一分鐘撤回。部署、實機測試及其他共用 writer
  的操作一律避開 19:25 UTC 至 20:48 UTC 前，涵蓋啟動前五分鐘緩衝
  及遲啟 service 的 systemd 啟動逾時。
- 排程結果 `deferred`（退出碼 0）代表延至下次排程。原因
  `prepare_deadline` 表示準備超時或剩餘時間不足以完成下一批向量，
  `promotion_window_missed` 表示錯過仍能保留驗證與撤回預算的切換時間。
  原路由持續服務，辦公室 heartbeat 仍會獨立探測網站。確認現役路由後，
  將失敗候選記為 `previous` 並縮至零副本，等候 Pod 終止並釋放 requests。
  `idle_api` 記錄縮減結果（`ok`、`failed` 或 `skipped`）。若輸出
  `candidate_scale_down_error`，檢查副本數與 refresh 權限。下次建立候選前
  會重試失敗的縮減並清除舊 standby。成功切換後，原現役 refresh slot
  維持暖機，直到下次清除。重複延後時，檢查
  journal 的 `stage` 及來源、建索引或冷啟耗時，再確認現役健康。
  One deferred night stays quiet. Two in a row raise the
  [nightly refresh alert](operations/alarms.md#depositar-k3s-refresh).
  The journal's `capacity` field records free CPU, memory and GPU and the
  candidate's requests. When the scheduler capacity read fails, refresh exits
  with status `scheduler_capacity_unavailable` and the exception class, before
  updating the journal or catalog cache. The active slot stays routed.
- 安裝後看前兩次排程 refresh 的結果，確認都成功，而且搜尋仍走正式路由。
- 如果留下 `pending`，保持排程停用並從相同 checkout 執行
  `python3.13 -I -B scripts/depositarai.py k3s-refresh "$REFRESH_CONFIG" --rollback`。
  原 API 若為零副本，先啟動並驗證它，再切回路由。
  清除 `pending` 前須確認 Service 只有原 API endpoint，且原 release、
  manifest 與具認證的 readiness 皆通過。

## 資料重用與配方變更

The nightly refresh copies the vectors of datasets that didn't change. See
[Reuse catalog data](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CATALOG_CACHE.md)
for what it checks.

Metadata builder 或資料配方變更時，需要新 catalog、重新匯入及建立向量。
既有 state 的 metadata 基準若無法通過當前來源校驗，`--snapshot` 也不會繞過它；
先保留原始快照、收據與服務，安排隔離資料準備及部署交接。
目前命令不會自動遷移這種基準，也不會更新或回退現役 catalog。

已完成的資源摘要可在原計畫與抽取身分不變時沿用。

<a id="k3s-withdrawals"></a>

## 撤下不再公開的資料

Share one mutable eligibility ConfigMap across all k3s API generations.
Set `inputs.eligibility` to that object. Before enabling the writer, preserve
and validate any existing `withdrawn.json`. On a fresh object, have the
deployment operator seed the key with the bytes from
`depositarai.eligibility.encode(0, {})`. Set `eligibility.writer` to the existing
refresh kubeconfig identity. Verify it can patch only the named eligibility
ConfigMap and has the existing read access for route verification.

The [last step of a release](#k3s-release-transaction) installs the visibility
service and timer beside those of the refresh, with the same Python and
settings. The timer runs every hour at minute 05 UTC. To turn it on for the
first time, start `depositarai-k3s-visibility.service` once as the refresh
account. If that check succeeds, enable the timer. Then enable
`scrapeEligibility` in the observability release and set the product chart's
`eligibility.metricsNamespace` and `eligibility.metricsRelease` to that
release's namespace and name. Verify both gauges in Prometheus and the
three-hour freshness rule in Grafana.

Run the manual commands in the checkout of the live release, as the refresh
account. Set `refresh_config` to its private config file.

```sh
python3.13 -I -B scripts/depositarai.py k3s-visibility "$refresh_config" withdraw-dataset --dataset-id "$dataset_id"
python3.13 -I -B scripts/depositarai.py k3s-visibility "$refresh_config" restore-dataset --dataset-id "$dataset_id"
```

A manual withdrawal requires a UUID in the routed catalog. It is sticky
until restored. A restore deletes the entry so the hourly check can
withdraw it again if the source is still private. In either direction, wait
for the eligibility digest in the routed private `/v1/version` to match the
command output, then verify search and overview. This needs no Pod restart.

For a stale alert, check the timer and its last result with
`systemctl --user list-timers depositarai-k3s-visibility.timer` and
`journalctl --user -u depositarai-k3s-visibility.service`. Check the shared
ConfigMap's keys against the routed API and verify the upstream source before
rerunning the service. If the list is malformed, preserve the bad bytes
privately and restore the last verified canonical list. Disable the
visibility timer during rollback and keep the ConfigMap mounted.

[Dataset freshness and withdrawal rules](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/DATA_FRESHNESS.md)

<a id="catalog-daily-refresh"></a>

## 每日更新 catalog

來源資料在 catalog 重建並切換後可供查詢。請參考 [k3s refresh 排程](#k3s-refresh-retention)。

After a refresh with the result `refreshed` or `unchanged`, the catalog is also
written to `cache/download/catalog.sqlite.gz` in the refresh root. The website
offers it as `/catalog.sqlite.gz`, for people who query it with their own tools
or with the skill in `skills/ckan-catalog`. The file leaves out datasets that
are on the withdrawal list. When that list changes, the visibility command
deletes the file before it stores the new list, and then writes a new file.

Writing it comes last, so the refresh still counts as successful if it fails.
The log then has `k3s_refresh_catalog_file_failed`. With `TimeoutError`, it was
20:44 UTC or later, and systemd would soon have stopped the refresh. After a
failure there is no file, and the address answers 404.

`cache/download/made-from` records the catalog and the withdrawal list that the
file was made from. The hourly visibility check compares this with the present
state, and writes the file again if it is missing or doesn't fit. If the check
can't read the present state, it deletes the file.

`web-nginx` mounts only the folder `cache/download`, because the rest of the
cache names contact persons. Set the volume once, in `ARGS` of a
[release](#k3s-release-transaction). `CACHE_CLAIM` is the `cache_claim` of the
refresh settings. The release creates the folder.

```sh
make release ARGS="$SITE --set-string inputs.catalogDownload=$CACHE_CLAIM"
```

The file has what the site publishes, and what the refresh read from CSV and
PDF files. Contact persons, e-mail addresses and the phone numbers that the
command recognises are left out. Names in descriptions and documents stay,
because authors are part of a record. Whoever wants a correction asks the
publisher of the dataset. What changes or disappears at the source is changed
or gone in the next night's file.

The same command turns the saved records of any CKAN site into such a file,
without contents of files:

```sh
PYTHONPATH=src python3.13 -m depositarai.catalog.export records.jsonl --site https://ckan.example.org
```

<a id="another-ckan-site"></a>

## Use another CKAN site

The address and the names of the site stand in `src/depositarai/site.json`. For
another site, write a file like this one. All five keys are required:

```json
{
  "address": "https://ckan.example.org/data",
  "name": {"zh": "開放資料", "en": "Open Data"},
  "filter": "organization:parks",
  "types": ["info"],
  "fields": {"keywords": "keywords.en", "start_time": "coverage_start"}
}
```

| Key | Meaning |
| --- | --- |
| `address` | Everything before `/dataset/` in the site's links. Only `https` with a host name, and a path if the site has one |
| `name` | The name on the Chinese and the English page. Texts for the models use the English one |
| `filter` | A CKAN filter with one field and one value, for a part of the site. `""` takes everything. The catalog takes at most 10,000 datasets |
| `types` | Other values of the site's `type` field that count as a dataset. `[]` for none |
| `fields` | Our field, and the path to the site's field with the same meaning. A path can go through objects, lists and `extras` |

These fields can be named: `title`, `notes`, `remarks`, `keywords`, `language`,
`data_type`, `start_time`, `end_time`, `created_time` and `spatial`. A person has
to check that the meaning fits. Three rules apply to a named field, even if the
site uses the same name:

- One text counts as a list with one entry, and an empty text as no value.
- A date keeps the year, month and day.
- The year 1 means that there is no date.

Give the file to the chart with `--set-file site=site.json`. Commands on the
host read its content from the variable `DEPOSITAR_SITE`:

```sh
DEPOSITAR_SITE=$(cat site.json) python3.13 -B scripts/depositarai.py sync ...
```

Both must get the same file. The API refuses a catalog whose links belong to
another address. A wrong file stops every program at the start, and the message
names the wrong key. After any change in the file, give `sync` a new, empty cache
folder. It refuses the old one, because the records in it were read with the old
file.

The nightly refresh and the hourly visibility check run as systemd units, and
they need the variable too. `make release` writes these units without it, and
replaces changes made by hand. This is open work in
[#1239](https://github.com/ThreeMonth03/depositarAI/issues/1239).

A record that the catalog can't read is skipped, for example because it is too
large or has too many tags. The
[receipt](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md)
counts such records and says why. If there are more than 5 and more than 2 % of
all records, the download stops, because the table probably misses a field. A
record that isn't public always stops it. CKAN doesn't show such records to
anonymous readers, so something is wrong at the source.

Known limits:

- Places are known only for Taiwan, and the example searches on the home page
  are written for depositar.
- The page is built with the name depositar, so visitors of another site see it
  for a moment while the page loads.
- Dataset IDs must be in lower case, as CKAN itself creates them. The product
  asks for a dataset by its ID in lower case, so other IDs aren't supported.
- A named field takes the place of a field that the site itself calls the same.
  The site's own value is then gone, also from the file at `/catalog.sqlite.gz`.

<a id="catalog-cpu-budget"></a>

## 線上推論與 catalog 批次的 CPU 預算

k3s 由 chart 為每個工作負載設定 CPU 與記憶體的 requests 和 limits。發行前的排程
容量檢查見[發行前的檢查](#k3s-release-refusals)。
查詢 embedding 使用 `keep_alive=-1`，readiness 會驗證模型並實際執行向量查詢。
270M 參數的 Q8 權重約 0.3 GB，另有推論緩衝區與程序開銷。chart 為
`filtered-embedding` 設定的記憶體 request 與 limit 都是 8 GiB。

<a id="ai-concurrency"></a>

## AI 搜尋併發

k3s 在 Helm values 的 `aiConcurrency` 區塊設定下表五個欄位，做法見
[k3s AI 搜尋併發](#k3s-ai-concurrency)。省略整個區塊或個別欄位時，採用下表的預設值。

| 欄位 | 預設 | 允許值與作用 |
| --- | --- | --- |
| `max_inflight_turns` | 1 | 1–4。單一 API worker 可同時處理的 AI 搜尋輪次，由 `SEARCH_API_TURN_SLOTS` 傳入。 |
| `scope_slots` | 1 | 1–2。範圍判定的 API 槽數，由 `SEARCH_API_SCOPE_SLOTS` 傳入。 |
| `answer_slots` | 1 | 1–2。規劃、重試、翻譯與摘要共用的 API 槽數，由 `SEARCH_API_ANSWER_SLOTS` 傳入。 |
| `scope_ollama_parallel` | 1 | 1–2。scope 容器的 `OLLAMA_NUM_PARALLEL`。 |
| `answer_ollama_parallel` | 1 | 1–2。answer 容器的 `OLLAMA_NUM_PARALLEL`。 |

每個模型的 API 槽數須小於或等於對應的 Ollama 平行度。重排與 CPU embedding 各有
固定一個模型槽。單一網路最多可等待一輪，全域最多四輪，其中一個等待位保留給私有請求。
同一客戶端同時只能有一輪執行或等待。入口等待最多 30 秒，計入輪次的 120 秒總期限。
可降級的忙碌請求依既有規則走純搜尋，純搜尋全域最多同時執行兩輪，公開請求最多佔一輪。
其餘忙碌請求回 429 與 `Retry-After`。入口與 session 的配額沿用既有政策。
BFF 最多並行送出 10 筆上游輪次，足以容納四個執行位與四個等待位，API 保持單 worker
及 16 條 HTTP 併發上限。摘要保持一輪一次並使用既有短等待隊列。

模型每次交換各自取槽。競爭時，來源網路輪轉，網路內依到達順序，私有請求也有服務機會。
Readiness 成功快取維持 30 秒，並行檢查共用一次後端探測，後端期限 25 秒。
單輪設定沿用原本的入場優先位。開啟多輪後 readiness 有獨立請求位，等候共用的
embedding 槽最多四秒。連續探測會與已等待的請求交替。
提高任一 API 併發值後，API 事件紀錄會以 `model_exchange` 分別記下模型槽的
`queue_ms` 與 `service_ms`。用 `request_id` 對應既有輪次事件的端到端時間。

取消時會移除等待者。API 槽數均使用預設值時，交換逾時即釋放模型槽，下一輪仍可
入場，並可能在 Ollama 內等待。提高任一 API 併發值後，已送出的交換會保留模型槽，
最多多讀五秒以取得終止回覆。重排會發出取消訊號並繼續讀取回覆；Ollama 使用非串流
回覆確認完成。

若終止回覆仍未確認，只有該次交換的槽維持佔用，期滿後等候者自動取得空出的容量。
範圍判定與回答依該請求的 `num_predict`，以每秒一個 token 加上 30 秒前置處理時間
估算保留上限。例如 64 tokens 保留 94 秒，2,048 tokens 保留 2,078 秒。重排與
embedding 保留 30 秒。API 記錄 `model_completion_unconfirmed`、`role` 與
`hold_seconds`，預設單槽設定的 `hold_seconds` 為 0。

調校從單槽開始。在核准的測試站維護時段先逐步提高 `max_inflight_turns`，
保留每模型一槽，
量測管線交錯的效益。再依 VRAM、模型常駐和延遲驗收，逐一調整各 runner 的 Ollama
平行度及對應 API 槽。在 release 切換期間，讓多輪設定只服務一個有效 API；
程序內的槽數無法跨 worker 或 replica 統計。調回單槽時先降低 API 模型槽數，
再降低 Ollama 平行度與在途輪次。

<a id="k3s-ai-concurrency"></a>

### k3s AI 搜尋併發

在 Helm values 的 `aiConcurrency` 區塊使用上表相同的五個欄位、預設值與範圍。
`conversation-api` 接收三個 API 槽數，scope 與 answer 各自接收 Ollama 平行度。
所有欄位維持 1 時，產生的工作負載設定與原設定相同。

| 設定 | k3s 來源與現行行為 |
| --- | --- |
| 在途輪次、scope 與 answer API 槽 | `aiConcurrency`，各預設 1。重排與 embedding 的槽及 readiness 優先序由 API 程式維持。 |
| Ollama 平行度與等待線 | scope 和 answer 的 `OLLAMA_NUM_PARALLEL` 由 `aiConcurrency` 控制。Ollama 的 `OLLAMA_MAX_QUEUE`、`OLLAMA_MAX_LOADED_MODELS` 都維持 1，scope 和 answer 保持常駐。 |
| 模型 context | 請求政策明確傳送 `num_ctx`，scope 為 4,096，規劃、翻譯及摘要用的 answer 為 16,384。維持同一政策以比較延遲、品質和每卡 VRAM。 |
| 公平隊列、入場及降級 | 由現行 API 與 BFF 程式執行。沿用前節的等待位、期限、公開與私有保留位，以及純搜尋與摘要上限。 |
| 配額 | BFF 及 session store 執行站內 session 與輪次上限。入口的訪客、來源網路及全站配額與時間窗，由既有入口設定和 quota Redis 執行。用實際核准的入口設定核對各層配額。 |

先留存同一路由、catalog 和模型的單使用者基線。使用 Helm 原子升級，一次提高
在途輪次，或成對調整一個 runner 的平行度與 API 槽數。每次驗證有效路由、
工作負載差異及未納入變更的 Pod 身分。scope 和 answer 使用 Recreate，
調整對應 runner 時須預留重載及暖機時間。以實際路由指向的 API 工作負載為準。
如果 refresh 已切到另一個 catalog slot，先取得符合該 slot 的維護及回復方案。
保留升級前的 Helm revision，驗證失敗即回退並確認入口恢復。

**五個欄位目前全部維持 1。** 在測試站的 GPU 上把槽數調成 2 之後，同一張卡上的請求
會互相分攤運算，每一輪都變慢，四個人同時搜尋時反而有更多人等不到完整回答。要讓更多
人同時得到完整回答，需要更多 GPU，調高槽數沒有用。換硬體之後，依本節的程序重新量測
再決定。

