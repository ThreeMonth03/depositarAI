# Look after the site

This page has what you do regularly: see whether the site is well and whether the nightly
refresh worked, release a new version, go back to the old one, and answer an alarm. What
you do rarely has its own pages, such as [installing](operations/install.md),
[certificates](operations/certificates.md) and [repairs](operations/recovery.md).
[Visitor data](operations/visitor-data.md) says what the site keeps about people, and how you
delete it.

## How the site is built

```text
visitor → office VM → host with k3s

on the host: entry → website server → search API → index and models
```

| Word | Meaning |
| --- | --- |
| Host | The machine that runs the whole site. It has k3s, a small Kubernetes, which manages containers. |
| Office VM | The only address that visitors open. It passes requests on to the host, and shows the maintenance page. |
| Pod | One running program, such as the search API or the website server |
| Slot | A copy of the catalog with its own index and its own search API. The nightly refresh builds a new one and then moves the searches to it. The first slot is called `seed`. |
| Release | Putting a new version of the programs on the site. Helm does it, and keeps the last ten versions, which it calls revisions. So you can go back. |
| Site lease | A lock file on the host. Only the person who holds it may change the site. |
| Healthchecks | A service outside that writes to you when something is wrong. The office VM, the host and Grafana report to it. |
| Grafana | The program that watches the search, the certificates and the disk from inside |

[How it works](architecture.md) explains the parts.

## Is the site well?

Open the site and search for something. No other check says as much. Then look at these two:

```sh
cat /var/lib/depositarai-refresh-status/last-run.json
kubectl --namespace "$SITE_NAMESPACE" get pods
```

- The first command shows how the last refresh ended. The next section explains it.
- The second one lists all Pods. `STATUS` should be `Running`, and the two numbers under
  `READY` should be the same. `Completed` is normal for a job that has ended.

