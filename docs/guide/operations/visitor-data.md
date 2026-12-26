# Visitor data

[Set up deletion](#set-up-the-deletion) before opening the site. The table gives the defaults.
For a past search, [check the settings of that day](#what-was-in-force) first.

## What is kept, and for how long

| Data | Where | How long |
| --- | --- | --- |
| A conversation: the questions, the conditions and the results | Session Redis, or website memory for a shared search | 30 minutes from its start. Replies last up to 10 minutes. Redis rewrites its disk file about hourly. |
| How often a visitor or a network has searched | Quota Redis | Until the counter ends, and about one hour longer in the file on the disk |
| The browser check, with the network address and the start of the browser's name | Memory of the program that checks (Anubis), never on the disk | At most 35 minutes |
| A turn can have two events, from the website and the API. Summaries, clicks and ratings have their own events. The question is masked, or also kept in full if you turn that on. | Logs of the Pods | Three files of 10 MiB for each container. A full file is deleted within two days. The one that is still being written stays until it is full, or until the Pod is replaced. |
| | Monitoring (Loki) | 1 year (365 days) |
| Signs of abuse, and requests with network address and browser if you turn that on | Logs of the Pods | As above |
| Requests at the [machine in front](machine-in-front.md) | Proxy containers, including stopped ones | Three files of 10 MiB, replaced by size or when the container is removed |
| | Monitoring (Loki) | 6 months (180 days) |
| A search that the visitor [shares with us](#let-visitors-share-a-search) | A folder of its own | 7 days |
| Counts without persons: searches, errors, times, countries | Monitoring (Prometheus) | 13 months (395 days) |

The API also caches scores and translations in memory until the search expires. The browser can
keep a draft during verification, a search key and a link with the first question after `#`.
Only the visitor can clear browser history or copies of a link. Leave the slow log and the audit
log of OpenSearch off.

[Logs and events](../reference/logs.md#search-events) lists what an event contains.

In the logs of requests, a code stands for the address of the visitor, or for the network. Only if
you turn on `observability_access` in `entryPolicy`, the address itself is there too.

Each part makes this code with a random key of its own, which is only in its memory and which it
replaces every 24 hours. **You have nothing to do for that.** Older logs stay as they are. Nobody
can make their codes again, so they can't be compared with those of another day.

## What visitors can read about it

The pages **Data and privacy** and **Help** ask the website for whatever differs from site to site,
so that no sentence there becomes wrong because of a setting:

| What the page says | Where it comes from |
| --- | --- |
| Who runs the site, and the address for questions and deletions | `operator.name` and `operator.email` in the values of the site. The chart doesn't accept a public entry without them. |
| Whether the logs also have the questions in full | `rawQuestionEvents` in the same values |
| Whether they have network addresses | `entryPolicy.observability_access` in the same values. If you close the public entry, leave it on until the monitoring has deleted its old logs. |
| For how many days the monitoring keeps its data | The chart of the monitoring writes its `retentionDays` and `collectCountry` into the ConfigMap `monitoring-records` in the namespace of the site. The website reads it again for each visitor. |
| Whether [an AI service outside](models.md#use-a-service-on-the-internet) gets the questions, and who runs it | `models.answer.provider`, `models.scope.provider` and, if you set it, `models.summary.provider` in the same values. The chart doesn't accept a service without its provider. |
| Which of your agents sends data outside, and who gets it | `services` in the [settings file of the agents](your-own-agents.md#other-services). A service outside that runs the answer model gets the messages for the agents too. |
| Whether there is an AI summary | `models.reranker.enabled` in the same values |
| Whether visitors can download the catalog file | `inputs.catalogDownload` in the same values |
| Whether there are a human check with its cookies, limits for each visitor and blocks | `publicEntry.enabled` in the same values |
| Whether visitors can [share a search](#let-visitors-share-a-search) | `trace.enabled` in the same values |
| Whether it counts countries | It does if `collectCountry` is on there, and also if `observability_access` is on. With addresses in the logs, the monitoring counts the countries from them. |

If this ConfigMap is missing, the page says that it can't show the periods at the moment, or whether
countries are counted. This happens when the monitoring is older than the site, so [update the
monitoring](alarms-by-e-mail.md#set-it-up) first. If your site has no monitoring at all, set
`monitoringKeepsLogs=false`. Set it to `true` before the monitoring gets the first log of a visitor,
or the page says that nobody keeps these logs.

## What was in force

For one site, read the release journal in time order. Here the day starts at midnight UTC:

```sh
sudo journalctl --output=cat --grep='^\{"visitor_data":' \
  _SYSTEMD_UNIT=depositarai-k3s-release + SYSLOG_IDENTIFIER=depositarai-visitor-data |
  python3 scripts/depositarai.py visitor-data 2027-01-20
```

The first line gives the last settings before that day, if available. Each change that day adds a
line with its time, the site's commit and the same log switches and periods as the page.
Missing `features` means all features are on. `retention_days` applies only to sharing.
`monitoring: null` means off. A missing `monitoring` means the days are unknown.

A successful site release prints the entry after the checks. After changing monitoring alone,
a manual release or a rollback, wait for the settings to reach the page and record them too.
Use Bash and the account that can read the website Deployment and monitoring ConfigMap:

```sh
set -o pipefail
python3 scripts/depositarai.py visitor-data --record "$SITE_NAMESPACE" |
  systemd-cat -t depositarai-visitor-data
```

Check the journal for the new line. Keep these lines with your existing release records before
the journal rotates. For older days, feed the saved lines in order to the same command.
Keep one site's history at a time. If the first entry is later than the search, a release failed,
or a line says `unknown`, check the original release notes and both Helm histories for gaps.

The time marks a read-back. During a rollout, check both versions. A shorter period can hide
older lines from Loki queries before the disk copy is gone. Turning off raw questions or
addresses leaves earlier copies intact. Check the commit for the masking rules in force then.

## See that it is deleted

Look once a month, and after each restart of the machine. Run these commands on the host, with the
[names in the commands](../operations.md#names-in-the-commands):

```sh
systemctl list-timers 'depositarai-*'
kubectl --namespace "$SITE_NAMESPACE" get pods session-redis-0 quota-redis-0
sudo find /var/log/pods \( -path '/var/log/pods/depositarai*' -o -path "/var/log/pods/${SITE_NAMESPACE}_*" \) \
  -name '*.log.*' -mtime +2
```

1. `depositarai-k3s-expiry.timer` must have run in the last 24 hours, and have a next time. If
   visitors can share searches, `depositarai-trace-expiry.timer` must have run in the last hour. If
   that one is a user unit, use `systemctl --user` with its account.
2. Both Redis Pods must show `1/1`. Each one writes a new file without the old data every hour, and
   isn't ready any more if this hasn't worked for two hours.
3. The last command must print nothing. It looks for log files that should have gone already.

For the monitoring, first see in which folders its volumes are. Set `qa_volume` to the folder of the
claim that ends with `-qa-0`, and `access_volume` to that of `-access-0`. The other two commands
must print nothing:

```sh
kubectl get pv --output \
  'custom-columns=CLAIM:.spec.claimRef.name,LOCAL:.spec.local.path,HOST:.spec.hostPath.path'
sudo find "$qa_volume/chunks/fake" -type f -mtime +366
sudo find "$access_volume/chunks/fake" -type f -mtime +181
```

These are checks for the defaults. Use each site's days plus one instead. File age is a clue,
so check the compactor and the actual records before removing anything. A site that is younger
than a year can't prove much with the last two commands. There, the test in [Set up the
deletion](#set-up-the-deletion) is the proof.

## Somebody asks you to delete a search

The privacy page of the site says that people can write to you with the words of their question and
the approximate time. **Answer within 30 days** whether you delete the search. In Taiwan, the rules
for this are in Articles 11 and 13 of the Personal Data Protection Act. If you need longer, you can
take up to 30 more days once, but you must tell the person in writing why. This page isn't legal
advice.

### Find it

Ask for the words and approximate time, with the time zone. For a shared search, ask for
the record ID shown on the page. Never ask for a session key, cookie or identity card.
Keep the request and your notes private. An ID links records, but doesn't prove who wrote them.

1. **Find the turn.** In Grafana, open **Explore** with **Questions and feedback**. Start an
   hour either side of the time. Use a harmless word, or omit the filter and read the lines
   locally. Loki logs queries, so never type personal details, even in a deletion request.

    ```text
    {event="turn"} |= "水質"
    ```

    Check both servers. A filter change may have no question. A private turn can have only
    result IDs, and recognized distress leaves no turn. Look for `[PHONE]`, `[EMAIL]` or
    `[TAIWAN_ID]` too. If nothing fits, check the source files and ask for a better time.

2. **Follow the conversation.** Copy the matching `session_id`. Search from before the first
   turn to after the last retry, summary, click or rating. Widen the range for uncertain times.
   Read all pages, including the first and last lines.

    ```text
    {job=~".+"} |= "<session_id>"
    ```

    Copy every `request_id`. In both **Questions and feedback** and **Access and abuse**,
    use the list below. Repeat on the source files too. When either `request_id` or
    `upstream_request_id` matches, add the other ID and repeat until no new ID appears.
    A rollback can give the browser and the website different IDs. Count matching lines
    separately in each Loki, including both copies of a turn.

    ```text
    {job=~".+"} |~ "<session_id>|<request_id>|<request_id>"
    ```

    For a private local copy of the JSON lines, set `known` to one confirmed request ID.
    This prints both ends of each link, whichever end you started with. Repeat with each new
    ID. Keep the copy with your other [copies to delete](#delete-it).

    ```sh
    jq -r --arg id "${known:?}" '
      select(.request_id == $id or .upstream_request_id == $id)
      | select(.upstream_request_id != null and .upstream_request_id != "")
      | [.request_id, .upstream_request_id] | @tsv
    ' "${lines:?}"
    ```

### Decide

Delete a confirmed match unless a duty to keep it or a current abuse investigation prevents it.
If two searches fit, ask for a narrower time without disclosing either search. A shared record
can be deleted by its own ID even when there is no matching turn.

### Delete it

1. **Check the live copies.** Ask the visitor to stop sharing and delete the record while the
   search is active. Otherwise wait for the search to expire and the website to reap it.
   Check that no request is still running. Allow for the API cache and the next **successful**
   Redis rewrite after expiry. A fixed wait alone proves nothing. Check both Redis Pods and
   their files as [after a restart](#after-a-time-offline), including old segments and temporary
   files in `/data`. The event ID can't open a session. Quotas expire by period, and the
   browser check, rate limits and blocks expire in memory. Don't clear a whole network's counts.

2. **Remove the shared record.** Use [the record folder](../reference/logs.md#read-a-record)
   even if sharing is off now. Check the ID and the search before deleting. The last command
   must show an empty list. If the record has gone already, check the copies anyway.

    ```sh
    python3 scripts/depositarai.py search-traces inspect --root "$trace_root" --session "$record_id"
    python3 scripts/depositarai.py search-traces delete --root "$trace_root" --session "$record_id"
    python3 scripts/depositarai.py search-traces inspect --root "$trace_root"
    ```

3. **Check source files.** In Bash, set `ids` to the confirmed IDs, separated by `|`.
   Use only complete lowercase hexadecimal IDs, 32 or 64 digits. Use the same check in each
   terminal. For each site namespace, including old ones, look in current and rotated files.
   The command prints paths only. A read error stops the check.

    ```bash
    valid='^([0-9a-f]{32}|[0-9a-f]{64})(\|([0-9a-f]{32}|[0-9a-f]{64}))*$'
    [[ $ids =~ $valid ]] || exit 1
    sudo find /var/log/pods -path "/var/log/pods/${SITE_NAMESPACE:?}_*" -type f \
      -exec sh -c 'ids=$1; shift; zgrep -lE -- "$ids" "$@" || test "$?" = 1' sh "$ids" {} +
    ```

    Confirm the links privately. Check old namespaces, ingress logs and any separate log
    collector too. Wait for rotation or [replace the affected Pod](release-by-hand.md#restart-one-part)
    under the site lease. Remove a closed file only with authority to lose the other lines.
    Never edit an open file. Repeat until no files match. Check that the collector has finished
    sending buffered lines before deleting from Loki.

4. **Check the machine in front.** List all containers, including the stopped proxy kept for
   rollback. For each proxy, set `container` to its ID. Check both streams and all retained
   files. A positive count means a match. A failed read is inconclusive.

    ```bash
    docker ps --all
    set -o pipefail
    docker logs "${container:?}" 2>&1 | awk -v ids="${ids:?}" '$0 ~ ids {n++} END {print n+0}'
    ```

    The proxy's local log rotates by size. Wait for the lines to rotate out or arrange a
    [replacement](machine-in-front.md#set-up-the-machine) under maintenance. Once the new
    proxy works and you no longer need the old one for rollback, remove the stopped container
    with `docker rm "$container"`. Check again, including old containers and any backups.

5. **Delete from each Loki that held lines.** Open a terminal for each of these commands:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-qa" 3100
    ```

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-access" 3101:3100
    ```

    In a third terminal set the checked `ids`, and `from_utc` and `to_utc` to UTC times
    bracketing **all** matching lines, for example `2027-01-20T08:00:00Z`. Use only ports
    with confirmed matches. Each request must print `204`.

    ```bash
    for port in 3100 3101; do
      curl --silent --show-error --fail --output /dev/null --write-out '%{http_code}\n' \
        --request POST --get "http://127.0.0.1:$port/loki/api/v1/delete" \
        --data-urlencode "query={job=~\".+\"} |~ \"${ids:?}\"" \
        --data-urlencode "start=${from_utc:?}" --data-urlencode "end=${to_utc:?}" || exit 1
    done
    ```

    A 204 means accepted. Loki deletes after its delay. Set `port` to each port in turn and
    repeat this until it prints `processed`:

    ```sh
    curl --silent --show-error --fail --max-time 20 --max-filesize 1048576 \
      "http://127.0.0.1:$port/loki/api/v1/delete" |
      jq -e 'length > 0 and all(.[]; .status == "processed")' > /dev/null && echo processed
    ```

    Match the time and `deleted_lines` in the logs below against your counts. Repeat the
    searches in both systems. Verify the old chunks have gone from the volumes, including any
    retained volumes. A blank result alone can mean the lookback was shortened or the query
    already filters those lines.

    ```bash
    for layer in qa access; do
      kubectl --namespace "$OBS_NAMESPACE" logs "statefulset/$OBS_RELEASE-obs-$layer" \
        --container "$layer" --since 48h | grep 'marked as processed'
    done
    ```

6. **Check copies you made.** Follow [the list of copies](../reference/logs.md#what-you-must-delete-yourself).
   Include exports, evaluation plans, reports, screenshots, downloaded logs, support mail,
   snapshots and backups of the site, proxy, Redis, monitoring and shared folder. Look for
   excerpts and translations as well as IDs. Ask each holder to remove their copy and confirm.
   For a backup you can't edit, keep it out of use until it expires or is destroyed. If you
   restore it, repeat the deletion before opening the site. Record the outcome for each copy
   and the next check, without copying the question again.

### Answer the person

Say what you deleted and what is still pending. Confirm completion only after the checks above.
If a service outside received the question or file excerpts, explain that its own rules apply.
If you found no match, say which times and copies you checked. If you refuse, say so.

## Somebody official asks about a search

The police or a court may want to know who made a certain search. This is what the records show, and
what they don't:

- **What was asked, and when.** You can find a question by its words, with its time, its conditions,
  its results and the clicks. Telephone numbers, e-mail addresses and identity numbers in it are
  masked, unless your site also keeps the question in full. All searches of one conversation belong
  together, but a conversation lasts at most 30 minutes.
- **Not who it was.** There is no account and no name. Two conversations of one person aren't
  connected.
- **Perhaps the network address.** By default, no log of the site has it. Only if
  `observability_access` in `entryPolicy` was on at that time, **Access and abuse** has the address
  and the browser of the request. Follow both IDs if the request changed hands.

Check the [periods of that day](#what-was-in-force) and the local files. Don't hand over anything by yourself. Ask your legal office
who may request what. This isn't legal advice.

## After a time offline

Nothing is deleted while the machine is off, so old data must go before visitors come in and before
logs are collected again. k3s starts everything by itself. So do the first two steps before you turn
the machine off, or as soon as you see that it was off:

1. Show the [maintenance page](release.md#show-the-maintenance-page).
2. Stop the program that collects the logs, with the [names in the
    commands](../operations.md#names-in-the-commands):

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" scale deployment \
      --selector app.kubernetes.io/component=alloy --replicas=0
    ```

3. When the machine runs again, delete the old logs, and wait until both Redis stores have written a
    new file. If visitors can share searches, start `depositarai-trace-expiry.service` too:

    ```sh
    sudo systemctl start depositarai-k3s-expiry.service && echo "The old logs are gone."
    kubectl --namespace "$SITE_NAMESPACE" wait pod/session-redis-0 pod/quota-redis-0 \
      --for=condition=Ready --timeout=15m
    ```

    Right after the start, Kubernetes can still show the state from before. So look at the files
    too. None may be older than the start of the machine:

    ```sh
    for store in session quota; do
      kubectl --namespace "$SITE_NAMESPACE" exec "$store-redis-0" -- ls -l /data/appendonlydir
    done
    ```

4. If all of this has worked, start the collector again with `--replicas=1`. Then go on with [the
   other checks after a restart](recovery.md#after-a-restart-of-the-machine).

## Take a part away for good

If you stop using a part, its data must go too. Deleting a Pod or a Helm release isn't enough:

1. Write down its claims and volumes, and the reclaim policy of each volume. Then stop the part.
2. Delete each claim with `kubectl --namespace "$namespace" delete pvc "$claim"`. If the policy is
   `Retain`, also delete the volume and its folder on the disk. Look at the disk: the folder must be
   gone. Loki has two claims, one for the events and one for the requests.
3. Delete copies: exports, dumps, screenshots, and old folders of the machine in front.
4. Leave the timers on until the logs and the shared searches of this part are gone.

A Redis or a Loki that you stop only for a while deletes nothing meanwhile. So start it again in
time, or delete its data.

### Grafana

Grafana can keep what its users search for, and copies of dashboards. The chart turns both off. If
you use a volume from before, let Grafana start once with the chart and stop it again, before
anybody logs in. Then set `grafana_db` to its database, and empty these tables:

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

**Open Grafana only if** this prints `0`.

## Let visitors share a search

If you turn this on, a visitor can agree that you keep one conversation for seven days, to find out
what went wrong in it. [Shared searches](../reference/logs.md#shared-searches) says what visitors
see, and how you read a record or [delete one](../reference/logs.md#read-a-record) when somebody
asks for it.

1. Make a folder on a local disk of the machine for `trace.hostPath`. It belongs to the group of the
   website server and has the mode 2770. In it, make the folder `records`, which belongs to the user
   of the website server and has the mode 0700. If the label of the node differs from its host name,
   set `trace.nodeHostname` to the label.
2. Put `trace-allowance-key` with 64 hexadecimal digits into the Secret `site-notice`, but don't
   type it into a command. People who want something deleted write to `operator.email`.
3. Install `depositarai-trace-expiry.service.example` and its timer from `deploy/systemd`, for the
   user of the website server. `--root` is the folder `records`.
4. Test the timer: put a made-up record that has ended and one that hasn't into the folder, and
   start the service. **Go on only if** exactly the first one is gone. Then delete the other one.
5. [Release](release.md#the-steps) with `trace.expiryReady=true` and `trace.enabled=true`. Share a
   search yourself, and look for its file in the folder. It must have the mode 0600.

If the log of the service says `trace_prune_skipped`, a folder has something in it that isn't from
the website, or has other rights than it should. Until you repair that, no new searches are stored.
Look at the folder within the hour, and delete the record when its time is over or if you can't
tell.

When you turn the sharing off, the pages don't mention it any more. Leave the timer on until the
folder is empty, and until then delete a record if somebody asks for it.

## Set up the deletion

Do this before the first visitor comes, and again when you move the site. Until every check has
passed, keep the site closed, collect no logs except for the test in step 3, and leave
`rawQuestionEvents` (questions in full) and shared searches off.

1. **Logs of the Pods.** Set the two values for k3s, and install `depositarai-k3s-expiry.timer`, as
   in [Limit the logs of the machine](open-to-visitors.md#limit-the-logs-of-the-machine). When you
   have tried both, set `logCleanupConfirmed=true`. Without it, the chart accepts neither a public
   entry nor questions in full.
2. **Redis.** There is nothing to install. Two hours after the start, both Pods must be ready, as in
   [See that it is deleted](#see-that-it-is-deleted). Delete old copies of their files yourself,
   such as `dump.rdb` or a copy from a move.
3. **Monitoring.** [Install its
   chart](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md)
   with `qa.retentionDays=1` and `access.retentionDays=1`, and make a test event. Two days later,
   Loki must not find it any more, the log of its compactor must say that it deletes, and the counts
   in Prometheus must still be there. Then set the real times.
4. **Shared searches,** if visitors may share them: the test in step 4 of [the section
   above](#let-visitors-share-a-search).
5. **The machine in front,** if there is one. Its proxy starts only if its own log is limited too.
   [Take the maintenance page off](machine-in-front.md#take-the-maintenance-page-off) after all
   other steps.
