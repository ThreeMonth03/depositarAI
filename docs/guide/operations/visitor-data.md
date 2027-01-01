# Visitor data

The site keeps some data about its visitors for a limited time, and then deletes it without your
help, once you have set up the deletion. This page says what is kept, how you check that it is really
deleted, and what you must do yourself:

- Before you open the site: [set up the deletion](#set-up-the-deletion)
- Once a month: [see that it is deleted](#see-that-it-is-deleted)
- When a visitor writes to you: [somebody asks you to delete a
  search](#somebody-asks-you-to-delete-a-search), or [asks for a copy](#somebody-asks-for-a-copy)

## What is kept, and for how long

| Data | Where | How long |
| --- | --- | --- |
| A conversation: the questions, the conditions and the results. With the public entry, also a code for the browser and one for the network. | Session Redis. If the visitor shares the search with us, the memory of the website server instead. | 30 minutes plus up to five extensions of 30 minutes each, and about one hour longer on disk |
| How often a visitor or a network has searched | Quota Redis | Until the counter ends, and about one hour longer in the file on the disk |
| The browser check, with the network address and the start of the browser's name | Memory of the program that checks (Anubis), never on the disk. This is `store` in [its settings](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/config/public-entry/antibot/policy.json). | At most 35 minutes |
| One event for each search from the website server, and one from the search API. One for each AI summary, click and rating. The question is masked, or also kept in full if you turn that on. | Logs of the Pods | Three files of 10 MiB for each container. A full file is deleted within two days. The one that is still being written stays until it is full, or until the Pod is replaced. |
| | Monitoring (Loki) | 1 year (365 days) |
| Signs of abuse, and requests with network address and browser if you turn that on | Logs of the Pods | As above |
| | Monitoring (Loki) | 6 months (180 days) |
| Requests at the [machine in front](machine-in-front.md) | Logs of its proxy, also of a stopped container | Three files of 10 MiB. The oldest one goes when the newest is full, and all of them when you remove the container. |
| A search that the visitor [shares with us](#let-visitors-share-a-search) | A folder of its own | 7 days |
| Counts without persons: searches, errors, times, countries | Monitoring (Prometheus) | 13 months (395 days) |

The periods of the monitoring are the defaults, and you can only [make them
shorter](../reference/limits.md#limits-that-you-can-change). The seven days of a shared search are
fixed. **A shorter period also deletes the older
data,** soon after the update and for good.

The search API also keeps translations and scores in memory for a while. What
the browser of a visitor keeps is on the privacy page of the site, and only the visitor can delete
that. Leave the slow log and the audit log of OpenSearch off, because they would write down
searches too.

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
| Whether there is an AI summary | `models.answer` and `models.reranker.enabled` in the same values, because it needs both models |
| Whether visitors can download the catalog file | `inputs.catalogDownload` in the same values |
| Whether there are a human check with its cookies, limits for each visitor and blocks | `publicEntry.enabled` in the same values |
| Whether visitors can [share a search](#let-visitors-share-a-search) | `sharedSearches.enabled` in the same values, if the site has a language model |
| Whether it counts countries | `collectCountry` in the settings of the monitoring |

If this ConfigMap is missing, the page says that it can't show the periods at the moment, or whether
countries are counted. This happens when the monitoring is older than the site, so [update the
monitoring](alarms-by-e-mail.md#set-it-up) first. If your site has no monitoring at all, set
`monitoringKeepsLogs=false`. Set it to `true` before the monitoring gets the log of the first
search, or the page says that nobody keeps these logs. This setting changes only the page. What the
monitoring collects is in its own setting `collectLogs`, which only the [small
monitoring](monitoring.md) turns off.

## What was in force

The settings of today may not be those of the day that somebody asks about. `make release` writes
them into the journal of the host after each release. This shows the settings of one day, which
starts at midnight UTC. Set the [names in the commands](../operations.md#names-in-the-commands)
first:

```sh
sudo journalctl --output=cat --grep='^\{"visitor_data":' \
  _SYSTEMD_UNIT=depositarai-k3s-release + SYSLOG_IDENTIFIER=depositarai-visitor-data |
  python3 scripts/depositarai.py visitor-data 2027-01-20
```

The first line is the last one from before that day. Each other line is a change on that day, with
its time in `at`:

| In the line | What it means |
| --- | --- |
| `namespace` | The site that the line is about. The command leaves out the lines of another site. |
| `commit` | The version of the site |
| `raw_questions` and `addresses` in `records` | Whether the logs also got the questions in full, and the network addresses |
| `monitoring` in `records` | For how many days the monitoring kept its data. `null` means that there was none. If the name is missing, the site didn't know the days. |
| `ai_services` | For each language model, who ran it. `null` is a model of your own. If the name is missing, the site had none if `literal_search` in `features` is `true`. Otherwise the line doesn't say it, so look at your notes. The services of [your agents](your-own-agents.md#other-services) aren't here, so write those down yourself. |
| `retention_days` | For how many days a shared search was kept |
| `features` | Which parts the site had. If the name is missing, it had all of them. |

If the command prints one of these messages, it ends with 1, because the lines alone don't answer
the question. Then look at your notes about the releases, and at `helm history` of the site and of
the monitoring:

| Message | Why |
| --- | --- |
| `Missing or unreadable history` | There is no line, a line is damaged or has no time, or a release couldn't read the settings. |
| `No line is from before this day` | The first line holds only from the time in `at`. The journal has deleted the one before it, or nobody had written one yet. |
| `A line doesn't name its site` | Older versions didn't write the `namespace`. If only one site has ever run on this machine, the line is about that one. Otherwise it can be about another site. |

**Write the settings down yourself** after `install`, after a change of the monitoring alone, and
after you have gone back by hand. Wait until the privacy page shows them, and then run this in Bash:

```sh
set -o pipefail
python3 scripts/depositarai.py visitor-data --record "$SITE_NAMESPACE" |
  systemd-cat -t depositarai-visitor-data
```

The journal deletes its old lines at some time. So copy these lines into a file now and then, and
[keep it elsewhere](recovery.md#what-to-keep-elsewhere). The command reads them from a file in the
same way. If you turn the questions in full off, the older lines still have them.

## See that it is deleted

Look once a month, and after each restart of the machine. Run these commands on the host, with the
[names in the commands](../operations.md#names-in-the-commands):

```sh
systemctl list-timers 'depositarai-*'
kubectl --namespace "$SITE_NAMESPACE" get pods session-redis-0 quota-redis-0
sudo find /var/log/pods -path "/var/log/pods/${SITE_NAMESPACE:?}_*" \
  -name '*.log.*' -mmin +2880
```

1. `depositarai-k3s-expiry.timer` must have run in the last 24 hours, and have a next time. If
   visitors can share searches, `depositarai-trace-expiry.timer` must have run in the last hour. If
   that one is a user unit, use `systemctl --user` with its account.
2. Both Redis Pods must show `1/1`. Each one writes a new file without the old data every hour, and
   isn't ready any more if this hasn't worked for two hours. A site without the public entry has no
   `quota-redis-0`.
3. The last command must print nothing. It looks for full log files that are older than 48 hours. If
   the timer covers more namespaces, run the command for each of them.

For the monitoring, first see in which folders its volumes are. Set `qa_volume` to the folder of the
question log claim ending in `-qa-0`, and `access_volume` to that of `-access-0`.
The last two commands must print nothing:

```sh
kubectl get pv --output \
  'custom-columns=CLAIM:.spec.claimRef.name,LOCAL:.spec.local.path,HOST:.spec.hostPath.path'
sudo find "$qa_volume/chunks/fake" -type f -mtime +366
sudo find "$access_volume/chunks/fake" -type f -mtime +181
```

The numbers of days here fit the defaults. If your periods are others, take one day more than yours.
If a command prints a file, read the log of the compactor in this Loki to find out why it was left,
and don't delete files of a running Loki by hand. A site that is younger than a year can't prove
much with the last two commands. There, the test in [Set up the deletion](#set-up-the-deletion) is
the proof.

## Somebody asks you to delete a search

Normally you delete no single record, because nobody can tell whose it is. But the privacy page of
the site says that people can ask you to delete a question that has something to identify them. They
write the words of it and the approximate time. On a site without language models, they write the
approximate time and the filters that they set. **Answer within 30 days** whether you delete the
search. In Taiwan, the rules for this are in Articles 11 and 13 of the Personal Data Protection Act.
If you need longer, you can take up to 30 more days once, but you must tell the person in writing
why. This page isn't legal advice.

### Find it

A record doesn't say whose it is, so the words and the time are the only way to it. Ask the person
for both, and for the time zone. If the person has [shared the search](#let-visitors-share-a-search)
with you, the ID that the page showed leads to that record. Don't ask for an identity card or a
cookie: there is nothing in the records that you could compare them with.

The monitoring keeps two kinds of logs, and Grafana shows them under two names. **Questions and
feedback** has the searches, AI summaries, clicks and ratings. **Access and abuse** has the requests
that the entry refused or found unusual.

1. **Find the question.** In [Grafana](alarms-by-e-mail.md#send-a-test-alarm), open **Explore** and
    choose **Questions and feedback**. Set the time to an hour before and after the search, and look
    for a harmless word of the question:

    ```text
    {event="turn"} |= "水質"
    ```

    Most searches have two lines, from `web` and from `conversation-api`. If you are sure that this
    is the question, copy its `session_id` and its time.

    **Never type a name or a number of the person,** because Loki writes your query into its own
    log. If the question has no harmless word, leave out `|= "水質"`, and read all questions of that
    time. An e-mail address shows as `[EMAIL]`, and a telephone number as `[PHONE]` if it begins with
    `+` or is a Taiwanese one with the `0` in front. You can look for that. Some searches have [no
    words in the log](../reference/logs.md#which-words-are-kept), and a message about distress has no
    line at all. If nothing fits, go on with [your answer](#answer-the-person).

2. **Confirm which questions to delete.** Ask whether the person means one answer or the whole
    conversation. A conversation lasts at most three hours. In both stores, set the time from
    three hours before the question to three hours after it. Find the conversation in **Questions and
    feedback**:

    ```text
    {job=~".+"} |= "<session_id>"
    ```

    For the whole conversation, start your list with its `session_id` and all its `request_id` values.
    For one answer, begin with its line from `web`, because the one from `conversation-api` has no
    `turn_version`. Take only the request IDs with the same number, including the summaries, clicks
    and ratings. Leave out the session ID, because it would match the other answers too.

    Join the full IDs with `|`. Search both **Questions and feedback** and **Access and abuse**:

    ```text
    {job=~".+"} |~ "<request_id>|<request_id>"
    ```

    Follow both `request_id` and `upstream_request_id`. Routine gateway lines may survive only
    in the Pod logs. Before deleting anything, check the files in step 3 below. Repeat both searches
    and the file check with each new ID until the list stops growing. Record the count in each store
    for the final list, including zero. Use **Instant** at the end of this interval to count all
    matches, even if Explore shows only the first lines:

    ```text
    sum(count_over_time({job=~".+"} |~ "<request_id>|<request_id>" [6h])) or vector(0)
    ```

### Decide

Delete the search if its question identifies the person, the words and the time fit it and no other
one, and nothing speaks against it. For example, the law may require the record, or somebody may be
looking into a misuse of the site just now. Then you may refuse. If two searches fit, ask for a more
exact time, and don't tell what the other one was about. A shared search needs only its ID.

### Delete it

1. **Wait until the conversation has ended everywhere.** Allow up to three hours
    from its start, and up to an hour longer for the files of Redis. Look at these files as in step 3 of
    [After a time offline](#after-a-time-offline). All of them must be newer than the end of the
    conversation.

2. **Delete the shared record,** if there is one, also if the sharing is off now. [Read a
    record](../reference/logs.md#read-a-record) says who may run this, and what the two names mean.
    The first command shows whether it is the right one, and the last list must not have it any more:

    ```sh
    python3 scripts/depositarai.py shared-searches inspect --root "$trace_root" \
      --shared-search-id "$record_id"
    python3 scripts/depositarai.py shared-searches delete --root "$trace_root" \
      --shared-search-id "$record_id"
    python3 scripts/depositarai.py shared-searches inspect --root "$trace_root"
    ```

3. **Delete the log files on the host,** because the collector can read them again when it restarts.
    Set the [names in the commands](../operations.md#names-in-the-commands), and `ids` to the list
    from above, with complete IDs only. Before deletion, this lists every matching file:

    ```bash
    valid='^([0-9a-f]{32}|[0-9a-f]{64})(\|([0-9a-f]{32}|[0-9a-f]{64}))*$'
    join='/^[^ ]+ (stdout|stderr) [PF] / {
        stream = $2; flag = $3
        sub(/^[^ ]+ (stdout|stderr) [PF] /, "")
        part[stream] = part[stream] $0
        if (flag == "P") next
        $0 = part[stream]; delete part[stream]
      }
      { print }'
    [[ $ids =~ $valid ]] || echo "Correct ids first. One of them isn't complete."
    [[ $ids =~ $valid ]] &&
      sudo find /var/log/pods -path "/var/log/pods/${SITE_NAMESPACE:?}_*" -type f \
        -exec bash -o pipefail -c '
          ids=$1; join=$2; shift 2
          for file; do
            gzip -cdf -- "$file" | awk "$join" |
              awk -v ids="$ids" -v file="$file" \
                "\$0 ~ ids {found=1} END {if (found) print file}" || exit 1
          done
        ' bash "$ids" "$join" {} +
    ```

    Keep this shell open. For each path, set `file` to that name. Both commands use
    `join` to put the parts of each Pod log entry together. This shows the pairs of IDs:

    ```bash
    set -o pipefail
    sudo gzip -cdf -- "${file:?}" |
      awk "$join" |
      jq -Rr --arg ids "${ids:?}" 'fromjson?
        | select(.upstream_request_id != null and .upstream_request_id != "")
        | select([.request_id, .upstream_request_id]
          | any(strings | test("^(" + $ids + ")$")))
        | [.request_id, .upstream_request_id] | @tsv'
    ```

    Then delete each closed file, which has `.log.` in its name. All of it goes, with the records of
    other people in it, so look first whether you still need one of them:

    ```bash
    if [[ ${file:?} == *.log.* ]]; then
      sudo rm -- "$file"
    else
      echo "$file is still in use. Restart its part first."
    fi
    ```

    For a file ending in `.log`, [restart the part](release-by-hand.md#restart-one-part) or wait for
    the next release. Kubernetes then deletes the folder of the old Pod with this file. Repeat the
    first command, and go on only when it succeeds and prints nothing.

4. **Look at the machine in front,** if there is one. Its proxy logs the requests with their IDs, but
    without a question. Set `ids` there too, and `container` to each container of the proxy in turn,
    also to a stopped one. The last command counts the lines with one of the IDs:

    ```bash
    docker ps --all
    set -o pipefail
    docker logs "${container:?}" 2>&1 | awk -v ids="${ids:?}" '$0 ~ ids {n++} END {print n+0}'
    ```

    Require zero for every container. If a stopped container has some, remove it with `docker rm "$container"` when you don't need it
    any more to go back. A running one loses its oldest lines by itself when its three files are
    full. If you can't wait for that, [set up the machine
    again](machine-in-front.md#set-up-the-machine) and then remove the old container.

5. **Delete the lines in both Lokis.** The first one has **Questions and feedback**, and the second
    one **Access and abuse**. Open a way to each, in a terminal of its own with the same names, and
    leave both commands running:

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-qa" 3100
    ```

    ```sh
    kubectl --namespace "$OBS_NAMESPACE" port-forward "service/$OBS_RELEASE-obs-access" 3101:3100
    ```

    In a third terminal, set `ids` again, and set `from_utc` and `to_utc` to the same interval
    around the question, for example `2027-01-20T08:00:00Z`. This must print `204` twice:

    ```bash
    (
      for port in 3100 3101; do
        curl --silent --show-error --fail --output /dev/null --write-out '%{http_code}\n' \
          --request POST --get "http://127.0.0.1:$port/loki/api/v1/delete" \
          --data-urlencode "query={job=~\".+\"} |~ \"${ids:?}\"" \
          --data-urlencode "start=${from_utc:?}" \
          --data-urlencode "end=${to_utc:?}" || exit 1
      done
    )
    ```

    After five minutes, repeat the two searches in Grafana with the same IDs and times.
    Both counts must be zero. About a day later, set `ids`, `from_utc` and `to_utc` to the same values.
    Check that both stores have carried out this deletion. This must print `processed` twice:

    ```bash
    (
      set -o pipefail
      query="{job=~\".+\"} |~ \"${ids:?}\""
      start=$(date -u -d "${from_utc:?}" +%s) || exit 1
      end=$(date -u -d "${to_utc:?}" +%s) || exit 1
      for port in 3100 3101; do
        curl --silent --show-error --fail --max-time 20 \
          --max-filesize 1048576 \
          "http://127.0.0.1:$port/loki/api/v1/delete" |
          jq -e -s --arg query "$query" --argjson start "$start" \
            --argjson stop "$end" '
              length == 1 and (.[0] | map(select(.query == $query and
                .start_time == $start and .end_time == $stop))
                | length > 0 and all(.status == "processed"))' \
            > /dev/null || exit 1
        echo processed
      done
    )
    ```

    Then Loki writes how many lines there were. `deleted_lines` must be the numbers that you wrote
    down. Lines with another number belong to other deletions of these two days:

    ```bash
    for layer in qa access; do
      kubectl --namespace "$OBS_NAMESPACE" logs "statefulset/$OBS_RELEASE-obs-$layer" \
        --container "$layer" --since 48h | grep 'marked as processed'
    done
    ```

6. **Delete the copies that people have made,** such as downloaded lines, exports, reports,
    screenshots and mails. Ask your colleagues for theirs. [What you must delete
    yourself](../reference/logs.md#what-you-must-delete-yourself) lists those of a shared search. If
    you have a copy of a disk of the site, write down that this search is still in it. After you
    have restored such a copy, delete the search again before visitors come in.

### Answer the person

- **Deleted:** say so when the last step above is done. If your site or one of its agents uses a
  service outside, say also that this service may have received the question too, and that you can't
  delete it there.
- **Not found:** say that no search fits these words and this time. Other words or a more exact time
  can help, because we keep no account with a search, and not the address of the connection either.
  Leave out the part about the address if `observability_access` was on at that time.
- **Refused:** say so. The privacy page doesn't promise a reason.

## Somebody asks for a copy

In Taiwan, people can also ask what you have about them, and for a copy. **Answer within 15 days.** If
you need longer, you can take up to 15 more days once, but you must tell the person in writing why
(Articles 10 and 13 of the same Act). Nobody has asked us yet, so these steps are untried.

- **A shared search:** its ID is the proof, because only the page of this visitor showed it.
  `shared-searches export` [copies the record](../reference/logs.md#read-a-record) into a new folder.
  Read it before you send it, and delete the folder afterwards.
- **Any other record: don't send it.** Nothing in it says whose it is, and somebody else can know the
  words and the time of a question too. So nobody can prove that a search was theirs. An address in
  the logs proves it no better, because many people can share one.

In both cases, say [what you keep and for how long](#what-is-kept-and-for-how-long), that there
is no account, and a name only if somebody typed one, and which services got the questions. The page
**Data and privacy** of your site has all of this. Say also that the person can [ask you to delete a
search](#somebody-asks-you-to-delete-a-search).

## Somebody official asks about a search

The police or a court may want to know who made a certain search. This is what the records show, and
what they don't:

- **What was asked, and when.** You can find a question by its words, with its time, its conditions,
  its results and the clicks. E-mail addresses, the numbers of Taiwanese IDs and [many telephone
  numbers](../reference/logs.md#which-words-are-kept) in it are masked, unless your site also keeps
  the question in full. A network address that somebody typed isn't masked. All searches of one
  conversation belong together for up to three hours.
- **Not who it was.** There is no account, and a name only if somebody typed one. Two conversations of
  one person aren't connected.
- **Perhaps the network address.** By default, no log of the site has it. Only if
  `observability_access` in `entryPolicy` was on at that time, **Access and abuse** has the address
  and the browser of the request. [Find it](#find-it) says how you find the lines of one search.

[What was in force](#what-was-in-force) shows whether it was on, and for how long the logs were
kept. Don't hand over anything by yourself. Ask your legal office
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
    new file. If visitors can share searches, start `depositarai-trace-expiry.service` too. A site
    without the public entry has no store for quotas, so leave out `pod/quota-redis-0` here and
    `quota` in the next command:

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

1. Make a folder on a local disk of the machine for `sharedSearches.hostPath`. It belongs to the group of the
   website server and has the mode 2770. In it, make the folder `records`, which belongs to the user
   of the website server and has the mode 0700. If the label of the node differs from its host name,
   set `sharedSearches.nodeHostname` to the label.
2. Put `trace-allowance-key` with 64 hexadecimal digits into the Secret `site-notice`, but don't
   type it into a command. People who want something deleted write to `operator.email`.
3. Install `depositarai-trace-expiry.service.example` and its timer from `deploy/systemd`, for the
   user of the website server. `--root` is the folder `records`.
4. Test the hourly timer. Put a made-up record that has ended and one that hasn't into the folder.
   After the next run, **go on only if** exactly the first one is gone. Then delete the other one.
5. [Release](release.md#the-steps) with `sharedSearches.deletionTimerVerified=true` and `sharedSearches.enabled=true`. Share a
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
   with four [local volumes](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#local-volumes-on-one-node)
   or other bounded storage. Set `questionLogs.retentionDays=1` and `access.retentionDays=1`.
   Then [see that it deletes](#test-the-deletion-of-the-monitoring), and [change
   them](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#change-a-setting)
   to the real periods.
4. **Shared searches,** if visitors may share them: the test in step 4 of [the section
   above](#let-visitors-share-a-search).
5. **The machine in front,** if there is one. Its proxy starts only if its own log is limited too.
   [Take the maintenance page off](machine-in-front.md#take-the-maintenance-page-off) after all
   other steps.

### Test the deletion of the monitoring

Nobody can come in yet, so make both records from the machine itself:

1. Open [a way to the site](install.md#open-a-way-to-the-site), and search for a made-up topic. In
   Grafana, [find this search](#find-it) in **Questions and feedback**.
2. With the public entry, open the way to the listener again and set the names, as in [Check the
    listener](machine-in-front.md#check-the-listener-without-visitors). Then ask for the home page
    so often that the entry refuses some requests:

    ```bash
    known=(--cert "$TEST_CLIENT_CRT" --key "$TEST_CLIENT_KEY")
    curl --disable --noproxy '*' --connect-to ::127.0.0.1:18443 --cacert "$TEST_SERVER_CA" \
      "${known[@]}" --parallel --parallel-max 20 --silent --output /dev/null \
      --write-out '%{http_code}\n' "$PUBLIC_ORIGIN/?n=[1-300]" | sort | uniq -c
    ```

    Some answers must be `429`. In Grafana, **Access and abuse** must then have a line for
    `{job="public-edge", event="rate_limit"}`.

3. Three hours later, set `qa_volume` and `access_volume` as in [See that it is
    deleted](#see-that-it-is-deleted). This notes all files that the monitoring has so far, and so also
    those with both records. It must print some, and with the public entry some of each volume:

    ```sh
    sudo find "$qa_volume/chunks/fake" "$access_volume/chunks/fake" -type f | tee ~/test-records
    ```

4. Two days after the search, set the two names again, and look for these files. **Go on only if**
    this shows the two folders, and says `No such file or directory` for every file of the list:

    ```sh
    xargs -d '\n' sudo ls -d "${qa_volume:?}/chunks" "${access_volume:?}/chunks" <~/test-records
    ```

An empty search in Grafana proves nothing, because Loki shows no record that is older than its
period, even if the file is still there.
