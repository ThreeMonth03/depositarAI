# Change a running site by hand

This page is for operators of a site that is running. Normally, [a release](release.md) or
[`install`](install.md) changes the site, and checks what it does. The steps here are for the cases
in which that isn't possible or takes too long.

## Restart one part

**The search API needs another way.** After the first nightly refresh, it runs as
`conversation-api-<slot>`, which Helm doesn't know, and the commands below do nothing for it. [Show
the maintenance page](release.md#show-the-maintenance-page), and delete its Pod. The cluster starts a
new one, and until it is ready, no search works. Don't do this during [the nightly
refresh](../operations.md#what-runs-when):

```sh
kubectl --namespace "$SITE_NAMESPACE" delete pod --selector app.kubernetes.io/component=conversation-api
```

For every other part, do [all steps before a
repair](recovery.md#before-you-repair-something), with the lock on the refresh root.

**Stop if** one of these is true, and do a release instead:

- The newest line of `helm history` doesn't say `deployed`.
- `refresh.slot` in its values, the slot in the record of the refresh and the slot that the
  Service `conversation-api` names aren't all the same.
- The node has no room for a second Pod of this part.

Set `INCUMBENT_CHART` to the path of the chart that is installed. This is `deploy/k3s/chart` in a
checkout of the commit that runs. Set `DEPLOYMENT` to the part, for example `web`, and `PART` to the
same name. Only the listener has two names: `DEPLOYMENT=office-origin` and
`PART=frontMachineListener`.

```bash
nonce=$(date -u +%Y%m%dT%H%M%S%NZ)
helm upgrade "$HELM_RELEASE" "$INCUMBENT_CHART" --namespace "$SITE_NAMESPACE" \
  --reuse-values --set-string "restartNonce.$PART=$nonce" \
  --server-side=false --rollback-on-failure --wait --timeout 5m --history-max 10 &&
  kubectl --namespace "$SITE_NAMESPACE" rollout status "deployment/$DEPLOYMENT" --timeout=5m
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
source scripts/ci/install/tools.env
slot=$(kubectl --namespace "$SITE_NAMESPACE" get service conversation-api --output json |
  jq -r '.spec.selector["depositarai-catalog-slot"] // ""')
helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq --arg slot "$slot" 'del(.cpuOnly, .inputs.fixtureCatalog)
    | .refresh.slot = $slot' >"$values"
helm template "$HELM_RELEASE" "$INCUMBENT_CHART" --namespace "$SITE_NAMESPACE" \
  --kube-version "$k3s_schema_version" --values "$values" >"$manifest"
helm get manifest "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" |
  diff --ignore-blank-lines - "$manifest"
kubectl diff --namespace "$SITE_NAMESPACE" -f "$manifest"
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
helm upgrade "$HELM_RELEASE" "$INCUMBENT_CHART" --namespace "$SITE_NAMESPACE" \
  --reset-values --values "$values" \
  --server-side=false --rollback-on-failure --wait --timeout 5m --history-max 10
```

Then [finish as after a repair](recovery.md#when-you-are-done).

## Go back by hand

Use this when the release command fails or the previous chart needs its own
settings. Choose the revision of that chart, with its original values. Helm keeps the last ten revisions, and each
way back counts as one too. If [`install`](install.md) had to remove the programs, for example after
a certificate had ended, Helm knows only the revisions since then.

1. **Prepare.** Do [all steps before a repair](recovery.md#before-you-repair-something). Keep the
   lock until the record of the refresh is correct. Turn off the timer of the hourly check too, with
   `as_refresh systemctl --user disable --now depositarai-k3s-visibility.timer`.
2. **Choose the revision.** `helm history` lists them. Set `GOOD_REVISION` to its number, and look
    at what is in it and at what runs now:

    ```sh
    helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision "$GOOD_REVISION"
    helm get manifest "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --revision "$GOOD_REVISION"
    kubectl --namespace "$SITE_NAMESPACE" get service conversation-api -o yaml
    as_refresh python3 -B -m depositarai.operations.deployment.release.preflight --active-refresh-slot "$REFRESH_ROOT"
    ```

    Set `GOOD_API_IMAGE` to `images.conversation-api` in the values, `GOOD_COMMIT` to
    `sourceRevision`, and `ACTIVE_SLOT` to the slot that the last command prints. Set `SEARCH_API` to
    `conversation-api` if the slot is `first` or `seed`, and to `conversation-api-$ACTIVE_SLOT`
    otherwise. Write down both UIDs that this prints, because step 5 compares them:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" get service/conversation-api \
      "deployment/${SEARCH_API:?}" -o custom-columns=NAME:.metadata.name,UID:.metadata.uid
    ```

    **Stop if** one of these is true:

    - The Service `conversation-api` has another selector in that revision than now. Compare all its
      lines, not only the slot.
    - Its `depositarai-catalog-slot` isn't `ACTIVE_SLOT`, or the last command prints no slot.
    - The API container in that revision has another image than `GOOD_API_IMAGE`.
    - The models, the index or the volumes of Redis don't fit that revision any more.
    - Its values have no `operator` and the [deletion contact](recovery.md#check-the-deletion-contact)
      is missing. Put the entry back first.

    Then release the older commit, or [repair the
    refresh](recovery.md#finish-an-interrupted-refresh) first.

3. **Put the search API back,** if the slot is neither `first` nor `seed`. Helm doesn't know this Deployment, because
    the refresh made it. Look for the revision with `GOOD_API_IMAGE`. If there is more than one, take
    the one whose commit is `GOOD_COMMIT`:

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
    helm rollback "$HELM_RELEASE" "$GOOD_REVISION" --namespace "$SITE_NAMESPACE" \
      --server-side=false --wait --timeout 10m
    ```

    The newest line of `helm history` must say `deployed`, and `helm get values` must show
    `GOOD_COMMIT` as `sourceRevision`.

5. **Check the search API.** Wait with `kubectl rollout status` for the Deployment in `SEARCH_API`.
   It must run `GOOD_API_IMAGE`, and `readyReplicas` must be as large as `spec.replicas`. The last
   command of step 2 must show the same two UIDs as before.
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
   check](alarms.md#read-both-checks) of the machine in front. It must say `ok`.
9. Give back the lease, and leave the timers off until there is a corrected version, as in the last
   two steps of [Go back](release.md#go-back).

**If a step fails, show the page again, and leave the timer off.**

Don't delete the volumes of Redis on the way back. If a Redis doesn't start, [Messages and
codes](messages.md#a-line-in-a-log) explains the line in its log.
