# Alarms

An e-mail from Healthchecks brought you here. `DOWN` in the subject means that an alarm has begun,
and `UP` that it is over. After that comes the name of the alarm. For each one, this page says what
it means, whether it is urgent, what to type first, and what to do if that doesn't help. [Look after
the site](../operations.md#an-alarm-came) lists them all by urgency.

## What to do first

1. Open the site and search for something. Then you know what visitors see.
2. If somebody has released or repaired something in the last 24 hours, call that person before you
   change anything. If nobody answers and visitors see something wrong, go on.
3. Look at the clock. Between 19:25 and 20:48 UTC, which is 3:25 to 4:48 in Taiwan, the nightly
   refresh runs, so change nothing on the host. If visitors see something wrong, [show the
   maintenance page](release.md#show-the-maintenance-page) and wait until it has ended.
4. Go to the section with the name of your alarm. The command after **First** is the first one to
   type: on the [machine in front of the site](machine-in-front.md) for `depositar-office-vm`, and
   on the machine of the site, here called the host, for all others. On the host, run [`site`](../operations.md) first.

## Checks from outside

Every five minutes, the machine in front opens the website. The host looks at how the last nightly
refresh ended, how long its certificate is valid and how much room is left on the disks.
Healthchecks gets all four results and a sign of life from Grafana.

### depositar-office-vm

This check opens the site through the machine in front. Its name says `vm`, but the machine doesn't have to be virtual.

**What it means.** The machine in front couldn't open the health page, the home page, or a script or
style on it. It takes the same way as a visitor.

**Is it urgent?** Yes. Visitors probably can't use the site either.

**First,** log in to the machine in front with an account that may use `sudo`, and read what the
last checks have found. There is a new line every five minutes:

```sh
check=website
sudo journalctl --no-pager -n 3 _SYSTEMD_USER_UNIT="depositarai-heartbeat@$check.service"
```

| `code` | What to do |
| --- | --- |
| `ok` in the last line | It was short, and `UP` comes by itself. |
| No line from the last ten minutes | The machine or the timer was off, and the website may be well. [Turn the timer on](open-to-visitors.md#set-up-the-checks-from-outside). |
| `health_failed`, `homepage_failed` or `asset_failed` | The website answers, but not with a working page. If you see the maintenance page, first [find out why](#why-is-the-maintenance-page-on). If somebody has released in the last 24 hours, [go back](release.md#go-back). Otherwise, begin with step 2 below. |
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
   the host doesn't answer. If it was off, do [After a restart of the
   machine](recovery.md#after-a-restart-of-the-machine). Otherwise, find [the Pod that isn't
   ready](#search-workload-has-unready-or-missing-pods), above all `office-origin`, `public-edge` or
   `web-nginx`.

#### Why is the maintenance page on?

Leave it on until you know. Compare the release time from [`site`](../operations.md) with
the start of maintenance and the last restart:

```sh
ls -l "$EDGE_TLS_VM_DIR/maintenance"    # on the machine in front: who has put it there, and when
uptime --since                          # on the host: when it started
```

After a restart, [these checks](recovery.md#after-a-restart-of-the-machine) come first. After a
repair or a release, ask the person who did it. If you reach nobody, do [the checks after a
repair](recovery.md#when-you-are-done), and only then take the page off.

### depositar-k3s-refresh

**What it means.** The nightly refresh didn't do its work, or it waits for you. The site still shows
the catalog of the last good night.

**Is it urgent?** Today, also if the searches work. The next refresh starts at 19:30 UTC, which is
3:30 in Taiwan. Before that, [see whether a slot is still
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
| `refresh_failed` | The last run failed, or it waits for you. The table that you have just read has the reasons. |
| `refresh_catalog_file_failed` | The refresh couldn't write the [file for downloads](nightly-refresh.md#offer-the-catalog-as-a-file). It tries again every hour. If it goes on, look at the space on the disk. `depositarai site` says since when. |
| `files_` followed by a reason | The reading of files has stopped early for three nights. The word after `files_` is the [reason of the last night](nightly-refresh.md#files-of-new-datasets). `depositarai site` says since when. |
| `refresh_overdue` | No run has ended for 26 hours. This is normal if you turned the timer off last night. Otherwise, look at the timer with `as_refresh systemctl --user list-timers --all`. If its next run isn't at 19:30 UTC, [install it again](release.md#finish). |
| `refresh_stale` | No run has worked for 50 hours. Read `reason` of each night. |
| `refresh_unavailable` | The file with the result is missing or damaged. If the log says `k3s_refresh_status_write_failed`, the refresh couldn't write it. See that [its folder](nightly-refresh.md#the-folder-for-the-result) belongs to the account of the refresh. |

A run by hand doesn't end this alarm. Only the next good night does.

### depositar-refresh-certificate

**What it means.** The certificate with which the refresh account talks to k3s ends soon, or the
refresh couldn't read it in the last night.

**Is it urgent?** Today, even if the refresh worked. After the end of the certificate, no refresh
can start.

**First,** look up the code:

| Code | What to do |
| --- | --- |
| `refresh_certificate_expiring` | It has at most 30 days left. [See its date and renew it](k3s-update.md#4-see-that-it-worked). |
| `refresh_certificate_unavailable` | The refresh couldn't read it. [See whether the kubeconfig of the refresh account works](k3s-update.md#4-see-that-it-worked). |

The alarm ends after the next night, because only a scheduled refresh writes down the date.

### depositar-disk

**What it means.** A disk of the site has 20% or less left. `disk_index_blocks` says that the
disk with the index runs out of space. `disk_index_inodes` says that it can't take many more
files, even if there is space. If several folders are on one disk, the code names only the first.

**Is it urgent?** Today. A full disk can stop searches or the next refresh.

**First,** run `depositarai site` on the host. The line `Disk` gives the same codes as the
[check above](#depositar-office-vm) with `check=disk`. The code names the folder:

- `site` is the folder in `HEARTBEAT_STORAGE`. `index`, `sessions`, `quota` and `cache` are in it.
- `k3s` is the folder with the database of k3s.
- `images` is the folder with the images. [Make room for images](recovery.md#the-disk-with-the-images).
- `status` is the folder with the result of the nightly refresh.

**If the code ends in `readonly`,** find out why the disk became read-only. Often it is damaged.

**If it ends in `timeout` or `unavailable`,** look whether the disk is mounted and whether the
account of the check may open the folder.

**If it is `disk_config`,** the path in `HEARTBEAT_STORAGE` is wrong. It must be the full path of the
real folder, without a symbolic link.

The check can't see two things. It skips network folders, so watch those yourself. And if a disk
wasn't mounted after a restart, its empty folder looks healthy. Without its index the site doesn't
start, and `check=website` tells you.

<a id="read-both-checks"></a>

### Read the four checks

Do this after a release, a repair or a restart. On the machine in front, use the commands of
[depositar-office-vm](#depositar-office-vm). On the host, use the same ones three times, beginning
with `check=refresh`, with `check=refresh-certificate` and with `check=disk`. Each time, wait for a
line that is newer than your work. It should end like this:

```json
{"check": "website", "code": "ok", "delivery": "delivered"}
```

[Messages and codes](messages.md#a-check-from-outside) explains other values of `code` and
`delivery`.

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

**First,** look at the Pods of the monitoring. The three with `-alloy-`, `-qa-` and `-access-` in
their names should be ready:

```sh
kubectl --namespace "$OBS_NAMESPACE" get pods
```

**If that doesn't help,** `kubectl --namespace "$OBS_NAMESPACE" describe pod` with the name of the
one that isn't ready shows the reason. If all three are ready, read the log of Prometheus.

## Alarms about the search

### Search workload has unready or missing Pods

**What it means.** OpenSearch or the search API hasn't been ready for two minutes. `workload` in the
e-mail says which one.

**Is it urgent?** Yes, if it lasts for more than some minutes. After a restart, it is normal for a
short time.

**First,** set the [names in the commands](../operations.md#names-in-the-commands) on the host, and
find the Pod that isn't ready. Then ask why it waits, and how the one before ended:

```sh
kubectl --namespace "$SITE_NAMESPACE" get pods
pod=    # its name
kubectl --namespace "$SITE_NAMESPACE" describe pod "$pod"
kubectl --namespace "$SITE_NAMESPACE" logs "$pod" --previous
```

The end of the second output has the reason: no room, a missing image or volume, or a check that
fails.

**From 19:25 to 20:48 UTC,** which is 3:25 to 4:48 in Taiwan, only look. The nightly refresh runs
then, and a new `conversation-api` Pod may just be starting. If visitors are affected, [show the
maintenance page](release.md#show-the-maintenance-page) until the refresh has ended.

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

**What it means.** For two minutes, at least half of the searches got an error of the server. At
night, two such answers can be enough.

**Is it urgent?** Yes, if your own search fails too.

**First,** search on the site. If it fails, [list the Pods](../operations.md#is-the-site-well), and
look also at those of the models. If one isn't ready, go on as
[above](#search-workload-has-unready-or-missing-pods).

**If that doesn't help,** take the `X-Request-ID` of a failed search, and [follow
it](#follow-one-request) to the part that failed.

### Many searches show only plain results

**What it means.** The answer model reads what a visitor wants, for example a year or a format. In
the last 30 minutes, at least three searches, and at least half of those that need the model, had to
do without it. They show results only for the words.

**Is it urgent?** Yes, act now. Visitors still get results, but worse ones, and it doesn't end by
itself if the model hangs.

**First,** read the reason in the e-mail. With `queue`, too many people searched at once: the line
was full, or the wait too long. With `planner`, the answer model gave no plan for the search. Then
count the causes, with the [names in the commands](../operations.md#names-in-the-commands) on the
host:

```sh
kubectl --namespace "$SITE_NAMESPACE" logs --since 30m --tail=-1 \
  --selector app.kubernetes.io/component=conversation-api |
  jq -Rr 'fromjson? | select(.event == "conversation_degraded") | .cause' | sort | uniq -c
```

| Reason | What it means, and what to do |
| --- | --- |
| `BackendTimeout`, `BackendFailure`, `TimeoutError` | The model doesn't answer. |
| `waiting line full`, `waited too long`, `BackendBusy` | Too many people search at once. It ends by itself. |
| `client already admitted`, `network already waiting` | One visitor or one network sent several searches at once. It ends by itself. |
| `unreadable reply`, `refinement without a change`, `topic from elsewhere`, `refused beside titles` | The model answers, but the search can't use its plan. If you have just changed the model or its settings, go back to the ones before. |
| Any other | Read the whole lines, and don't restart anything yet. |

**Only if the model doesn't answer, and it runs in your cluster,** delete its Pod. The cluster starts
a new one. Until the model is in the GPU again, all searches show plain results for some minutes, so
this does harm if the model is well:

```sh
kubectl --namespace "$SITE_NAMESPACE" delete pod --selector app.kubernetes.io/component=answer-model
```

**If you use the model of a service** (`models.answer.address`), there is no such Pod. See on the
page of the service whether it works, whether your key is still valid, and whether your quota there
is used up.

### Model call overdue or completion uncertain

**What it means.** A call is over 15 seconds past its limit, or the API
couldn't confirm that two calls for the same role ended in five minutes.
Both model alarms use the [visibility check's metrics](withdraw-a-dataset.md#prepare-the-list).

**First,** look at `role` in Grafana. Compare `depositar_model_age_seconds`
with `depositar_model_limit_seconds` and check whether
`depositar_model_unconfirmed_total` rose. Read the server's log for that role.

**If it persists,** check an outside service's status and quota. For a local
model, [check its Pod](#search-workload-has-unready-or-missing-pods) and
restart it only if it has stopped answering.

### Model missing from GPU

**What it means.** Twice in a row, Ollama couldn't confirm that the local
answer or scope model was entirely on the card with the expected context.

**First,** compare `size_vram` with `size` in `/api/ps` for that role.
Check `context_length` too. It should be 16384 for answer and 4096 for scope.

**If it persists,** [check the card and its memory](models.md#choose-the-card-or-the-cpu).
Free space on the card or correct the placement, then check again.

## Alarms that leave you time

The alarm for the certificates of k3s itself is in [Update k3s](k3s-update.md#the-alarm).

### Product certificate source unreadable

**What it means.** The monitoring hasn't been able to read one certificate for five minutes. The
message names its Secret or its entry. The dates of the other certificates are still watched.

**Is it urgent?** Today. Until this is repaired, nothing warns you before this certificate ends.

**First,** check the name in `productHealth.secretNames` or `productHealth.edgeTargets`.
For a Secret, check that it still holds a certificate. For an entry, check the address and port.
Then [see what expires](certificates.md#see-what-expires).

### Product certificate expires within 30 days

This is also for the alarm at 7 days.

**What it means.** A certificate of the site ends soon. The e-mail names its Secret or its address.

**Is it urgent?** At 30 days, do it in the next two weeks, because with 14 days or less left,
neither a release nor the nightly refresh starts. At 7 days, do it today.

**First,** [see what expires](certificates.md#see-what-expires), and then [renew
it](certificates.md#renew-a-certificate).

**If that doesn't help,** and the alarm stays after you have renewed it, the monitoring still looks
at the old Secret. Write the new name into `productHealth.secretNames`.

### k3s image filesystem at 75 percent

This is also for the alarm at 80 percent.

**What it means.** The disk with the images gets full. The alarm says `blocks` if the space runs
out, and `inodes` if there are too many files. If nobody does anything, k3s deletes images that no
Pod uses, and you need those to go back.

**Is it urgent?** At 75 percent, do it in the next days. At 80 percent, do it today. Until then,
don't release and don't import images.

**First,** find out what is on the disk. [The disk with the
images](recovery.md#the-disk-with-the-images) has the commands. For `inodes`, look for folders with
very many small files, and see with `df -i` how many files still fit.

**If that doesn't help,** the disk is too small. Move something else away from it.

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

If the source doesn't answer, wait. If the log has nothing from the last two hours, the timer is
off. This turns it on:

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

**First,** do nothing. Look closer only if the alarm comes back all day.

**If it doesn't stop,** [limit the entry](#close-or-limit-the-entry). If your own tests cause it,
write their address range into `abuse_allowlist` in `entryPolicy`.

### Sustained public entry admission rejections

**What it means.** For two minutes, the entry refused 12 requests in a minute or more, because they
came too fast or were too many at once. A class that opens the site together can do that.

**Is it urgent?** No, if it ends within some minutes.

**First,** open the dashboard **Defenses by layer** in Grafana. It shows which limit was reached.
The numbers are samples and not the total.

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

**Open it again,** with the quotas from before:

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
A summary that has started is finished. `automatic` in place of `manual` brings back the usual way:

```sh
python3 scripts/depositarai.py entry manual
```

If a command prints `Check the public address and run the command again`, it couldn't see whether the
entry has read the change, so do that. With `The site folder is locked`, another program is at work,
for example the hourly check, which can take 21 minutes. If visitors can still get in and you can't
wait, [show the maintenance page](release.md#show-the-maintenance-page).

For planned work, use the maintenance page instead, because it says that somebody works on the site.

## Follow one request

Every answer has the header `X-Request-ID`, and all parts of the site write it into their logs. If a
search fails, the page shows its first 12 characters as the reference. Set `request_id` to either of
them, and `from_utc` to a time before the request, for example `2026-12-21T08:00:00Z`. Then send the
logs of all parts to the command:

```bash
for part in office-origin/office-origin public-edge/{public-edge,antibot,public-entry} \
  web-nginx/web-nginx web/web conversation-api/conversation-api; do
  kubectl --namespace "$SITE_NAMESPACE" logs "deployment/${part%/*}" --container "${part#*/}" \
    --since-time "$from_utc"
done | python3 scripts/depositarai.py request "$request_id"
```

The command shows `omitted` for text that has no code form. The parts stand in the order in which a request
passes them, so it usually ended at the last part that has a line. Compare `event`, `status` and
`duration_ms`, and look up the errors in [Messages and
codes](messages.md#the-entry-answers-with-an-error). If a line has an `upstream_request_id`, run the
command again with that number.

- `ambiguous` means that two requests begin with these 12 characters. Use the full 32.
- `unknown` means that no line in JSON has the number. The part may still have had the request:
  Nginx writes its own errors as text, so read its log too.
- After the first refresh, the last name is `conversation-api-<slot>/conversation-api`, and
  `conversation-api` has no Pod any more. The command `site` shows the slot.
- `kubectl logs` reads one Pod and its newest log file. For another Pod, write `pod/<name>`. Older
  files are in `/var/log/pods` on the host.
- On the machine in front, send the output of `docker logs --since "$from_utc"` with the ID of the
  container to the same command.

### If one search was slow

The search worked, but took too long. In the browser, open the developer tools at **Network**, and
search again. Copy the `X-Request-ID` of `POST /api/turn` into `request_id`. Then ask the search
API where the time went. Set `from_utc` as above. The command uses the slot that serves now.
If the search used another slot, use its Pod's log instead:

```bash
slot=$(python3 scripts/depositarai.py site --json | jq -er .slot) &&
  case "$slot" in
    first|seed) api=conversation-api ;;
    *) api="conversation-api-$slot" ;;
  esac &&
  kubectl --namespace "$SITE_NAMESPACE" logs "deployment/$api" \
    --container conversation-api --since-time "$from_utc" |
  python3 scripts/depositarai.py request "$request_id" |
  jq '.events[]? | select(.event == "turn") | {timing_ms, model_calls}'
```

| In the output | What it means |
| --- | --- |
| `timing_ms.queue` | The search waited for its turn, because others were searching. |
| `model_calls.planner.queue_ms` | It waited for the answer model. |
| `model_calls.planner.service_ms` | The answer model worked on it. If `attempts` is 2, it had to [plan twice](../reference/logs.md#one-plan-or-two). |
| The other numbers in `timing_ms` | They are the [steps of a search](../reference/limits.md#where-the-time-goes). |

The AI summary comes with a request of its own, `POST /api/overview`. For this one, the logs have
only `duration_ms`.

<a id="set-it-up"></a>
<a id="send-a-test-alarm"></a>
<a id="what-leaves-the-site"></a>
<a id="change-the-ping-key"></a>

## Get the alarms by e-mail

Until you [set this up](alarms-by-e-mail.md), the alarms show only in Grafana. The same page says
how you send a test alarm, and how you change the ping key.
