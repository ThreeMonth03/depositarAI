# Visitor data

What the site keeps about visitors, for how long, and what you have to set up so that
it is really deleted. Do the setup before the first visitor comes in.

## What is kept, and for how long

| Data | Where | How long |
| --- | --- | --- |
| A conversation: the questions, the conditions and the results | Session Redis | 30 minutes after it starts. The file on the disk still has it until Redis writes a new one, about an hour later. |
| How often a visitor or a network has searched | Quota Redis | Until the counter ends, and then in the file for about an hour |
| Whether a browser has passed the check | Quota Redis | The same |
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

Do all of these before you turn on `rawQuestionEvents` (questions in full), network
addresses or shared searches. If one of them doesn't work, leave these off.

1. **Logs of the Pods.** Give the k3s configuration the two values from
   [`phase2.yaml`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/k3s/host/phase2.yaml),
   `container-log-max-size=10Mi` and `container-log-max-files=3`, and restart k3s. Old
   files stay when a Pod is replaced, so install `depositarai-k3s-expiry.service`
   and its timer from `deploy/systemd` as well. When both work, set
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
   file without the old data. If that fails for two hours, the Pod isn't ready any more.
   Repair it before you go on. Delete old copies of these files yourself, for example
   from a move.
4. **Monitoring.** Look at the three periods in the values of the monitoring chart before
   you install it. Send in a test event, and check a day later that Loki has removed what
   is too old: the log of its compactor says so.
5. **Shared searches,** if visitors may share them. See the next section.

After a restart of the machine, look at the timers again. If the site was off for a
long time, let them run once before visitors come back.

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
   `records`. If it is a unit of the system, set `User=` and `Group=`.
4. Try it while the sharing is still off: put one made-up record that has ended and one
   that hasn't into the folder, and start the service. Only the first one may go. Then
   delete the other one too.
5. [Release](../operations.md#k3s-release-transaction) with `trace.expiryReady=true` and
   `trace.enabled=true`. Only the website server and the volume may change. Share a
   search yourself, and look for it in the folder.

If the log says `trace_prune_skipped`, the timer couldn't read a record. Look at the
folder in the same hour, and delete the record when its time is over. When you turn the
sharing off again, leave the timer on until the folder is empty.

What visitors see, how they take back a record, and the limits are in
[shared searches](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SEARCH_TRACES.md).

## Take a part away for good

If a part is no longer used, its data must go too. Deleting a Pod or a Helm release isn't
enough:

1. Write down the names of its containers, claims and volumes. Then stop it.
2. Delete its claim with `kubectl -n "$namespace" delete pvc "$claim"`. For volumes with
   `Retain`, also delete the volume and the folder on the disk.
3. Look for copies: exports, dumps, screenshots and old folders of the office VM.
4. Leave the timers on until the logs and records of this part are gone.

If you only stop a part for a while, its data still ends on time. Let the timers run, or
delete the data.

### Grafana

Grafana can keep the searches that its users type, and copies of dashboards. Turn off the
history of queries and both kinds of snapshots. If a volume from before is used again,
stop Grafana, set `grafana_db` to its database, and empty these tables:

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

The command must succeed and print `0`.

## Conversations during a release or restart

A visitor can go on with the open page after a release, a rollback or a restart, as long as
the volume of the session Redis stays and 30 minutes haven't passed. The page keeps its
results, and asks for the state when the site is back. If the conversation is gone, it
offers a new search. After loading the page again, everybody starts from the beginning.

There is room for 1,000 conversations at a time. After that, new visitors see that the
site is full.
