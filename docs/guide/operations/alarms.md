# Alarms

Two systems send alarms. Look for the name of yours:

| Sent by | Name in the message | Do visitors notice it? |
| --- | --- | --- |
| Healthchecks | [`depositar-office-vm`](#depositar-office-vm) | Yes. The site doesn't open, or its page is broken. |
| Healthchecks | [`depositar-k3s-refresh`](#depositar-k3s-refresh) | Probably not. The catalog is older than it should be. |
| Grafana | [Search workload has unready or missing Pods](#search-workload-has-unready-or-missing-pods) | Yes. The search fails or finds less. |
| Grafana | [Half or more of edge turn responses are 5xx](#half-or-more-of-edge-turn-responses-are-5xx) | Yes. Searches fail. |
| Grafana | [Product certificate expires within 30 days](#product-certificate-expires-within-30-days), or 7 days | Not yet |
| Grafana | [k3s image filesystem at 75 percent](#k3s-image-filesystem-at-75-percent), or 80 percent | Not yet |
| Grafana | [Dataset visibility check stale](#dataset-visibility-check-stale) | No. But a dataset that was made private may still be found. |
| Grafana | [Public entry abuse signal](#public-entry-abuse-signal) | Only a visitor who is blocked, if the entry blocked one |
| Grafana | [Sustained public entry admission rejections](#sustained-public-entry-admission-rejections) | Some requests were refused. These visitors must try again. |

If a Grafana message says `NoData` or `Error`, the measurement itself is missing.
Then you don't know whether the site is well. Look at the site first, and then at
the Pods of the monitoring.

## What to do first

1. Open the site and search for something. Then you know how urgent it is.
2. Look at the site from the host:

   ```sh
   cat /var/lib/depositarai-refresh-status/last-run.json
   kubectl --namespace "$SITE_NAMESPACE" get pods
   ```

   The first command shows how the last nightly refresh ended. In the second list,
   every Pod should be `Running` and ready, except those of finished Jobs.
3. If someone released or repaired something today, ask that person before you
   change anything.
4. If a command failed, keep its output, the commit and the folder that you gave it
   with `--state-root`. Look up the `error_code` in the
   [exit codes](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#exit-codes).
   `product_operation_recovery_required` means that an earlier `sync` was cut off.
   Keep its folder as it is, and run `sync` again with a new `--state-root`. The live
   site doesn't use this folder.

For repairs, go on with [Recovery](recovery.md).

## Checks from outside

Every five minutes, the office VM opens the website, and the host looks at how the
last nightly refresh ended. Both tell Healthchecks the result. It writes to you when
a check fails, when it hears nothing for too long, and when all is well again.

### Read both checks

Do this after an alarm, a release or a restart. Run it on both machines, as the
account that owns the timer. On the VM, set `check` to `website`:

```sh
check=refresh
systemctl --user start "depositarai-heartbeat@$check.service"
journalctl --user -u "depositarai-heartbeat@$check.service" -n 5 -o cat
```

A good run prints this line, and `systemctl` exits with 0:

```json
{"check": "website", "code": "ok", "delivery": "delivered"}
```

Read `code` first. `delivered` only means that the report arrived, and a report of
a failure arrives too.

| Result | What to do |
| --- | --- |
| `code` starts with `refresh_` | See [depositar-k3s-refresh](#depositar-k3s-refresh). |
| `health_failed`, `homepage_failed` or `asset_failed` | The website answered, but not with a working page. See [depositar-office-vm](#depositar-office-vm). |
| `code` is `StalledError` | The check took longer than a minute. Look for a slow name lookup, network or website. |
| `code` is `IncompleteRead` | A page was cut off, or it was larger than 4 MiB. |
| `code` is `KeyError` or `AttributeError` | In the settings file, `HEARTBEAT_SITE` is missing or doesn't start with `https://`. |
| `code` is another error name, such as `SSLCertVerificationError` | The VM couldn't read the website. Check the name lookup, the certificate, `HEARTBEAT_CA` and the VM's network. |
| `delivery` is `rejected` | Healthchecks didn't accept the report. Check that the Ping URL still exists and that the check isn't over its rate limit. |
| `delivery` is `FileNotFoundError`, `PermissionError` or `ValueError` | The file with the Ping URL is missing, other accounts can read it, or it holds something other than one Ping URL. |
| `delivery` is another error name | The machine couldn't reach Healthchecks. Check its outgoing network. |
| Healthchecks reports no signal | Check that the timer is on and that the machine is up. If both checks are silent, check the network too. |

To stop a check on purpose, pause it in Healthchecks first. Then run
`systemctl --user disable --now "depositarai-heartbeat@$check.timer"`.

### depositar-office-vm

The office VM couldn't open the health page, the home page, or one of the scripts
and styles on it. It takes the same way as a visitor.

1. [Read the check](#read-both-checks) on the VM. The `code` says what failed.
2. If nothing answers at all, look at the VM first: is it up, and does its proxy
   run? If the VM uses the [SSH tunnel](office-entry.md#use-a-tunnel), is
   the tunnel up?
3. If the VM shows its own error page (502 or 504), the host doesn't answer. Look at
   the Pods `office-origin`, `public-edge` and `web-nginx`.
4. If the maintenance page shows and nobody works on the site, somebody forgot it.
   [Take it off](release.md#5-take-the-page-off).

### depositar-k3s-refresh

The nightly refresh didn't do its work. The site still shows the catalog of the last
good night. `code` says what is wrong:

| Code | What it means | What to do |
| --- | --- | --- |
| `refresh_failed` | The last run failed, stopped for a review, started outside 19:30–19:32 UTC, or found that another program held its lock. | Read `reason` and `stage` in the log. If the timer started at the wrong time, install it again. |
| `refresh_overdue` | No run has ended in the last 26 hours. The timer is off or has the wrong time, or the run was killed. | Look at the timer first, then for a timeout in the log. |
| `refresh_stale` | No run has worked in the last 50 hours, or none ever has. After a good night, one night without a new catalog stays quiet. If the night before went wrong too, this can come at the first `deferred`. | Read `reason` and `stage` of each night. `prepare_deadline`: the preparation took too long. `promotion_window_missed`: the new catalog was ready too late. `scheduler_capacity`: there was no room for the new copy. |
| `refresh_unavailable` | The file with the result is missing or damaged. | Look for `k3s_refresh_status_write_failed` in the log. Check that [the folder](install.md#refresh-status-folder) exists and belongs to the refresh account. |

These commands show the file, the timer and the log. Run them as the refresh
account. In the file, `last_success_at` is the end of the last run that worked.

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
systemctl --user list-timers --all depositarai-k3s-refresh.timer
journalctl --user -u depositarai-k3s-refresh.service --since "3 days ago"
```

Then:

1. If the timer isn't listed, or its next run isn't at 19:30 UTC, install it again
   with [the last step of a release](release.md#6-finish).
2. If the record of the refresh has a `pending` slot,
   [finish the interrupted refresh](recovery.md#finish-an-interrupted-refresh).
3. Otherwise fix the cause and wait for the next night. A run by hand doesn't end
   the alarm. Only a good run of the timer does.

If you turn the timer off for a night on purpose, pause the check first.

## Alarms about the search

### Search workload has unready or missing Pods

OpenSearch or the search API hasn't been ready for two minutes. This is normal for
a few minutes when OpenSearch restarts. The `workload` label names the one.

```sh
kubectl --namespace "$SITE_NAMESPACE" get pods
kubectl --namespace "$SITE_NAMESPACE" describe pod "$pod"
kubectl --namespace "$SITE_NAMESPACE" logs "$pod" --previous
```

`describe` tells you why a Pod waits: no room, a missing image, a missing volume, or
a check that fails. The last command shows how the Pod ended before. If it started
after a release, [go back](release.md#go-back). If both are ready
and the alarm stays, the monitoring can't read their state.

### Half or more of edge turn responses are 5xx

For two minutes, at least half of the answers to searches had a status of 500 or more, an
error of the server. With few visitors, two such answers can be enough. A search can also
fail in another way, for example with a message inside a normal answer. This alarm doesn't
see that.

1. Search for something yourself. If it fails, note the `X-Request-ID` of the answer
   and [follow it](#follow-one-request).
2. Look at the Pods as [above](#search-workload-has-unready-or-missing-pods), also at
   those of the models.

## Alarms that leave you time

### Product certificate expires within 30 days

This heading is also for the critical alarm at 7 days. The labels name the Secret
or the address, and the certificate. After the first alarm,
[renew it](certificates.md#renew-a-certificate) in the next two weeks, because with 14 days
or less left, neither a release nor the nightly refresh starts. After the critical alarm,
renew it today.

### k3s image filesystem at 75 percent

This heading is also for the critical alarm at 80 percent. The disk with the images
gets full. From 80 percent on, don't import images and don't release.
[Make room](recovery.md#the-disk-with-the-images).

### Dataset visibility check stale

Once an hour, a timer asks the source which datasets are no longer public, and the
search then leaves them out. For three hours, no such check has worked.

1. Look at the timer and its last result, as the refresh account:

   ```sh
   systemctl --user list-timers depositarai-k3s-visibility.timer
   journalctl --user -u depositarai-k3s-visibility.service
   ```

2. If the source doesn't answer, wait. If the timer is off, install it again with
   [the last step of a release](release.md#6-finish).
3. If the check stopped with `anomaly`, it found too many missing datasets at once
   and changed nothing. Look at the source before you run it again.

If you know a dataset that must not appear, [withdraw it by hand](nightly-refresh.md#withdraw-a-dataset).

## Unusual traffic

### Public entry abuse signal

The entry saw a pattern that a person usually doesn't make. Not every pattern leads to a
block. The label `rule` says which one it was:

| `rule` | What the visitor did | What the entry did |
| --- | --- | --- |
| `challenge` | 12 wrong answers to the browser check in 2 minutes | Blocked the visitor for 10 minutes |
| `invalid_pass` | Sent an invalid pass 12 times in 2 minutes | The same |
| `quota` | Went on 12 times in 2 minutes after the own quota was used up | The same |
| `unsafe_refusal` | 5 questions in 3 minutes that the search refused as unsafe | The same |
| `repeated_query` | The same question 8 times in 2 minutes | Nothing. This is only a message. |

You usually don't have to do anything. A block hits one browser check or one pass,
not the address, so others in the same network can go on. A blocked visitor gets
the status 429 and the seconds to wait. When the entry restarts, all blocks end.

Look closer if the alarm comes back all day, or if many visitors are blocked at the
same time. Then [limit the entry](#close-or-limit-the-entry).

If your own tests cause it, write their address range into `abuse_allowlist` in
`entryPolicy`. They are then never blocked, but quotas and the browser check still
count for them.

### Sustained public entry admission rejections

For two minutes, the entry refused at least 12 requests per minute, because they came too
fast or because there were too many connections. They don't wait in a line. A class that
opens the site at the same time can do that, and then it ends by itself.

The number is a sample, not the total. In Grafana, the dashboard **Defenses by
layer** shows which limit was reached. If one source causes it and doesn't stop,
[limit the entry](#close-or-limit-the-entry). If they are real visitors, compare the
[limits of the entry](office-entry.md#limits) with the number
of people.

### Close or limit the entry

Three states are possible. The entry reads the state from the key `open` in the
ConfigMap of `inputs.entryMode`:

| `open` | State |
| --- | --- |
| `normal` | The usual quotas |
| `tightened` | The smaller quotas in `tightened_quotas` |
| missing | The entry is closed. The home page and `/api/access` answer with 503, and `/healthz` still works. |

This works only if `entryPolicy` has `tightened_quotas`, with six numbers:
`quota_per_guest`, `quota_per_network`, `quota_global`, `session_limit`,
`session_per_network` and `session_global`. None may be larger than the usual one,
and at least one must be smaller. Prepare them before you need them.

Set `ENTRY_MODE` to the name of the ConfigMap. The change takes about a minute and
needs no restart:

```sh
kubectl --namespace "$SITE_NAMESPACE" patch configmap "$ENTRY_MODE" \
  --type merge --patch '{"data":{"open":"tightened"}}'
```

Put `"normal"` there to go back, or `null` to close the entry. Afterwards, look at
the site through the public address. For planned work, use the
[maintenance page](release.md#2-show-the-maintenance-page) of the office VM instead,
because it says when the site comes back.

### Follow one request

Every answer has the header `X-Request-ID`, with 32 characters. All parts of the
site write it into their logs. Ask the visitor for it and for the time, and set
`request_id` and `from_utc`, for example `2026-12-21T08:00:00Z`. Then look at the
parts in this order. The last part that knows the request is where it ended.

| Part | Deployment | Container |
| --- | --- | --- |
| Listener for the office VM | `office-origin` | `office-origin` |
| Entry | `public-edge` | `public-edge` |
| Browser check (Anubis) | `public-edge` | `antibot` |
| Quotas (APISIX) | `public-edge` | `public-entry` |
| Website gateway | `web-nginx` | `web-nginx` |
| Website server | `web` | `web` |
| Search API | `conversation-api`, or `conversation-api-<slot>` | `conversation-api` |

```bash
k3s_request_lines() {
  kubectl --namespace "$SITE_NAMESPACE" logs "deployment/$1" --container "$2" \
    --since-time "$from_utc" |
    jq -Rc --arg id "$request_id" 'fromjson? | select(.request_id == $id)'
}
k3s_request_lines office-origin office-origin
```

The command reads one Pod and only its newest log file. If a Deployment has several
Pods, name one with `pod/<name>`. Older files are on the node in `/var/log/pods`,
and only an administrator can read them.

The office VM is the first part of all, and it runs in Docker. There, set `edge_id`
to the ID of its container:

```bash
docker logs --since "$from_utc" --until "$to_utc" "$edge_id" 2>&1 |
  jq -Rc --arg id "$request_id" 'fromjson? | select(.request_id == $id)'
```

Compare `event`, `status` and `duration_ms`. `rate_limit` means too fast, and `quota`
means that a quota was used up. `upstream_503` means that the search API answered 503
without its own ID, so its limit of connections was probably reached. If one part has
no line, the log may have been rotated away, or the request took another way. The
[security page](https://github.com/ThreeMonth03/depositarAI/blob/main/SECURITY.md#investigate-website-abuse)
explains all events and who may read these logs.
