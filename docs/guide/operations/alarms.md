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
   type: on the office VM for `depositar-office-vm`, and on the host for all others. There, set the
   [names in the commands](../operations.md#names-in-the-commands) before.

## Checks from outside

Every five minutes, the office VM opens the website, and the host looks at how the last nightly
refresh ended. Both report to Healthchecks, and Grafana sends it a sign of life.

### depositar-office-vm

**What it means.** The office VM couldn't open the health page, the home page, or a script or style
on it. It takes the same way as a visitor.

**Is it urgent?** Yes. Visitors probably can't use the site either.

**First,** log in to the office VM with an account that may use `sudo`, and read what the last checks
have found. There is a new line every five minutes:

```sh
check=website
sudo journalctl --no-pager -n 3 _SYSTEMD_USER_UNIT="depositarai-heartbeat@$check.service"
```

| `code` | What to do |
| --- | --- |
| `ok` in the last line | It was short, and `UP` comes by itself. |
| No line from the last ten minutes | The VM or the timer was off, and the website may be well. [Turn the timer on](open-to-visitors.md#set-up-the-checks-from-outside). |
| `health_failed`, `homepage_failed` or `asset_failed` | The website answers, but not with a working page. If you see the maintenance page, first [find out why](#why-is-the-maintenance-page-on). If somebody has released in the last 24 hours, [go back](release.md#go-back). Otherwise, begin with step 2 below. |
| `SSLCertVerificationError` | [See whether the certificate of the address has ended](certificates.md#see-what-expires). |
| Another name of an error | Nothing answered in time, or the answer was cut off. Go on below. |

**If that doesn't help,** find the place where the way ends:

1. **The proxy on the VM:**

    ```sh
    docker ps --all --filter name=depositar-office-edge
    ```

    `STATUS` must begin with `Up`. If it doesn't, start the proxy with `docker start` and the name
    from the last column. If it ends again, `docker logs --tail 20` with this name shows why. If
    the list is empty, [set up the VM
    again](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#set-up-the-vm).

2. **The tunnel,** if the VM uses
    [one](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#use-a-tunnel).
    Look at it on the host, with the account that runs it. `ls /var/lib/systemd/linger` lists the
    accounts that it can be:

    ```sh
    systemctl --user is-active depositar-edge-tls-reverse.service
    ```

    This must print `active`. If it doesn't, `systemctl --user restart` with the same name starts
    the tunnel again, and `journalctl --user -n 20 -u` with it shows why it ended. You can start the
    proxy and the tunnel at any time, also during the refresh.

3. **The programs on the host.** If the VM shows its own error page with 502 or 504, the host
   doesn't answer. If it was off, do [After a restart of the
   machine](recovery.md#after-a-restart-of-the-machine). Otherwise, find [the Pod that isn't
   ready](#search-workload-has-unready-or-missing-pods), above all `office-origin`, `public-edge`
   or `web-nginx`.

#### Why is the maintenance page on?

Leave it on until you know. After a failed repair or a restart of the machine, it is there for a
reason, and the [site record](recovery.md#the-site-record) should say which one. If it doesn't, look
at when the page came, and whether the host has restarted since:

```sh
ls -l "$EDGE_TLS_VM_DIR/maintenance"    # on the office VM: who has put it there, and when
uptime --since                          # on the host: when it started
```

After a restart, [these checks](recovery.md#after-a-restart-of-the-machine) come first. After a
repair or a release, ask the person who did it. If you reach nobody, do [the checks after a
repair](recovery.md#when-you-are-done), and only then take the page off.

### depositar-k3s-refresh

**What it means.** The nightly refresh didn't do its work, or it waits for you. The site still shows
the catalog of the last good night.

**Is it urgent?** Today, but visitors notice nothing. Look at it before the next refresh starts at
19:30 UTC, which is 3:30 in Taiwan. If [a slot is still
`pending`](recovery.md#finish-an-interrupted-refresh), that refresh doesn't start, and neither does a
release.

**First,** read the result and the log on the host:

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

Then look up `status` under [See whether it worked](nightly-refresh.md#see-whether-it-worked). It
also says what to do.

**If that doesn't help,** the e-mail has a `code` at its end:

| `code` | What to do |
| --- | --- |
| `refresh_failed` | The last run failed, or it waits for you. The table that you have just read has the reasons. |
| `refresh_overdue` | No run has ended for 26 hours. This is normal if you turned the timer off last night. Otherwise, look at the timer with `as_refresh systemctl --user list-timers --all`. If its next run isn't at 19:30 UTC, [install it again](release.md#finish). |
| `refresh_stale` | No run has worked for 50 hours. Read `reason` of each night. |
| `refresh_unavailable` | The file with the result is missing or damaged. If the log says `k3s_refresh_status_write_failed`, the refresh couldn't write it. See that [its folder](nightly-refresh.md#the-folder-for-the-result) belongs to the account of the refresh. |

A run by hand doesn't end this alarm. Only the next good night does.

### Read both checks

Do this after a release, a repair or a restart. On the VM, use the commands of
[depositar-office-vm](#depositar-office-vm). On the host, use the same ones, but begin with
`check=refresh`. Wait for a line that is newer than your work. It should end like this:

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

**First,** search on the site yourself. Then look at Grafana. `OBS_NAMESPACE` is the namespace of
the monitoring:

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
  key](#change-the-ping-key).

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
    `conversation-api`, go back to [the catalog of the day
    before](recovery.md#leave-a-wrong-catalog). For `opensearch-search`, the index may be damaged.
    To [build it again](recovery.md#rebuild-from-empty-storage) takes days, so read the log with a
    second person first.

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

**First,** count the reasons, with the [names in the
commands](../operations.md#names-in-the-commands) on the host:

```sh
kubectl --namespace "$SITE_NAMESPACE" logs --since 30m --tail=-1 \
  --selector app.kubernetes.io/component=conversation-api |
  grep -o 'conversation_degraded.*' | grep -o 'cause=[^"]*' | sort | uniq -c
```

| Reason | What it means, and what to do |
| --- | --- |
| `waiting line full`, `waited too long` | Too many people search at once. It ends by itself. |
| `unreadable reply`, `refinement without a change` | The model answers, but not in the form that the search needs. If you have just changed the model or its settings, go back to the ones before. |
| Any other, such as `BackendTimeout` | The model doesn't answer. |

**If the model doesn't answer and runs in your cluster,** delete its Pod, and the cluster starts a
new one. Until the model is in the GPU again, all searches show plain results for some minutes:

```sh
kubectl --namespace "$SITE_NAMESPACE" delete pod --selector app.kubernetes.io/component=answer-model
```

**If you use the model of a service** (`models.answer.address`), there is no such Pod. See on the
page of the service whether it works, whether your key is still valid, and whether your quota there
is used up.

## Alarms that leave you time

The alarm for the certificates of k3s itself is in [Update k3s](k3s-update.md#the-alarm).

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

**What it means.** The disk with the images gets full. If nobody does anything, k3s deletes images
that no Pod uses, and you need those to go back.

**Is it urgent?** At 75 percent, do it in the next days. At 80 percent, do it today. Until then,
don't release and don't import images.

**First,** find out what is on the disk. [The disk with the
images](recovery.md#the-disk-with-the-images) has the commands.

**If that doesn't help,** the disk is too small. Move something else away from it.

### Dataset visibility check stale

**What it means.** Once an hour, a timer asks the source which datasets are no longer public, and
the search then leaves them out. This hasn't worked for three hours.

**Is it urgent?** Today. A dataset that was made private can still be found. If you know which one,
[take it out by hand](nightly-refresh.md#withdraw-a-dataset) now.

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

- `anomaly`: too many datasets were missing at once, and the check changed nothing. If they are
  really gone, [accept it](nightly-refresh.md#accept-a-large-change).
- `k3s_visibility_blocked`: something stopped the check. `cause` says what, and [this
  table](nightly-refresh.md#if-it-cant-be-taken-out) says what to do.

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
| `repeated_query` | The same question 8 times in 2 minutes |

**Is it urgent?** No. The entry has blocked this one visitor for 10 minutes. Others in the same
network can go on. After `repeated_query`, nobody is blocked.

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

The entry reads its state from the key `open` in the ConfigMap of `inputs.entryMode`. `ENTRY_MODE`
is the name of this ConfigMap. The change works after about a minute, without a restart:

```sh
kubectl --namespace "$SITE_NAMESPACE" patch configmap "$ENTRY_MODE" \
  --type merge --patch '{"data":{"open":"tightened"}}'
```

| `open` | What happens |
| --- | --- |
| `"normal"` | The usual quotas |
| `"tightened"` | The smaller quotas in `tightened_quotas` |
| `null` | The site is closed. The home page answers with 503. |

Afterwards, look at the site through its public address. For planned work, use the [maintenance
page](release.md#show-the-maintenance-page) instead, because it says that somebody works on the
site.

`tightened` works only if `entryPolicy` has `tightened_quotas`, so prepare it before you need it. It
has six numbers: `quota_per_guest`, `quota_per_network`, `quota_global`, `session_per_guest`,
`session_per_network` and `session_global`. None may be larger than the usual one, and at least one
must be smaller.

## Follow one request

Every answer has the header `X-Request-ID`, and all parts of the site write it into their logs. Set
`request_id`, and `from_utc` to a time before the request, for example `2026-12-21T08:00:00Z`:

```bash
request_lines() {
  kubectl --namespace "$SITE_NAMESPACE" logs "deployment/$1" --container "$2" \
    --since-time "$from_utc" |
    jq -Rc --arg id "$request_id" 'fromjson? | select(.request_id == $id)'
}
request_lines office-origin office-origin
request_lines public-edge public-edge
request_lines public-edge antibot
request_lines public-edge public-entry
request_lines web-nginx web-nginx
request_lines web web
request_lines conversation-api conversation-api
```

This is the way of a request, from the listener for the office VM to the search API. **The last part
that knows the request is where it ended.** Compare `event`, `status` and `duration_ms`, and look up
the errors in [Messages and codes](messages.md#the-entry-answers-with-an-error).

- After the first refresh, the last name is `conversation-api-<slot>`. `kubectl get deployments`
  shows it.
- The command reads one Pod and its newest log file. For another Pod, write `pod/<name>`. Older
  files are in `/var/log/pods` on the host.
- On the office VM, use `docker logs --since "$from_utc"` with the ID of the container, and the same
  `jq`.

## Get the alarms by e-mail

Grafana reports its alarms to Healthchecks, which already has the [two checks from
outside](open-to-visitors.md#set-up-the-checks-from-outside) and writes the e-mails. Until you set this up,
the alarms show only in Grafana.

Each alarm gets its own check, because Healthchecks writes only when a check changes. With one check
for all, a certificate that ends in 30 days would hide everything after it. A free account has 20
checks. This takes 12, and the checks from outside take 2.

### Set it up

You need the names of the namespace and the Helm release of the monitoring in `OBS_NAMESPACE` and
`OBS_RELEASE`, and its file with your settings in `OBS_SITE_VALUES`.

1. In Healthchecks, open the project with the two checks, and then **Settings**. Under **API
   Access**, create the **API key** and the **ping key**. The API key can change every check, and
   you need it only for the next step. With the ping key, Grafana can only report.
2. Create the checks. First type this line alone, paste the API key, which doesn't show, and press
    Enter:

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

    You should see 14 lines with 201, or with 200 for a check that was there already. The numbers
    are the time in seconds that a check may stay silent: a year for an alarm, and 5 minutes for the
    sign of life, with 10 more as grace. Now revoke the API key in Healthchecks.

3. Put the ping key into a Secret. Run the command, paste the key, press Enter and then Ctrl+D:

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

    The last lines say where the alarms go. If you changed on Grafana's page who gets which alarm,
    the chart replaces it.

6. After some minutes, the check **Grafana** in Healthchecks is up. If it stays new, see
   [Grafana](#grafana). Then send a test alarm.

If a later version brings a new alarm, do step 2 again. If you forget it, the first alarm creates
its check, but a day after its end you get one more `DOWN` for no reason.

### Send a test alarm

1. Open a way to Grafana, and leave the command running:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-grafana" 3000
    ```

2. Open `http://127.0.0.1:3000` and log in. Go to **Alerting**, **Notification configuration**,
   **Contact points**. At **Healthchecks**, click **View**, then **Test**, then **Send test
   notification**.
3. The e-mail `DOWN | Test alarm` comes within a minute or two.
4. In Healthchecks, open the check **Test alarm** and click **Ping Now!**. The e-mail
   `UP | Test alarm` comes. Don't leave this out: while the check is down, a second test sends
   nothing.

### What leaves the site

A report has the name of the alarm, whether it is active or over, the link to this page, and those
of its labels that are called `edge`, `key`, `rule`, `secret` or `workload`. Questions and addresses
of visitors are never in it.

A NetworkPolicy can't name a host. So the chart opens port 443 of the four addresses of
`hc-ping.com`, and only for the Pod of Grafana. Another website at one of these addresses would be
open too. If Healthchecks moves, the reports stop, and the check [Grafana](#grafana) tells you.

### Change the ping key

Grafana also keeps the ping key in its database, where its administrators can read it. Who has it
can send false reports, but can't read or change a check. For a new key, revoke the old one in
Healthchecks, create the next, and replace the Secret. The last command lets Grafana start again and
read it:

```sh
kubectl --namespace "$OBS_NAMESPACE" delete secret depositarai-healthchecks
kubectl --namespace "$OBS_NAMESPACE" create secret generic depositarai-healthchecks \
  --from-file=ping-key=/dev/stdin
kubectl --namespace "$OBS_NAMESPACE" delete pod --selector \
  "app.kubernetes.io/instance=$OBS_RELEASE,app.kubernetes.io/component=grafana"
```

To stop the e-mails, empty `grafana.healthchecks.secret`, update the monitoring, revoke the ping
key, and pause the checks.
