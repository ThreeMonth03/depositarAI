# Alarms

An e-mail from Healthchecks brought you here. `DOWN` in the subject means that an alarm has begun,
and `UP` that it is over. After that comes the name of the alarm. For each one, this page says what
it means, whether it is urgent, what to type first, and what to do if that doesn't help. [Look after
the site](../operations.md#an-alarm-came) lists them all by urgency.

## What to do first

1. Open the site and search for something. Then you know what visitors see.
2. If somebody has released or repaired something in the last 24 hours, call that person before you
   change anything. If nobody answers and visitors see something wrong, go on.
3. Look at the clock, and change nothing on the host while the nightly refresh runs. This is between
   19:25 and 20:48 UTC, which is 3:25 to 4:48 in Taiwan, unless your site has [another
   start](nightly-refresh.md#choose-when-it-starts). If visitors see something wrong, [show the
   maintenance page](open-to-visitors.md#shut-visitors-out-at-once) and wait until it has ended.
4. Go to the section with the name of your alarm. The command after **First** is the first one to
   type: on the [machine in front of the site](machine-in-front.md) for `depositar-office-vm`, and
   on the machine of the site, here called the host, for all others. On the host, run [`site`](../operations.md) first.

## Checks from outside

Every five minutes, the machine in front opens the website. The host looks at how the last nightly
refresh ended, how long its certificate or token is valid and how much room is left on the disks.
Healthchecks gets all four results and a sign of life from Grafana.

### depositar-office-vm

This check opens the site through the machine in front. Its name says `vm`, but the machine doesn't have to be virtual.

**What it means.** The machine in front couldn't open the health page, the home page,
a script or a style. A certificate may be unreadable, expired or due within seven days.
The check runs on this machine itself, so it doesn't see a fault between the visitors and it.

**Is it urgent?** Yes. Visitors may be unable to use the site.

**First,** log in to the machine in front with an account that may use `sudo`, and read what the
last checks have found. There is a new line every five minutes:

```sh
check=website
sudo journalctl --no-pager -n 3 _SYSTEMD_USER_UNIT="depositarai-heartbeat@$check.service"
```

A certificate code can end in a role such as `vm_client`. Use it to find the file.

| `code` | What to do |
| --- | --- |
| `ok` in the last line | It was short, and `UP` comes by itself. |
| No line from the last ten minutes | The machine or the timer was off, and the website may be well. [Turn the timer on](open-to-visitors.md#set-up-the-checks-from-outside). |
| `health_failed`, `homepage_failed` or `asset_failed` | The website answers, but not with a working page. If you see the maintenance page, first [find out why](#why-is-the-maintenance-page-on). If somebody has released in the last 24 hours, [go back](release.md#go-back). Otherwise, begin with step 2 below. |
| `warning:tls_certificate_expiring` | The named certificate has more than 7 days and at most 21. [Renew it](machine-in-front.md#renew-the-certificates). |
| `tls_certificate_expiring`, `tls_certificate_expired` | At most 7 days remain. [Renew it now](machine-in-front.md#renew-the-certificates). |
| `tls_inventory_missing`, `tls_inventory_invalid`, `tls_inventory_unreadable` | Check `EDGE_TLS_VM_DIR`, the `current` link and the timer's access to the folder. |
| `tls_certificate_missing`, `tls_certificate_invalid`, `tls_certificate_unreadable` | Check the named file, its contents and permissions. [See the file names](machine-in-front.md#renew-the-certificates). |
| `KeyError`, `ValueError`, `ImportError`, `ModuleNotFoundError`, `FileNotFoundError`, `PermissionError` | Check the [settings and checkout](open-to-visitors.md#set-up-the-checks-from-outside). |
| `StalledError`, `TimeoutError`, `IncompleteRead`, `JSONDecodeError` | Check the response of the site and the connection below. |
| `ConnectionRefusedError`, `gaierror`, `RemoteDisconnected`, `ConnectionResetError`, `SSLError` | Check the address and connection below. |
| `SSLCertVerificationError` | [See whether the certificate of the address has ended](certificates.md#see-what-expires). |
| Another name of an error | Nothing answered in time, or the answer was cut off. Go on below. |

**If that doesn't help,** find the place where the way ends:

1. **The proxy on the machine in front:**

    ```sh
    docker ps --all --filter name=depositar-office-edge
    ```

    `STATUS` must begin with `Up`. If it doesn't, start the proxy with `docker start` and the name
    from the last column. If it ends again, `docker logs --tail 20` with this name shows why. If
    the list is empty, [set up the machine
    again](machine-in-front.md#set-up-the-machine).

2. **The tunnel,** if the machine in front uses [one](tunnel.md). Look at it on the host, with the
    account that runs it. `ls /var/lib/systemd/linger` lists the accounts that it can be:

    ```sh
    systemctl --user is-active depositar-edge-tls-reverse.service
    ```

    This must print `active`. If it doesn't, `systemctl --user restart` with the same name starts
    the tunnel again, and `journalctl --user -n 20 -u` with it shows why it ended. You can start the
    proxy and the tunnel at any time, also during the refresh.

3. **The programs on the host.** If the machine in front shows its own error page with 502 or 504,
   the host doesn't answer. That page says **Service temporarily unavailable**. If the host was off,
   do [After a restart of the machine](recovery.md#after-a-restart-of-the-machine). Otherwise, find
   [the Pod that isn't ready](#search-workload-has-unready-or-missing-pods), above all
   `office-origin`, `public-edge` or `web-nginx`.

#### Why is the maintenance page on?

Leave it on until you know. Look at `Public entry` in [`site`](../operations.md) first. If it is
`closed`, the switch of the entry is off, usually after `entry close`. Find out why, and then [open
it again](#close-or-limit-the-entry). Otherwise, a file on the machine in front shows the page. Compare
its time with the release time from `site` and with the last restart:

```sh
ls -l "$EDGE_TLS_VM_DIR/maintenance"    # on the machine in front: who has put it there, and when
uptime --since                          # on the host: when it started
```

After a restart, [these checks](recovery.md#after-a-restart-of-the-machine) come first. After a
repair or a release, ask the person who did it. If you reach nobody, do [the checks after a
repair](recovery.md#when-you-are-done), and only then take the page off.

### depositar-k3s-refresh

**What it means.** The nightly refresh didn't do its work, or it waits for you. The searches
normally use the catalog from before. [`site`](../operations.md) shows its date.

**Is it urgent?** Today, also if the searches work. Before the next refresh starts,
[see whether a slot is still
`pending`](recovery.md#finish-an-interrupted-refresh). With one, no refresh and no release starts,
and the hourly check can only take datasets out if both slots use the same list. You can still take
out a dataset by hand, as long as the command can tell which slot serves the searches.

**First,** read **Last refresh** in `site`. If it paused, follow **Reason**.
[Did the nightly refresh work?](../operations.md#did-the-nightly-refresh-work)
shows how to read the log.

**If that doesn't help,** the e-mail has a `code` at its end:

| `code` | What to do |
| --- | --- |
| `refresh_space` | The disk has no room for a new catalog. `next_step` in the result says how much is missing. [Make room](nightly-refresh.md#make-room-on-the-disk) before the next night. |
| `refresh_failed` | The last run failed, or it waits for you. [These tables](nightly-refresh.md#see-whether-it-worked) have the reasons. |
| `refresh_catalog_file_failed` | The refresh couldn't write the [file for downloads](nightly-refresh.md#offer-the-catalog-as-a-file). It tries again every hour. If it goes on, look at the space on the disk. [`site`](../operations.md) says since when. |
| `files_reader_failed`, `files_reader_not_started`, `files_source_refused`, `files_step_failed` | The reading of files has stopped early for three nights. The word after `files_` is the [reason of the last night](nightly-refresh.md#files-of-new-datasets). [`site`](../operations.md) says since when. |
| `refresh_overdue` | No run has ended for 26 hours. If `site` shows `interrupted`, the last one was cut off, so [see whether a slot is `pending`](recovery.md#finish-an-interrupted-refresh). An overdue run is normal if you turned the timer off last night or [changed its start](nightly-refresh.md#choose-when-it-starts), and also [after a way back](#dataset-visibility-check-stale) to an older version. Otherwise, look at the timer with `as_refresh systemctl --user --timestamp=utc list-timers --all`. If its next run isn't at the time in `refresh.start`, or at 19:30 UTC without this setting, [install it again](release.md#finish). If `install` made your site, start `install` again instead. |
| `refresh_stale` | No run has worked for 50 hours. Read `reason` of each night. |
| `refresh_unavailable` | The file with the result is missing or damaged. If the log says `k3s_refresh_status_write_failed`, the refresh couldn't write it. See that [its folder](nightly-refresh.md#the-folder-for-the-result) belongs to the account of the refresh. |

A run by hand doesn't end this alarm. Only the next good night does.

### depositar-refresh-certificate

**What it means.** The refresh account's certificate or token ends soon, or the last check is missing or too old.

**Is it urgent?** Today, even if the refresh worked. An expired credential stops the refresh.

**First,** look up the code:

| Code | What to do |
| --- | --- |
| `ok` | The last check found more than 30 days left. |
| `refresh_token_expiring` | At most 30 days remain. [Renew the token](nightly-refresh.md#renew-a-token). |
| `refresh_token_expiry_unknown`, `warning:refresh_token_expiry_unknown` | Ask the issuer for the date and [renew the token](nightly-refresh.md#renew-a-token) in time. |
| `refresh_token_unsafe_mode`, `warning:refresh_token_unsafe_mode` | Other accounts can access the token file. As its owner, set its mode to 0600 and repeat the preflight. |
| `refresh_certificate_expiring` | It has at most 30 days left. [See its date and renew it](k3s-update.md#4-see-that-it-worked). |
| `refresh_certificate_unavailable` | Check the last run. If it ended over 26 hours ago, check the timer. Otherwise [check the kubeconfig](nightly-refresh.md#check-it-without-running-it). |

The alarm ends after the next night, because only a scheduled refresh writes down the date.

### depositar-disk

**What it means.** A disk is nearly full or the host couldn't check it. At 80% used,
`disk_index_blocks` means the index is short of space and `disk_index_inodes` means it can
take few more files. For each shortage on a shared disk, the code names the first folder.

**Is it urgent?** Act today. A full disk can stop searches or the next refresh. If all codes
end in `_warning`, act in the next few days. On the image disk, the check warns at 75% used
with `disk_images_blocks_warning` or `disk_images_inodes_warning`. If a fault follows a warning,
you get a recovery message and then a new alarm for the fault. The alarm ends below 75% used on the
image disk, and below 80% on every other one.

**First,** run `python3 scripts/depositarai.py site` on the host. The line `Disk` gives the same codes as the
[check above](#depositar-office-vm) with `check=disk`. The code names the folder. Read each code if there are several:

- `site` is the folder in `HEARTBEAT_STORAGE`. `index`, `sessions`, `quota` and `cache` are in it.
- `k3s` is the folder with the database of k3s.
- `images` is the folder with the images.
- `status` is the folder with the result of the nightly refresh.
- `models`, `catalog`, `dictionary`, `build` and `private` name folders of the site.
  A separate refresh keeps `cache` under `REFRESH_ROOT`.

| Code | What to do |
| --- | --- |
| `disk_config` | Check the absolute path in `HEARTBEAT_STORAGE` and remove symbolic links from it. |
| `disk_<folder>_blocks`, `disk_<folder>_inodes` | Free space or remove unneeded files on that disk. |
| `disk_images_blocks_warning`, `disk_images_inodes_warning` | Make room before the next import. |
| `disk_<folder>_readonly` | Check the disk and its mount. |
| `disk_<folder>_timeout`, `disk_<folder>_unavailable` | See whether the folder exists and its disk is mounted. The account of the timer must be able to enter the folders of the site and `status`. It doesn't need this for `k3s` and `images`. But if another disk is mounted inside their folders, only root can measure it. Then watch that disk yourself. |

**If the disk holds images,** pause imports and releases until you [make room](recovery.md#the-disk-with-the-images).
For `inodes`, use `df -i` on the folder and look for many small files.

Watch network folders yourself. The check skips them and reports `disk_images_unavailable`
if the image store is on one. If a disk wasn't mounted after a restart, its empty folder
looks healthy. Without its index the site doesn't start, and `check=website` tells you.

<a id="read-both-checks"></a>

### Read the four checks

Do this after a release, a repair or a restart. On the machine in front, use the commands of
[depositar-office-vm](#depositar-office-vm). On the host, use the same ones three times, beginning
with `check=refresh`, with `check=refresh-certificate` and with `check=disk`. Each time, wait for a
line that is newer than your work. It should end like this:

```json
{"check": "website", "code": "ok", "delivery": "delivered"}
```

| `delivery` | What to do |
| --- | --- |
| `delivered` | Healthchecks got the result. Read `code` above. |
| `rejected` | Check the Ping URL and the check name in Healthchecks. |
| `KeyError`, `ValueError`, `FileNotFoundError`, `PermissionError` | Check the URL file and its mode. Only you may read it. |
| Another error name | Check the connection to Healthchecks and the system certificates. |

Before you turn off a check or its timer on purpose, pause the check in Healthchecks.

### Grafana

**What it means.** Healthchecks has heard nothing from Grafana for 15 minutes. Grafana is down, or
it can't send.

**Is it urgent?** Today. The site itself goes on, but no other alarm of Grafana reaches you.

**First,** search on the site yourself. Then look at Grafana, with the [names in the
commands](../operations.md#names-in-the-commands) on the host:

```sh
kubectl --namespace "$OBS_NAMESPACE" get pods
kubectl --namespace "$OBS_NAMESPACE" logs --since 20m --tail=-1 \
  --selector app.kubernetes.io/component=grafana | grep -E 'level=(warn|error)'
```

**If that doesn't help:**

- If the Pod waits, `kubectl describe pod` says why. One reason is that the Secret with the ping key
  is missing.
- If the log says `Notify for alerts failed`, read `err=`. A time limit or a refused connection
  means that the way out is closed: compare `grafana.healthchecks.addresses` with [the list of
  Healthchecks](https://healthchecks.io/ipv4.txt). 404 means that the ping key is wrong.
- If all looks well, delete the Pod of Grafana, as in the last command of [Change the ping
  key](alarms-by-e-mail.md#change-the-ping-key).

### Log collection interrupted

**What it means.** For five minutes, Prometheus got no metrics from Alloy, which collects the logs,
or from one of the two Loki stores, which keep them. This is noticed even when nobody visits.

**Is it urgent?** Today. Until it is repaired, the alarms about server errors and plain results
can't reach you.

**First,** check the collector (`-alloy-`), the question log store (`-qa-`) and the access log
store (`-access-`). All three Pods should be ready:

```sh
kubectl --namespace "$OBS_NAMESPACE" get pods
```

**If that doesn't help,** `kubectl --namespace "$OBS_NAMESPACE" describe pod` with the name of the
one that isn't ready shows the reason. If all three are ready, read the log of Prometheus.

## Alarms about the search

### Search workload has unready or missing Pods

**What it means.** OpenSearch, the search API or a copy of the reranker hasn't been ready for two
minutes. `workload` in the e-mail says which one.

**Is it urgent?** Yes, if it lasts for more than some minutes. After a restart, it is normal for a
short time. The reranker can wait until the next working day: without it, the results keep the order
of the index and there is no summary. If the other copy still works, visitors usually only wait
longer. If its time runs out, the results are the same as without the reranker. A reranker whose
Deployment somebody deleted gives no alarm.

**First,** set the [names in the commands](../operations.md#names-in-the-commands) on the host, and
find the Pod that isn't ready. Then ask why it waits, and how the one before ended:

```sh
kubectl --namespace "$SITE_NAMESPACE" get pods
pod=    # its name
kubectl --namespace "$SITE_NAMESPACE" describe pod "$pod"
kubectl --namespace "$SITE_NAMESPACE" logs "$pod" --previous
```

| Code from `site` | What to do |
| --- | --- |
| `catalog_embedding_mismatch` | The index doesn't fit the embedding model or the version of the program. Start `install` or the release again, and the message says which of the two it is. **If it names two models,** look at the setting `identity.embeddingManifest`, and correct it if it is wrong. **If another version has built the index,** [go back](../operations.md#go-back) to that version. Only if this doesn't help, [make the catalog anew](update-the-site.md#make-the-catalog-anew), because nobody can search until that has ended. |

The end of the second output has the reason: no room, a missing image or volume, or a check that
fails.

**While [the nightly refresh](#what-to-do-first) runs,** only look, because a new `conversation-api`
Pod may just be starting. If visitors are affected, [show the maintenance
page](open-to-visitors.md#shut-visitors-out-at-once) until the refresh has ended.

**If that doesn't help:**

- If it began with a release, [go back](release.md#go-back).
- If a disk is full, [make room](recovery.md#full-storage).
- If all Pods are ready and the alarm stays, the monitoring can't read their state, so look at its
  own Pods.
- In all other cases, do [the steps before a repair](recovery.md#before-you-repair-something), and
    delete the Pod. The cluster starts a new one with the same data:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" delete pod "$pod"
    ```

    If the new one isn't ready after ten minutes, leave the maintenance page on. For
    `conversation-api`, if it began with a nightly refresh, go back to [the catalog of the day
    before](recovery.md#leave-a-wrong-catalog). For `opensearch-search`, the index may be damaged.
    While you [build it again](recovery.md#the-index-is-gone-or-damaged), nobody can search for
    [some hours](install.md#tested), so read the log with a second person first.

### Half or more of edge turn responses are 5xx

**What it means.** For two minutes, at least half of the recorded search responses at the entry
had a 5xx status. The entry counts HTTP responses even when the request never reaches the website.
At night, two such answers can be enough.

**Is it urgent?** Yes, if your own search fails too.

**First,** search on the site. If it fails, [list the Pods](../operations.md#is-the-site-well), and
look also at those of the models. If one isn't ready, go on as
[above](#search-workload-has-unready-or-missing-pods).

**If that doesn't help,** take the reference that a failed search shows, and [follow
it](#follow-one-request) to the part that failed.

### Many searches show only plain results

**What it means.** The answer model reads what a visitor wants, for example a year or a format. If
the site has a [question model](models.md#let-a-small-model-read-the-questions), that one reads the
first questions. In the last 30 minutes, at least three searches, and at least half of those that
need one of the two, had to do without it. The fallback uses words and meaning without planned
filters.

**Is it urgent?** Yes, act now. Visitors still get results, but worse ones, and it doesn't end by
itself if the model hangs.

**First,** read the reason in the e-mail. With `queue`, too many people searched at once: the line
was full, or the wait too long. With `planner`, the model gave no plan for the search. Then
count the plain results by cause. Run this on the host, with the [names in the
commands](../operations.md#names-in-the-commands):

```sh
kubectl --namespace "$SITE_NAMESPACE" logs --since 30m --tail=-1 \
  --selector app.kubernetes.io/component=conversation-api |
  jq -Rr 'fromjson? | select(.event == "turn" and .status == "degraded") | .cause' | sort | uniq -c
```

| Reason | What it means, and what to do |
| --- | --- |
| `BackendTimeout`, `BackendFailure`, `TimeoutError` | The model doesn't answer, or the search waited too long for its turn at the model. See below which one it is. |
| `waiting line full`, `waited too long`, `BackendBusy` | Too many people search at once. It ends by itself. |
| `client already admitted`, `network already waiting` | One visitor or one network sent several searches at once. It ends by itself. |
| `unreadable reply`, `refinement without a change`, `topic from elsewhere`, `refused beside titles` | The model answers, but the search can't use its plan. If you have just changed the model or its settings, go back to the ones before. |
| `unusable count` | The site searched the question as written because it had no usable search plan after a count. |
| Any other | Read the whole lines, and don't restart anything yet. |

**Before you restart a model, see whether its calls still end.** Start a new search yourself, and
then ask for another subject in the same conversation. Do both three times, because a single search
can also fail when many people search. Then list the last searches that needed a plan, the newest one
at the bottom. Each line has the result, the wait for the model, and the time that it worked, both
in milliseconds. A search that was cut off can lack a time:

```sh
kubectl --namespace "$SITE_NAMESPACE" logs --since 10m --tail=-1 \
  --selector app.kubernetes.io/component=conversation-api |
  jq -Rr 'fromjson? | select(.event == "turn" and .source == "api" and .model_calls.planner)
    | [.status, .model_calls.planner.queue_ms, .model_calls.planner.service_ms] | @tsv' | tail
```

| Your searches | The model doesn't answer if all three lines begin with | This model is in your settings under |
| --- | --- | --- |
| New searches | `degraded` | `models.question`, or `models.answer` if there is no such line |
| Follow-ups | `unavailable` | `models.answer` |

If one of the three begins with `ok`, the model still answers, and too many people search at once.
Don't restart it.

**If the model has an `address`,** it runs elsewhere, so look there whether it works. If that is
a service, see also whether your key is still valid, and whether your quota is used up.

**Only then, and only if the model runs in your cluster,** delete its Pod. The cluster starts
a new one. It takes some minutes until the model is in the GPU again. Until then, the searches that
need this model show plain results or fail, so this does harm if the model is well:

```sh
kubectl --namespace "$SITE_NAMESPACE" delete pod --selector app.kubernetes.io/component=answer-model
```

For the model under `models.question`, type `question-model` instead of `answer-model`.

### Model call overdue or completion uncertain

**What it means.** A model hangs or fails: one call is over 15 seconds past its limit, or two for the
same role failed within about five minutes. The API counts from zero after a restart, so failures around it
can be missed. Both model alarms use the
[visibility check's metrics](withdraw-a-dataset.md#prepare-the-list).

**First,** look at the role in **Search quality and use**. The [small monitoring](monitoring.md) has
no such dashboard. There, [open Prometheus](monitoring.md#see-that-it-works) and type the names below.
Compare `depositar_model_call_elapsed_seconds` with `depositar_model_limit_seconds`. If
`depositar_model_failed_total` rose, the API couldn't connect to the server, the server answered
with errors (5xx), or a complete reply came too late. If `depositar_model_unconfirmed_total` rose,
replies are missing. Read the server's log for that role.

**If it persists,** check an outside service's status and quota. For a local
model, [check its Pod](#search-workload-has-unready-or-missing-pods) and
restart it only if it has stopped answering.

### Model missing from GPU

**What it means.** Two checks in a row failed to confirm that a local answer, question or scope model
was entirely on the card with the expected context. A timeout counts as a failed check. A missing
sample when the API expects one also raises the alarm. An empty inventory is normal before use.

**First,** compare `size_vram` with `size` in `/api/ps` for that role.
Check `context_length` too. It should be 16384 for answer and question, and 4096 for scope.

**If it persists,** [check the card and its memory](models.md#choose-the-card-or-the-cpu).
Free space on the card or correct the placement, then check again.

## Alarms that leave you time

The alarm for the certificates of k3s itself is in [Update k3s](k3s-update.md#the-alarm).

### Product certificate source unreadable

**What it means.** The monitoring hasn't been able to read one certificate for five minutes. The
message names its Secret or its entry. The dates of the other certificates are still watched.

**Is it urgent?** Today. Until this is repaired, nothing warns you before this certificate ends.

**First,** check the name in `productHealth.secretNames` or `productHealth.edgeTargets`. For a Secret,
[this command](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#alarms-about-certificates-and-searches)
prints the right names. Check that it still holds a certificate. For an entry, check the address and port.
Then [see what expires](certificates.md#see-what-expires).

### Product certificate expires within 30 days

This is also for the alarm at 7 days.

**What it means.** A certificate of the site ends soon. The e-mail names its Secret or its address.

**Is it urgent?** At 30 days, do it in the next two weeks, because with 14 days or less left,
no release starts, and for the certificate of the index no nightly refresh either. At 7 days, do it
today.

**First,** [see what expires](certificates.md#see-what-expires), and then [renew
it](certificates.md#renew-a-certificate).

**If that doesn't help,** and the alarm stays after you have renewed it, the monitoring still looks
at the old Secret. [Give it the new name](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#alarms-about-certificates-and-searches).

### Dataset visibility check stale

**What it means.** Once an hour, a timer asks the source which datasets are no longer public, and
the search then leaves them out. This hasn't worked for three hours.

**Is it urgent?** Today. A dataset that was made private can still be found. If you know which one,
[take it out by hand](withdraw-a-dataset.md) now.

**First,** read the log of the check on the host:

```sh
unit=depositarai-k3s-visibility.service
sudo journalctl --since "6 hours ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

If the source doesn't answer, wait. If the log has nothing from the last two hours, the timer is off,
perhaps on purpose. Whoever [goes back to an older version](release.md#go-back) turns off the timers
of the refresh and of this check, and they stay off until a corrected version runs. So look at both
first:

```sh
as_refresh systemctl --user is-enabled depositarai-k3s-{refresh,visibility}.timer
```

**If both are `disabled`,** ask the person who released last. After a way back, don't turn them on.
[Take datasets out by hand](withdraw-a-dataset.md) until the corrected version runs. The alarm stays
until then.

**If nobody has gone back,** this turns the timer on:

```sh
as_refresh systemctl --user enable --now depositarai-k3s-visibility.timer
```

**If that doesn't help,** look for one of these in the log:

- `withdrawal_list_full`: the list of withdrawn datasets takes no more. [Take one out of
  it](withdraw-a-dataset.md#if-it-cant-be-taken-out).
- `anomaly`: too many datasets were missing at once, and the check changed nothing. If they are
  really gone, [accept it](nightly-refresh.md#accept-a-large-change).
- `k3s_visibility_blocked`: something stopped the check. `cause` says what, and [this
  table](withdraw-a-dataset.md#if-it-cant-be-taken-out) says what to do.

## Unusual traffic

### Public entry abuse signal

**What it means.** Somebody uses the site in a way that a person usually doesn't. `rule` in the
e-mail says how:

| `rule` | What the visitor did |
| --- | --- |
| `challenge` | 12 wrong answers to the browser check in 2 minutes |
| `invalid_pass` | An invalid pass, 12 times in 2 minutes |
| `quota` | 12 more searches in 2 minutes after the visitor's quota was used up |
| `unsafe_refusal` | 5 questions in 3 minutes that the search refused as unsafe |

**Is it urgent?** No. The entry has blocked this one visitor for 10 minutes. Others in the same
network can go on.

**First,** you don't have to do anything if it passes. If a visitor reports error 429, look in
**Access and abuse** for `abuse_block_started` with `rule=unsafe_refusal` in the last ten minutes. The
block can last longer than the refusal itself.

**If it doesn't stop,** [limit the entry](#close-or-limit-the-entry). If your own tests cause it,
write their address range into `abuse_allowlist` in `entryPolicy`.

### Sustained public entry admission rejections

**What it means.** For two minutes, the access log had 12 or more refused requests in each minute.
They came too fast or were too many at once. A class that opens the site together can do that. If
one visitor is refused often, the log keeps only a sample, so the real number can be higher.

**Is it urgent?** No, if it ends within some minutes.

**First,** open **Defenses by layer** in Grafana. Look at **Quota and rate denials by layer**.
The dashboard shows changes in cumulative event counts, including passed challenges.

**If it doesn't stop,** and one source causes it, [limit the entry](#close-or-limit-the-entry). If
they are real visitors, compare their number with the
[limits](../reference/limits.md#limits-for-the-speed).

### Close or limit the entry

Run these commands on the host, in a checkout of the version that the site runs, with the [names in
the commands](../operations.md#names-in-the-commands). Each one changes a switch, waits until the
entry has read it, and prints the new state, such as `Entry closed.` Nothing restarts.

**Close the entry.** The home page and all searches then answer with 503:

```sh
python3 scripts/depositarai.py entry close
```

**Open it again,** with the quotas from before, or the normal ones if the switch has none:

```sh
python3 scripts/depositarai.py entry open
```

**Limit the entry** to the smaller quotas in `entryPolicy.tightened_quotas`. If your settings don't
have these, the command changes nothing. `normal` in place of `limit` brings back the usual quotas:

```sh
python3 scripts/depositarai.py entry limit
```

**Make summaries wait for a click.** A summary can keep the answer model busy for up to 30 seconds.
With this command the page shows a button, and writes a summary only for visitors who press it.
A summary that has started is finished. `summaries-automatic` brings back the usual way:

```sh
python3 scripts/depositarai.py entry summaries-on-request
```

If a command prints `Check the public address and run the command again`, it couldn't see whether the
entry has read the change, so do that. With `The site folder is locked`, another program is at work,
for example the hourly check, which can take 21 minutes. If visitors can still get in and you can't
wait, [show the maintenance page](open-to-visitors.md#shut-visitors-out-at-once).

For planned work, use the maintenance page instead. It can say when you expect to be done.

## Follow one request

The page shows a reference such as `(Reference 5f0c9a4be1d2)` with an error, a refusal or a question
of its own, and below a search of which a part failed. These are the first 12 characters of the ID
of the request. **Email us about a missing dataset** writes them into the mail. The reference leads
to the question only while [the records are kept](visitor-data.md#what-is-kept-and-for-how-long). If
you have only the words of the question and the time, [find the question](visitor-data.md#find-it)
and take its `request_id`.

On the host, check the cluster and namespace with [site](../operations.md). Set `request_id` to
the reference or the full ID and `from_utc` to a time before the request, such as
`2026-12-21T08:00:00Z`. Then run:

```bash
python3 scripts/depositarai.py request "$request_id" \
  --namespace "$SITE_NAMESPACE" --since-time "$from_utc"
```

The command reads the Pods selected by the `conversation-api` Service, also after a refresh.
It needs permission to read that Service, list Pods and read their logs. It reports skipped
parts on stderr and exits with 1 for incomplete logs. A private site can lack the public entry
and the listener. Check the skipped parts before drawing a conclusion.

Read `job`, `event`, `status` and `duration_ms` together. Lines follow the order of the log reads.
A value that could contain words of a visitor shows as `hidden, see the log`, and the filters and
the results are only names and a count. The [`turn` line](../reference/logs.md#fields-of-turn) itself
has them.
If a line has an `upstream_request_id`, repeat the command with that ID. [Messages and
codes](messages.md#the-entry-answers-with-an-error) explains the errors.

- `ambiguous` means that two requests begin with these 12 characters. Use the full 32.
- `unknown` means that no JSON line matched. The lines can be deleted already. Nginx also writes
  text errors, so read its log too.
- For a previous slot or a crashed container, pipe `kubectl logs pod/<name>` into the same
  command with just the ID. Use `--previous` for the last crash. Older files are in
  `/var/log/pods` on the host. Pipe one file at a time into `request`. It joins split entries.
- On the machine in front, pipe `docker logs --since "$from_utc"` with the container ID into
  the same command with just the request ID.

### If one search was slow

Use the same command. In `events`, find the `turn` with `source=api`. If the search used
another slot, read its Pod's log as above. To show just the times, run:

```bash
set -o pipefail
python3 scripts/depositarai.py request "$request_id" \
  --namespace "$SITE_NAMESPACE" --since-time "$from_utc" |
  jq '.events[]? | select(.event == "turn" and .source == "api") | {timing_ms, model_calls}'
```

| In the output | What it means |
| --- | --- |
| `timing_ms.queue` | The search waited for its turn, because others were searching. |
| `model_calls.planner.queue_ms` | It waited for the model that plans. |
| `model_calls.planner.service_ms` | This model worked on it. If `attempts` is 2, it had to [plan twice](../reference/logs.md#one-plan-or-two). |
| The other numbers in `timing_ms` | They are the [steps of a search](../reference/limits.md#where-the-time-goes). |

The AI summary comes with a request of its own, `POST /api/overview`. Its line `overview` has the
[`outcome`](../reference/logs.md#other-lines) and `duration_ms`, but not the time of each step.

<a id="set-it-up"></a>
<a id="send-a-test-alarm"></a>
<a id="what-leaves-the-site"></a>
<a id="change-the-ping-key"></a>

## Get the alarms by e-mail

Until you [set this up](alarms-by-e-mail.md), the alarms show only in Grafana. The same page says
how you send a test alarm, and how you change the ping key.