If nothing else is said, run the commands on this page on the host with your own account,
in a checkout of the code. [Names in the commands](#names-in-the-commands) says what
`SITE_NAMESPACE` is.

Two small programs also look every five minutes: the office VM opens the website, and the
host looks at how the last refresh ended. If something is wrong, you get an e-mail.

## Did the nightly refresh work?

It runs every night, and [What runs when](#what-runs-when) has the times. Look at `status`
in `/var/lib/depositarai-refresh-status/last-run.json`. Look at `ended_at` too, which is
when it ended, so that you know that this was last night. `last_success_at` is the last
time that it worked:

| Result | What it means | What to do |
| --- | --- | --- |
| `refreshed` | The searches use the new catalog. | Nothing |
| `unchanged` | Nothing changed at the source that matters for the search. | Nothing |
| `deferred` | There wasn't enough time or room, so the site keeps the old catalog tonight. | Nothing, if `last_success_at` is less than 50 hours old. If it is older or empty, find out why. |
| `skipped` | A first run of that night was cut off early. The refresh starts only once a day. | The same as with `deferred` |
| `paused` | Very much changed at once, or the model for the vectors is another one. The refresh waits for you. | Find out whether the source really changed that much, or whether the download went wrong. If the change is real, [accept it](operations/nightly-refresh.md#accept-a-large-change). |
| `failed` | Something broke, or the refresh didn't start on time. The site keeps the old catalog. | Read the log to see where it stopped. |

`refreshed` and `unchanged` both mean that it worked. The file doesn't say why something
failed, but the log does: [`stage`](operations/nightly-refresh.md#see-whether-it-worked) is the step where it
stopped, and `reason` or `exception` is the cause. This shows the log, whichever account runs the refresh:

```sh
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

A failed refresh never stops the site. The catalog is only a little older, so it can wait
until the next day.

## What runs when

| What | UTC | Taiwan | What it does |
| --- | --- | --- | --- |
| Nightly refresh | 19:30–20:48 | 3:30–4:48 | It gets the new catalog, and moves the searches to it at about 20:40, which is 4:40 in Taiwan. |
| Hourly check | Five past every hour | The same | It takes datasets out of the search that are no longer public. This can take 21 minutes. |
| Checks from outside | Every five minutes | The same | The office VM opens the website, and the host looks at how the last refresh ended. |
| Deletion of old logs | Every day at midnight, by the clock of the host | The same | It deletes [old logs of the containers](operations/visitor-data.md#what-is-kept-and-for-how-long). |
| Cleanup of old images | Monday, 6:17 | Monday, 14:17 | GitHub looks for images in the registry of this project that no release needs. It uses nothing on the host. |

At these times, leave the site alone:

| UTC | Taiwan | What you must not do |
| --- | --- | --- |
| 17:45–19:25 | 1:45–3:25 | Start a release or an update of k3s. You may have to go back, and that must end before the refresh. A repair must end by 19:25 too. |
| 19:25–20:48 | 3:25–4:48 | Release, repair or test anything |
| The first ten minutes of an hour | The same | Start a release, because the hourly check then has the lock |

## Before you change the site

1. **One person at a time.** Take the site lease. Your private notes say where it is, and
   [this step of a release](operations/release.md#2-show-the-maintenance-page) has the commands.
2. **Choose the time.** [What runs when](#what-runs-when) has the hours in which you must
   leave the site alone.
3. **The page first.** Show the maintenance page before you change something. When you are
   done, take it off and search at once. If there are no results, show it again.

### Names in the commands

Many commands on the pages for operators use the same names. Set them once in your shell:

| Name | What it is |
| --- | --- |
| `SITE_NAMESPACE` | The namespace of the site in k3s, `depositarai-shadow` |
| `KUBECONFIG` | The file that lets `kubectl` and `helm` into the cluster. k3s writes one for administrators to `/etc/rancher/k3s/k3s.yaml`. |
| `HELM_RELEASE` | The name of the Helm release. `helm list --namespace "$SITE_NAMESPACE"` shows it. |
| `REFRESH_ROOT` | The folder with the record of the nightly refresh |
| `SITE_LEASE` | The lock file of the site lease. It can be any empty file that everybody who looks after the site can read. |
| `EDGE_TLS_VM_DIR` | On the office VM, the folder of the running proxy |

`as_refresh` runs a command with the account of the refresh, which owns the folder
`REFRESH_ROOT`.
[Prepare](operations/release.md#prepare) defines it.

## Release a new version

It takes about ten minutes, and visitors see the maintenance page meanwhile. Look at [What
runs when](#what-runs-when) before you choose a time. [A new version, and the way
back](operations/release.md#the-steps) has the reasons, all steps, and what to do about
each result. In short:

1. **Prepare.** Get the newest `main` as in [Prepare](operations/release.md#prepare), and set
   the names there, such as `SITE` and `as_refresh`.
2. **See what would change.** This changes nothing on the site. It only lists the images and
    settings that would be different. If you didn't expect one of them, stop and find out why:

    ```sh
    make release ARGS="--pull-only $SITE"
    ```

3. **Take the site lease and show the maintenance page.** This command on the office VM shows
    the page:

    ```sh
    echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
    ```

    Open the website in a browser. Go on only when you see the maintenance page.

4. **Turn off the timer of the refresh, and release.** `release_receipt` at the end means
    that it worked:

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    make release ARGS="$SITE"
    ```

    If it fails, it usually goes back to the old version by itself. Read its last line, and
    look it up in [How it ended](operations/release.md#how-it-ended).

5. **Only if the image of a model changed:** ask the model the same questions as before the
   release, and compare the answers. Keep the ones from before in step 2, as
   [See what would change](operations/release.md#1-see-what-would-change) says.
6. **Take the maintenance page off, and search at once.** If there are no results, show the
    page again and go back to the old version. The command runs on the office VM too:

    ```sh
    rm -- "$EDGE_TLS_VM_DIR/maintenance"
    ```

7. **Finish.** This turns the nightly refresh on again:

    ```sh
    as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units
    ```

    Then give back the site lease, and write down the release as in
    [Finish](operations/release.md#6-finish).

## Go back

Do the same as for a release, but take the older commit in step 1. Search afterwards here
too, and write down this release.

- If the **catalog** is wrong and not the program, see
  [Leave a wrong catalog](operations/recovery.md#leave-a-wrong-catalog).
- Only if the release command itself doesn't work,
  [go back by hand with Helm](operations/release.md#go-back-by-hand).

## An alarm came

Every alarm is an e-mail from Healthchecks. `DOWN` at the start of the subject means that
something is wrong, and `UP` that it is over. Then comes the name of the alarm. While an
alarm lasts, no second e-mail comes.

Open the site and search for something first, to see how much visitors notice. If you see an
error code or a message that you don't know, look it up in
[Messages and codes](operations/messages.md).

| When to act | Subject of the e-mail | What it means |
| --- | --- | --- |
| **Now** | [`depositar-office-vm`](operations/alarms.md#depositar-office-vm) | The office can't open the website. |
| **Now** | [Search workload has unready…](operations/alarms.md#search-workload-has-unready-or-missing-pods) | A program of the search isn't ready. After a restart, this ends by itself within minutes. |
| **Now** | [Half or more of edge turn responses…](operations/alarms.md#half-or-more-of-edge-turn-responses-are-5xx) | At least half of the answers to searches are errors of the server (5xx). Searches that fail in another way don't count. |
| **Now** | [Many searches show only plain results](operations/alarms.md#many-searches-show-only-plain-results) | In half an hour, at least three searches, and at least half of those that needed the answer model, had to do without it. The model may hang, or too many people search at once. |
| **Today** | [Grafana](operations/alarms.md#grafana) | Nothing was heard from Grafana for 15 minutes. Until it is repaired, none of its alarms reaches you, so look at the site yourself. |
| **Today** | [Dataset visibility check stale](operations/alarms.md#dataset-visibility-check-stale) | For three hours, nobody has checked which datasets are no longer public. |
| **Next day** | [`depositar-k3s-refresh`](operations/alarms.md#depositar-k3s-refresh) | The last refresh failed, waits for you, came late or didn't run, or none has worked for 50 hours. |
| **Depends** | [Product certificate expires…](operations/alarms.md#product-certificate-expires-within-30-days) | A certificate of the site ends soon. With 30 days left, act within two weeks. With 7 days left, act today. From 14 days on, releases and the refresh stop. |
| **Depends** | [k3s certificate ends…](operations/k3s-update.md#the-alarm) | A certificate of k3s itself ends soon. With 90 days left, find an hour in the next weeks. With 14 days left, act in the next days. After the end, releases and the refresh stop. An update or a restart of k3s renews it. |
| **Depends** | [k3s image filesystem…](operations/alarms.md#k3s-image-filesystem-at-75-percent) | The disk with the images gets full. At 75%, act in the next days. At 80%, act today, and don't import images or release. |
| **Depends** | [Sustained public entry…](operations/alarms.md#sustained-public-entry-admission-rejections) | Requests came too fast or were too many, and the entry refused some. These people must try again. See whether they are real visitors. |
| **Rarely** | [Public entry abuse signal](operations/alarms.md#public-entry-abuse-signal) | Somebody searches in an unusual way. The entry doesn't always block that. `rule` in the e-mail says what it was. |

An alarm of Grafana has one more line at the end of the e-mail, under **Last Ping Body**:

| The line | What it means |
| --- | --- |
| `active` | The alarm has begun. |
| `no measurement` | The measurement is missing, so you don't know whether the site is well. Look at the site first, and then at the Pods of the monitoring. |
| `over` | The alarm is over. |
| `over`, but the subject says `DOWN` | Nothing is wrong. This alarm has been quiet for a year, and Healthchecks doesn't wait longer. Click **Ping Now!** on its page. |

Before you repair something, take the site lease, show the maintenance page, and turn off the
timer of the refresh.
[Before you repair something](operations/recovery.md#before-you-repair-something) has the
order and the reasons.

### Set up the alarms, and test them

Until you do this once, the alarms of Grafana show only in Grafana, and no e-mail comes. The
commands are in [Set it up](operations/alarms.md#set-it-up):

1. In the settings of the project in Healthchecks, create two keys: the API key and the ping
   key.
2. With the API key, create all 12 checks at once: one for each alarm, one for Grafana itself
   and one for tests. Then revoke this key.
3. Put the ping key into a Secret of k3s, not into a settings file.
4. Write the name of the Secret into the settings file of the monitoring, take the site lease,
   and update the monitoring with Helm. The site goes on meanwhile.

[Send a test alarm](operations/alarms.md#send-a-test-alarm) says how to test it. Click **Test**
in Grafana, and `DOWN | Test alarm` comes. Then click **Ping Now!** in Healthchecks. You are
done when `UP | Test alarm` has come. Without that, the next test sends no e-mail.
