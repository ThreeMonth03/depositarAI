# Alarms

Every alarm is an e-mail from Healthchecks. The subject starts with `DOWN` when an alarm
begins and with `UP` when it is over, and then comes its name. If you get no e-mails yet,
[set them up](#get-the-alarms-by-e-mail). Look for the name of yours:

| Name in the subject | Who sees it | Do visitors notice it? |
| --- | --- | --- |
| [`depositar-office-vm`](#depositar-office-vm) | The office VM | Yes. The site doesn't open, or its page is broken. |
| [`depositar-k3s-refresh`](#depositar-k3s-refresh) | The host | Probably not. The catalog is older than it should be. |
| [Grafana](#grafana) | Healthchecks | No. But the alarms below can't reach you. |
| [Search workload has unready or missing Pods](#search-workload-has-unready-or-missing-pods) | Grafana | Yes. The search fails or finds less. |
| [Half or more of edge turn responses are 5xx](#half-or-more-of-edge-turn-responses-are-5xx) | Grafana | Yes. Searches fail. |
| [Many searches show only plain results](#many-searches-show-only-plain-results) | Grafana | Yes. The results are worse, and conditions in the text don't count. |
| [Product certificate expires within 30 days](#product-certificate-expires-within-30-days), or 7 days | Grafana | Not yet |
| [k3s certificate ends within 90 days](k3s-update.md#the-alarm), or 14 days | Grafana | Not yet |
| [k3s image filesystem at 75 percent](#k3s-image-filesystem-at-75-percent), or 80 percent | Grafana | Not yet |
| [Dataset visibility check stale](#dataset-visibility-check-stale) | Grafana | No. But a dataset that was made private may still be found. |
| [Public entry abuse signal](#public-entry-abuse-signal) | Grafana | Only a visitor who is blocked, if the entry blocked one |
| [Sustained public entry admission rejections](#sustained-public-entry-admission-rejections) | Grafana | Some requests were refused. These visitors must try again. |

Grafana is the program that watches the site from inside. For its alarms, the last lines of
the e-mail, under **Last Ping Body**, say more:

| The e-mail | What it means |
| --- | --- |
| `DOWN`, and the text says `active` | The alarm has begun. |
| `DOWN`, and the text says `no measurement` | The measurement itself is missing, so you don't know whether the site is well. Look at the site first, and then at the Pods of the monitoring. |
| `UP`, and the text says `over` | The alarm is over. |
| `DOWN` without a failure signal, for an alarm that was `over` | Nothing is wrong. This alarm has been quiet for a year, which is the longest that Healthchecks waits. Click **Ping Now!** on its page. |

An alarm that lasts sends no second e-mail. In Healthchecks, **Email Reports** in the
settings of your account can remind you every day. The e-mail comes about two minutes after
the alarm, so that a short restart stays quiet.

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
   [exit codes](../reference/catalog.md#codes).
   `product_operation_recovery_required` means that an earlier `sync` was cut off.
   Keep its folder as it is, and run `sync` again with a new `--state-root`. The live
   site doesn't use this folder.

For repairs, go on with [Recovery](recovery.md).

## Checks from outside

Every five minutes, the office VM opens the website, and the host looks at how the
last nightly refresh ended. Both tell Healthchecks the result, and Grafana sends it a sign
of life. Healthchecks writes to you when a check fails, when it hears nothing for too long,
and when all is well again.

### Read both checks

This is about the checks of the VM and of the host. Do it after an alarm, a release or a
restart. Run it on both machines, as the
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
| A check goes down and up again every few minutes | The timer also runs on another machine with the same home folder. Let it [run only on this one](install.md#set-up-the-checks-from-outside). |

To stop a check on purpose, pause it in Healthchecks first. Then run
`systemctl --user disable --now "depositarai-heartbeat@$check.timer"`.

### depositar-office-vm

The office VM couldn't open the health page, the home page, or one of the scripts
and styles on it. It takes the same way as a visitor.

1. [Read the check](#read-both-checks) on the VM. The `code` says what failed.
2. If nothing answers at all, look at the VM first: is it up, and does its proxy
   run? If the VM uses the
   [SSH tunnel](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#use-a-tunnel),
   is the tunnel up?
3. If the VM shows its own error page (502 or 504), the host doesn't answer. Look at
   the Pods `office-origin`, `public-edge` and `web-nginx`.
4. If the maintenance page shows and nobody works on the site, somebody forgot it.
   [Take it off](release.md#5-take-the-page-off).

### depositar-k3s-refresh

The nightly refresh didn't do its work. The site still shows the catalog of the last
good night. `code` says what is wrong:

| Code | What it means | What to do |
| --- | --- | --- |
| `refresh_failed` | The last run failed, stopped for a review, started outside 19:30–19:32 UTC, or found that another program held its lock. | Read `reason` and `stage` in the log. If a limit stopped the run, the file with the result says it too, and you can [accept the change](nightly-refresh.md#accept-a-large-change). If the timer started at the wrong time, install it again. |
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

### Grafana

Healthchecks has heard nothing from Grafana for 15 minutes. Until this is repaired, no alarm
of Grafana reaches you, so look at the site yourself.

A rule in Grafana is always active, and every five minutes Grafana reports it the same way
as an alarm. If that stops, Grafana is down, its rules don't run, or it can't send:

```sh
kubectl --namespace "$OBS_NAMESPACE" get pods
kubectl --namespace "$OBS_NAMESPACE" logs --since 20m --tail=-1 \
  --selector app.kubernetes.io/component=grafana | grep -E 'level=(warn|error)'
```

- If the Pod waits, `kubectl describe pod` tells you why. It also waits if the Secret with
  the ping key is missing.
- If the log says `Notify for alerts failed`, Grafana can't send, and `err=` says why. A time
  limit or a refused connection means that the way out is closed. Compare
  `grafana.healthchecks.addresses` with
  [the list of Healthchecks](https://healthchecks.io/ipv4.txt), and look at the network of
  the host. If both checks above are silent too, it is the network. The status 404 means
  that the ping key is wrong.
- If the Pod is ready and the log is quiet, restart Grafana as under
  [Change the ping key](#change-the-ping-key).

Before you turn Grafana off on purpose, pause this check in Healthchecks.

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

### Many searches show only plain results

The answer model reads what a visitor wants. If it doesn't answer, the search goes on
without it. The visitor sees results for the words as typed, and a note that the conditions
in the text don't count. The status is 200, so the alarm about 5xx doesn't see it.

This alarm comes when both are true for the last 30 minutes:

- At least three searches ended this way. Two in a quiet hour can be bad luck.
- At least half of all searches ended this way. When many people search at once, some get
  plain results because the line is full. Then most still work. Questions that the site
  refuses are left out, because another model can refuse them while the answer model hangs.

If the model hangs, every new search ends this way. With steady traffic, half is reached
after 15 minutes. At night the alarm waits for the third search. Two things don't count,
because they don't end in plain results: a visitor who leaves before the answer, and a
follow-up question, which fails with 503.

1. Search for something yourself. An answer without the note means that the model works
   again.
2. Count the reasons:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" logs --since 30m --tail=-1 \
      --selector app.kubernetes.io/component=conversation-api |
      grep -o 'conversation_degraded.*' | grep -o 'cause=[^"]*' | sort | uniq -c
    ```

3. `waiting line full` and `waited too long` mean that searches wait in line. If there is
   no other reason, too many people search at once, and it ends by itself. If you see
   `BackendTimeout` or anything else too, the model is the reason for both.
4. Look at the Pod of the model. If it hangs, delete it, and the cluster starts a new one.
    For some minutes until the model is in the GPU again, all searches show plain results.

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" get pods --selector app.kubernetes.io/component=answer-model
    kubectl --namespace "$SITE_NAMESPACE" delete pod --selector app.kubernetes.io/component=answer-model
    ```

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
   and changed nothing. If they are really gone,
   [accept the change](nightly-refresh.md#accept-a-large-change).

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
[limits of the entry](../reference/limits.md#limits-for-the-speed)
with the number of people.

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

## Get the alarms by e-mail

Grafana reports its alarms to Healthchecks, which already has the
[two checks from outside](install.md#set-up-the-checks-from-outside) and writes the e-mails.
Until you set this up, the alarms show only in Grafana.

Each alarm gets its own check, because Healthchecks writes only when a check changes. With
one check for all, a certificate that ends in 30 days would hide everything after it. A free
account has 20 checks. This takes 12, and the checks from outside take 2.

### Set it up

You need the names of the namespace and the Helm release of the monitoring in
`OBS_NAMESPACE` and `OBS_RELEASE`, and its file with your settings in `OBS_SITE_VALUES`.

1. In Healthchecks, open the project with the two checks, and then **Settings**. Under **API
   Access**, create the **API key** and the **ping key**. The API key can change every check,
   and you need it only for the next step. With the ping key, Grafana can only report.
2. Create the checks. First type this line alone, paste the API key, which doesn't show, and
    press Enter:

    ```bash
    read -rs api_key && export api_key
    ```

    Then run this in a checkout of the version that you install:

    ```bash
    make_check() {
      jq -n --arg slug "$1" --argjson timeout "$2" --argjson grace "$3" --arg name "$4" \
        '{$slug, $name, $timeout, $grace, channels: "*", unique: ["slug"], api_key: env.api_key}' |
        curl --fail --silent --show-error --max-time 20 --output /dev/null \
          --write-out "%{http_code} $4\n" --data @- https://healthchecks.io/api/v3/checks/
    }
    awk '$2 == "uid:" {slug = $3} $1 == "title:" {sub(/^ *title: /, ""); print slug, $0}' \
      deploy/charts/observability/files/*alert*.yaml |
      while read -r slug name; do make_check "$slug" 31536000 3600 "$name"; done
    make_check depositar-grafana 300 600 Grafana
    make_check depositar-test 31536000 3600 "Test alarm"
    unset api_key
    ```

    You should see 12 lines with 201, or with 200 for a check that was there already. The
    numbers are the time in seconds that a check may stay silent: a year for an alarm, and
    5 minutes for the sign of life, with 10 more as grace. Now revoke the API key in
    Healthchecks.

3. Put the ping key into a Secret. Run the command, paste the key, press Enter and then
    Ctrl+D:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
      --from-file=ping-key=/dev/stdin
    ```

4. Write the name of the Secret into your settings file:

    ```yaml
    grafana:
      healthchecks:
        secret: depositarai-healthchecks
    ```

5. Take the site lease and update the monitoring. Its Pods restart, and the site goes on:

    ```sh
    helm upgrade "$OBS_RELEASE" deploy/charts/observability --namespace "$OBS_NAMESPACE" \
      -f deploy/k3s/values-observability.yaml -f "$OBS_SITE_VALUES"
    ```

    The last lines say where the alarms go. If you changed on Grafana's page who gets which
    alarm, the chart replaces it.

6. After some minutes, the check **Grafana** in Healthchecks is up. If it stays new, see
   [Grafana](#grafana). Then send a test alarm.

If a later version brings a new alarm, do step 2 again. If you forget it, the first alarm
creates its check, but a day after its end you get one more `DOWN` for no reason.

### Send a test alarm

1. Open a way to Grafana, and leave the command running:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-grafana" 3000
    ```

2. Open `http://127.0.0.1:3000` and log in. Go to **Alerting**, **Notification
   configuration**, **Contact points**. At **Healthchecks**, click **View**, then **Test**,
   then **Send test notification**.
3. The e-mail `DOWN | Test alarm` comes within a minute or two.
4. In Healthchecks, open the check **Test alarm** and click **Ping Now!**. The e-mail
   `UP | Test alarm` comes. Don't leave this out: while the check is down, a second test
   sends nothing.

### What leaves the site

A report has the name of the alarm, whether it is active or over, the link to this page, and
those of its labels that are called `edge`, `key`, `rule`, `secret` or `workload`. Questions
and addresses of visitors are never in it.

A NetworkPolicy can't name a host. So the chart opens port 443 of the four addresses of
`hc-ping.com`, and only for the Pod of Grafana. Another website at one of these addresses
would be open too. If Healthchecks moves, the reports stop, and the check
[Grafana](#grafana) tells you.

### Change the ping key

Grafana also keeps the ping key in its database, where its administrators can read it. Who
has it can send false reports, but can't read or change a check. For a new key, revoke the
old one in Healthchecks, create the next, and replace the Secret. The last command lets
Grafana start again and read it:

```sh
kubectl --namespace "$OBS_NAMESPACE" delete secret depositarai-healthchecks
kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
  --from-file=ping-key=/dev/stdin
kubectl --namespace "$OBS_NAMESPACE" delete pod --selector \
  "app.kubernetes.io/instance=$OBS_RELEASE,app.kubernetes.io/component=grafana"
```

To stop the e-mails, empty `grafana.healthchecks.secret`, update the monitoring, revoke the
ping key, and pause the checks.
