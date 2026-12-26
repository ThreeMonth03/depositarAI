# Visitor data

The site keeps some data about its visitors for a limited time, and then deletes it without your
help, once you have [set up the deletion](#set-up-the-deletion). This page says what is kept, how
you check that it is really deleted, and what you must do yourself.

## What is kept, and for how long

| Data | Where | How long |
| --- | --- | --- |
| A conversation: the questions, the conditions and the results | Session Redis | 30 minutes from its start, and about one hour longer in the file on the disk |
| How often a visitor or a network has searched | Quota Redis | Until the counter ends, and about one hour longer in the file on the disk |
| The browser check, with the network address and the start of the browser's name | Memory of the program that checks (Anubis), never on the disk | At most 35 minutes |
| One event per search, AI summary request, click and rating. The question is masked, or also kept in full if you turn that on. | Logs of the Pods | Three files of 10 MiB for each container. A full file is deleted within two days. The one that is still being written stays until it is full, or until the Pod is replaced. |
| | Monitoring (Loki) | 1 year (365 days) |
| Signs of abuse, and requests with network address and browser if you turn that on | Logs of the Pods, and of the [machine in front of the site](machine-in-front.md) | As above |
| | Monitoring (Loki) | 6 months (180 days) |
| A search that the visitor [shares with us](#let-visitors-share-a-search) | A folder of its own | 7 days |
| Counts without persons: searches, errors, times, countries | Monitoring (Prometheus) | 13 months (395 days) |

The privacy page of the site promises these times to the visitors. If a disk of the monitoring gets
full, old data goes earlier. No other part writes down what visitors do, so leave the slow log and
the audit log of OpenSearch off.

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
| Which of your agents sends data outside, and who gets it | `services` in the [settings file of the agents](your-own-agents.md#ask-another-service). A service outside that runs the answer model gets the messages for the agents too. |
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

If something is too old, delete it today, and then find out why it was left. A site that is younger
than a year can't prove much with the last two commands. There, the test in [Set up the
deletion](#set-up-the-deletion) is the proof.

## Somebody asks you to delete a search

The privacy page of the site says that people can write to you with the words of their question and
the approximate time. **Answer within 30 days** whether you delete the search. In Taiwan, the rules
for this are in Articles 11 and 13 of the Personal Data Protection Act. If you need longer, you can
take up to 30 more days once, but you must tell the person in writing why. This page isn't legal
advice.

### Find it

A record doesn't say whose it is, so the words and the time are the only way to it. Ask the person
for both, because only the one who searched is likely to know them. Don't ask for an identity card:
there is nothing in the record that you could compare it with.

The monitoring keeps two kinds of logs, and Grafana shows them under two names. **Questions and
feedback** has the searches, requests for AI summaries, clicks and ratings.
**Access and abuse** has the requests that the entry refused or found unusual.

1. **Find the question.** In [Grafana](alarms-by-e-mail.md#send-a-test-alarm), open **Explore** and
    choose **Questions and feedback**. Set the time to an hour before and after the search, and look
    for a harmless word of the question:

    ```text
    {event="turn"} |= "水質"
    ```

    Most searches have two lines, from `web` and from `conversation-api`. If you are sure that this
    is the question, copy its `session_id` and its time. If nothing fits, go on with [your
    answer](#answer-the-person).

    **Never type a name or a number of the person,** because Loki writes your query into its own
    log. If the question has no harmless word, leave out `|= "水質"`, and read all questions of that
    time. A telephone number or an e-mail address shows as `[PHONE]` or `[EMAIL]`, and you can look
    for that.

2. **Find the whole conversation.** So far, you have only one line of it. A conversation lasts at
    most 30 minutes, so set the time anew: from one hour before this question to one hour after it.
    This shows all its searches, requests for AI summaries, clicks and ratings:

    ```text
    {job=~".+"} |= "<session_id>"
    ```

    Copy each `request_id`, and join all of them with `|`. Look for this list in **Questions and
    feedback** and then in **Access and abuse**, where the entry may have written about the same
    requests. Write down how many lines each of the two shows:

    ```text
    {job=~".+"} |~ "<session_id>|<request_id>|<request_id>"
    ```

### Decide

Delete the search if its words really identify the person who asks, and nothing speaks against it.
For example, the law may require the record, or somebody may be looking into a misuse of the site
just now. Then you may refuse.

### Delete it

Wait until the search is 90 minutes old, because the site itself keeps the conversation until then.
If the person has shared the search with you, also [delete that
record](../reference/logs.md#read-a-record).

1. **Delete the log files first,** because the collector can read them again when it restarts. On
   the host, set the [names in the commands](../operations.md#names-in-the-commands), and `ids` to
   the list from above. The second command prints each file that has one of them:

    ```sh
    ids='<session_id>|<request_id>|<request_id>'
    sudo find /var/log/pods -path "/var/log/pods/${SITE_NAMESPACE}_*" -type f \
      -exec zgrep -lE -- "${ids:?}" {} +
    ```

    Delete a file with `.log.` in its name. A file that ends with `.log` is still in use, and its
    path names the Pod. [Restart this part](release-by-hand.md#restart-one-part), or wait for the
    next release. For `conversation-api-<slot>`, delete the Pod. **Go on only if** the command
    prints nothing.

2. **Delete the lines in both Lokis.** The first one has **Questions and feedback**, and the second
    one **Access and abuse**. Open a way to each, in a terminal of its own with the same names, and
    leave both commands running:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-qa" 3100
    ```

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-access" 3101:3100
    ```

    In a third terminal, set `ids` again, and set `from_utc` and `to_utc` to the two hours around
    the question, for example `2026-12-21T08:00:00Z`. This must print `204` twice:

    ```sh
    for port in 3100 3101; do
      curl --silent --show-error --output /dev/null --write-out '%{http_code}\n' \
        --request POST --get "http://127.0.0.1:$port/loki/api/v1/delete" \
        --data-urlencode "query={job=~\".+\"} |~ \"${ids:?}\"" \
        --data-urlencode "start=${from_utc:?}" --data-urlencode "end=${to_utc:?}"
    done
    ```

3. **See that they are gone.** After five minutes, the search for the whole list must show nothing
    any more in Grafana, in neither of the two. Loki deletes the lines from the disk one day later,
    and then writes how many there were. `deleted_lines` must be the numbers that you wrote down:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" logs "statefulset/$OBS_RELEASE-obs-qa" --container qa \
      --since 48h | grep 'marked as processed'
    kubectl --namespace "$OBS_NAMESPACE" logs "statefulset/$OBS_RELEASE-obs-access" \
      --container access --since 48h | grep 'marked as processed'
    ```

### Answer the person

- **Deleted:** say so when the last step above is done. If your site or one of its agents uses a service
  outside, say also that this service may have received the question too, and that you can't delete
  it there.
- **Not found:** say that no search fits these words and this time. Other words or a more exact time
  can help, because we keep neither an account nor the network address with a search.
- **Refused:** say so. The privacy page doesn't promise a reason.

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
  and the browser of the request, with the same `request_id` as the question.

The questions are deleted after a year, and the requests after six months, as in [the
table](#what-is-kept-and-for-how-long). Don't hand over anything by yourself. Ask your legal office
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
