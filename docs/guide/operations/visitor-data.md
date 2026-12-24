# Visitor data

What the site keeps about visitors, for how long, and what you have to set up so that
it is really deleted. Do the setup before the first visitor comes in.

## What is kept, and for how long

| Data | Where | How long |
| --- | --- | --- |
| A conversation: the questions, the conditions and the results | Session Redis | 30 minutes after it starts. The file on the disk still has it until Redis writes a new one, about an hour later. |
| How often a visitor or a network has searched | Quota Redis | Until the counter ends, and then in the file for about an hour |
| A browser check, with the network address and the start of the browser's name | Memory of Anubis, never on the disk | At most 35 minutes after it was opened or passed |
| A search that the visitor [shares with us](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SEARCH_TRACES.md) | A folder of its own | 7 days. An hourly timer deletes it. |
| Each search, click and rating as an event. The question in it is masked, or also in full if you turn that on. | Logs of the Pods | Until the log has been replaced: three files of 10 MiB for each container |
| | Monitoring (Loki) | 1 year (365 days) |
| Requests with network address and browser, if you turn that on, and signs of abuse | Logs of the Pods, and of the office VM | Three files of 10 MiB for each container |
| | Monitoring (Loki) | 6 months (180 days) |
| Numbers without persons: searches, errors, times, countries | Monitoring (Prometheus) | 13 months (395 days) |

If a disk of the monitoring gets full, old data goes earlier. [App
events](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/app-events.md)
lists what an event contains, and the
[monitoring chart](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#data-and-storage)
where it is stored.

No other part writes down what visitors do. Keep it like that: leave the slow log and
the audit log of OpenSearch off.

## Set up the deletion

Do all of these before the first visitor comes, and again when you move the site or start
a new office VM. Until all of them work, keep the site closed: leave the maintenance page on,
or the [listener for the VM](install.md#start-the-site) off if there is no VM yet.
Let nothing collect logs except for the test in step 4, and leave `rawQuestionEvents`
(questions in full), network addresses and shared searches off. Use only searches of your own.

**If one check fails, all of this stays closed.** Repair it first.

1. **Logs of the Pods.** The two values for k3s and the timer
   `depositarai-k3s-expiry.timer` are part of
   [Prepare the host](install.md#prepare-the-host). When you have tried both, set
   `sourceLogExpiryReady=true`. The chart doesn't accept full questions without it.
2. **Logs of the office VM.** Set `container_ids` to the container of the proxy. The
    last line must be `true`. [The start of the VM](office-entry.md#set-up-the-vm) checks
    the same:

    ```bash
    set -o pipefail
    docker inspect --format '{{json .HostConfig.LogConfig}}' "${container_ids[@]}" |
      jq -es 'length > 0 and all(.[]; .Type == "local" and
        .Config["max-size"] == "10m" and .Config["max-file"] == "3")'
    ```

3. **Both Redis stores.** There is nothing to install. Once an hour, Redis writes a new
    file without the old data. If this hasn't worked for two hours, the Pod isn't ready any
    more. So wait two hours after the start, and look:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" get pods session-redis-0 quota-redis-0
    kubectl --namespace "$SITE_NAMESPACE" exec session-redis-0 -- ls -l /data/appendonlydir
    kubectl --namespace "$SITE_NAMESPACE" exec quota-redis-0 -- ls -l /data/appendonlydir
    ```

    Both Pods must be ready, and no file may be older than two hours. If not, repair it at
    once, or [delete the data](#take-a-part-away-for-good). Also delete old copies of these
    files yourself, such as `dump.rdb` or a copy from a move.

4. **Monitoring.** Try the deletion once with a short period: install the monitoring chart
   with `qa.retentionDays=1` and `access.retentionDays=1`, and make a test event. Two
   days later, Loki must not find it any more, and the log of its compactor must say that it
   deletes. The counts in Prometheus must still be there. Then set the real periods.
5. **Shared searches,** if visitors may share them. See the next section.

Look at each timer after its first run and after every restart of the machine. It must be
turned on, active, and have a next time:

```sh
systemctl is-enabled depositarai-k3s-expiry.timer
systemctl list-timers depositarai-k3s-expiry.timer
```

### After a time offline

While the machine is off, nothing is deleted. So what is too old must go before visitors come
in, and before logs are collected again. k3s starts everything by itself. So do the first two
steps before you turn the machine off, or as soon as you see that it was off:

1. Show the [maintenance page](release.md#2-show-the-maintenance-page).
2. Stop the collector of the logs. `OBS_NAMESPACE` is the namespace of the monitoring:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" scale deployment \
      --selector app.kubernetes.io/component=alloy --replicas=0
    ```

3. When the machine runs again, delete what is too old. If visitors can share searches, start
    the service that deletes these too. Then wait for both Redis stores, which are ready only
    after they have written a new file:

    ```sh
    sudo systemctl start depositarai-k3s-expiry.service && echo "The old logs are gone."
    kubectl --namespace "$SITE_NAMESPACE" wait pod/session-redis-0 pod/quota-redis-0 \
      --for=condition=Ready --timeout=15m
    ```

    Right after the start, Kubernetes can still show the state from before. So look at the
    files of both stores too, as in step 3 of [the setup](#set-up-the-deletion). None may be
    older than the start of the machine.

4. **Go on only if each of these commands has succeeded.** Then start the collector again,
   with `--replicas=1`, and check [the rest of the site](recovery.md#after-a-restart-of-the-machine).
   At the end, take the page off.

## Let visitors share a search

This is off at first. When it is on, a visitor can agree that we keep one conversation
for seven days, to find out what went wrong in it.

1. Make a folder on a local disk of the machine for `trace.hostPath`. It belongs to the
   group of the website server and has the mode 2770. In it, make `records`, which
   belongs to the user of the website server and has the mode 0700. If the node has
   another host name than its label says, set `trace.nodeHostname` to the label.
2. Put two entries into the Secret `site-notice`: `trace-allowance-key` with 64
   hexadecimal digits, and `trace-deletion-contact` with the e-mail address for people
   who want something deleted. This address is public. Don't type either of them into a
   command, because it would then be in the history of your shell.
3. Install `depositarai-trace-expiry.service.example` and its timer from
   `deploy/systemd`, under the user of the website server. `--root` is the folder
   `records`. If it is a unit of the system, set `User=` and `Group=`. If not, the account
   needs lingering. Check the timer as in [Set up the deletion](#set-up-the-deletion).
4. Try it while the sharing is still off: put one made-up record that has ended and one
   that hasn't into the folder, and start the service. Only the first one may go. Then
   delete the other one too. **Stop if** the wrong one goes, or none.
5. [Release](release.md#the-steps) with `trace.expiryReady=true` and
   `trace.enabled=true`. In step 1 of the release, only the website server and the volume
   may change. Afterwards the claim must be `Bound` to your volume. Share a
   search yourself, and look for it in the folder. The file must have the mode 0600 and
   belong to the user of the website server.

If a record is damaged, the timer deletes it seven days after its last change. If the log
says `trace_prune_skipped`, it left a folder alone, because something in it isn't from the
website or has other rights than it should. As long as this is so, no new searches are
stored. Look at the folder in the same hour, and delete the record when its time is over. If
you can't tell when that is, delete it at once. When you turn the sharing off again, or go
back to an older version, leave the timer on until the folder is empty.

What visitors see, how they take back a record, and the limits are in
[shared searches](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SEARCH_TRACES.md).

## Take a part away for good

If a part is no longer used, its data must go too. Deleting a Pod or a Helm release isn't
enough:

1. Write down the names of its containers, claims and volumes, which volume belongs to which
   claim, and the reclaim policy of each volume. Then stop it. Nothing that still runs may
   use these volumes.
2. Delete each claim right after that, with `kubectl -n "$namespace" delete pvc "$claim"`.
   With the policy `Retain`, also delete the volume and the folder on the disk. Look at
   the disk: the folder must be gone. For Loki, there are claims of its own for the questions
   and for the network addresses.
3. For an office VM, remove the container and check that its log files are gone.
4. Look for copies: exports, dumps, screenshots and old folders of the office VM.
5. Leave the timers on until the logs and records of this part are gone.

If you only stop a part for a while, its data must still go on time. The timers delete logs
and shared searches also while the site is off. A Redis or a Loki that doesn't run deletes
nothing: start it again in time, or delete its data. `collectLogs=false` removes both Lokis
too, but leaves their volumes.

### Grafana

Grafana can keep the searches that its users type, and copies of dashboards. The chart turns
both off. If a volume from before is used again, let the new Grafana start once with the
settings of the chart, so that the database gets its present form, but let nobody log in
yet. Then stop Grafana, check that this is the right claim, set `grafana_db` to its
database, and empty these tables:

```bash
test -f "$grafana_db" && sqlite3 -batch -bail "$grafana_db" <<'SQL'
BEGIN IMMEDIATE;
DELETE FROM query_history_details;
DELETE FROM query_history_star;
DELETE FROM query_history;
DELETE FROM dashboard_snapshot;
COMMIT;
SELECT (SELECT count(*) FROM query_history_details)
     + (SELECT count(*) FROM query_history_star)
     + (SELECT count(*) FROM query_history)
     + (SELECT count(*) FROM dashboard_snapshot);
SQL
```

**Open Grafana only if** the command succeeds and prints `0`. Delete exported copies too.

## Conversations during a release or restart

A visitor can go on with the open page after a release, a rollback or a restart, as long as
the volume of the session Redis stays and 30 minutes haven't passed. The page keeps its
results, and asks for the state when the site is back. If the conversation is gone, it
offers a new search. A release that changes what is saved of a conversation ends all of
them, and going back from it does so too. After loading the page again, everybody starts
from the beginning.

An open page ignores what a newer site adds to its replies. If the release brings a new kind
of condition, the search already applies it, but the row of conditions shows it only after
loading the page again. A release also replaces the files of the page. So the page loads the
map and the English texts right after the first result. Without the map, visitors can still
choose a county or type coordinates.

There is room for 1,000 conversations at a time. After that, new visitors see that the
site is full.
