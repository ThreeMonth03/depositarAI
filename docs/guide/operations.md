# Look after the site

This page has what you do regularly: see whether the site is well and whether the nightly
refresh worked, release a new version, go back to the old one, and answer an alarm. What
you do rarely has its own pages, such as [installing](operations/install.md),
[certificates](operations/certificates.md) and [repairs](operations/recovery.md).
[Visitor data](operations/visitor-data.md) says what the site keeps about people, and how you
delete it.

## How the site is built

```text
visitor → machine in front → host with k3s

on the host: entry → website server → search API → index and models
```

| Word | Meaning |
| --- | --- |
| Host | The machine that runs the whole site. It has k3s, a small Kubernetes, which manages containers. |
| Machine in front | [The only machine that visitors reach](operations/machine-in-front.md). It passes requests on to the host, and shows the maintenance page. Settings and alarms call it `vm` or `office`. A site for yourself has none. |
| Pod | One running program, such as the search API or the website server |
| Slot | A copy of the catalog with its own index and its own search API. The nightly refresh builds a new one and then moves the searches to it. The first one is called `seed`. All slots use the same models. |
| Release | Putting a new version of the programs on the site. Helm does it, and keeps the last ten versions, which it calls revisions. |
| Site lease | A lock file on the host. Only the person who holds it may change the site. |
| Healthchecks | A service outside that writes to you when something is wrong. The machine in front, the host and Grafana report to it. |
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

If the search works but takes long, [find out where the time
goes](operations/alarms.md#if-one-search-was-slow).

If nothing else is said, run the commands on this page on the host with your own account,
in a checkout of the code. [Names in the commands](#names-in-the-commands) says what
`SITE_NAMESPACE` is.

## Did the nightly refresh work?

It runs every night, and [What runs when](#what-runs-when) has the times. Look at `status`
in `/var/lib/depositarai-refresh-status/last-run.json`. Look at `ended_at` too, which is
when it ended, so that you know that this was last night. `last_success_at` is the last
time that it worked:

| Result | What it means | What to do |
| --- | --- | --- |
| `refreshed` | The searches use the new catalog. | Nothing, unless `reason` starts with [`files_`](operations/nightly-refresh.md#files-of-new-datasets) |
| `unchanged` | Nothing changed at the source that matters for the search. | The same |
| `deferred` | There wasn't enough time or room, so the site keeps the old catalog tonight. | Nothing, if `last_success_at` is less than 50 hours old. If it is older or empty, find out why. |
| `skipped` | A first run of that night was cut off early. The refresh starts only once a day. | The same as with `deferred` |
| `paused` | Very much changed at once, or the model for the vectors is another one. The refresh waits for you. | Find out whether the source really changed that much, or whether the download went wrong. If the change is real, [accept it](operations/nightly-refresh.md#accept-a-large-change). |
| `failed` | Something broke, or the refresh didn't start on time. The site keeps the old catalog. | Read the log to see where it stopped. |

The file doesn't say why something failed, but the log does:
[`stage`](operations/nightly-refresh.md#see-whether-it-worked) is the step where it stopped, and
`reason` or `exception` is the cause. This shows the log, whichever account runs the refresh:

```sh
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

After a failure, visitors normally notice nothing, because the site keeps the old catalog, and the
next refresh tries again. **But look today whether [a slot is still
`pending`](operations/recovery.md#finish-an-interrupted-refresh).** As long as there is one, no
refresh and no release starts, and the hourly check fails too. The next refresh starts at 19:30
UTC, which is 3:30 in Taiwan.

## What runs when

| What | UTC | Taiwan | What it does |
| --- | --- | --- | --- |
| Nightly refresh | 19:30–20:48 | 3:30–4:48 | It gets the new catalog, and moves the searches to it at about 20:40, which is 4:40 in Taiwan. |
| Hourly check | Five past every hour | The same | It takes datasets out of the search that are no longer public. This can take 21 minutes. |
| Checks from outside | Every five minutes | The same | The machine in front opens the website, and the host looks at how the last refresh ended. |
| Deletion of old logs | Every day at midnight, by the clock of the host | The same | It deletes [old logs of the containers](operations/visitor-data.md#what-is-kept-and-for-how-long). |

At these times, leave the site alone:

| UTC | Taiwan | What you must not do |
| --- | --- | --- |
| 17:45–19:25 | 1:45–3:25 | Start a release or an update of k3s. You may have to go back, and then this night has no refresh. |
| 19:25–20:48 | 3:25–4:48 | Release, repair or test anything |

**If visitors see something wrong from 19:25 to 20:48 UTC,** show the maintenance page and wait
until the refresh has ended. At any other time, [go back](#go-back) or repair the site at once. Both
turn the timer of the refresh off first, so no refresh starts while you work.

If a release starts while the hourly check works, it stops with a message about the lock. Try it
again when the check has ended.

## Before you change the site

1. **One person at a time.** Take the site lease. [This step of a
   release](operations/release.md#show-the-maintenance-page) has the commands.
2. **Choose the time.** [What runs when](#what-runs-when) has the hours in which you must
   leave the site alone.
3. **The page first.** Show the maintenance page before you change something. When you are
   done, take it off and search at once. If there are no results, show it again.

### Names in the commands

Many commands on the pages for operators use the same names. Set them in each new shell on the
host. Keep this first block filled in, in a file of your own beside the [site
record](operations/recovery.md#the-site-record), so that you only have to paste it:

```sh
export KUBECONFIG=~/.kube/depositarai    # lets kubectl and helm into the cluster
SITE_NAMESPACE=  # where the site runs in k3s, as in: helm list --all-namespaces
HELM_RELEASE=    # its name in the same list
REFRESH_ROOT=    # the folder with the record of the nightly refresh
SITE_LEASE=      # the lock file of the site lease, one absolute path for all of you
OBS_NAMESPACE=   # where the monitoring runs, in the same list
OBS_RELEASE=     # its name there
```

If [`install`](operations/install.md) made your site, take [its own
block](operations/install.md#set-the-names) instead of these two, and read [what is different
there](#on-a-site-from-install).

`SITE_LEASE` can be any empty file that all of you can read. A path with `~` would be another file
for each account, and then two people could each have a lease. Type `REFRESH_ROOT` yourself. Don't
copy it from the settings of the refresh, because your shell would run what is in that file.

The second block is always the same. `COMMIT` is the version that the site runs now. `as_refresh`
runs a command in the checkout of this version, with the account of the refresh:

```sh
SITE="$HELM_RELEASE $SITE_NAMESPACE $REFRESH_ROOT"
COMMIT=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r .sourceRevision)
as_refresh() {
  sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
    cd /var/lib/depositarai-release/"$0" &&
    export PATH=/var/lib/depositarai-release/tools/bin:/usr/local/bin:/usr/bin &&
    PYTHONPATH=src XDG_RUNTIME_DIR=/run/user/$UID exec "$@"' "$COMMIT" "$@"
}
```

On the machine in front, you need only `EDGE_TLS_VM_DIR`, the folder of the running proxy.

Only root can read the file that k3s writes for `KUBECONFIG`. So make a copy for your account
once, and a new one after each update of k3s. If your home folder is on network storage, take a
folder on a disk of the host instead:

```sh
mkdir -p ~/.kube
sudo install -m 600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/depositarai
```

### On a site from install

[Set the names](operations/install.md#set-the-names) has the block for a site that
[`install`](operations/install.md) made. Three things are different there:

- **`install` in place of `make release`.** Where a page says `make release`, [start
  `install`](operations/install.md#start-the-installation). You don't have to turn off a timer for
  it, because no refresh can start while it works.
- **No maintenance page without a machine in front.** Where a page says that you show it, tell the
  people who use the site, and end the command that [opens the way to
  it](operations/install.md#open-a-way-to-the-site). Where it says that you take the page off, start
  this command again. Leave out the check of the machine in front. The site lease and all other
  steps stay the same.
- **The refresh runs from `~/depositarAI`,** with your own account. It does nothing if this code
  isn't the version of the site. So start `install` on the same day as `git pull`. If `install`
  stops, start it again, or the next night has no refresh.

## Release a new version

**Did `install` make your site?** Then follow [Get a new
version](operations/update-the-site.md#get-a-new-version). The steps here are for a site that you
release with `make release`.

It takes about ten minutes, and visitors see the maintenance page meanwhile. [A new
version, and the way back](operations/release.md#the-steps) has the reasons, all steps, and what
to do about each result. In short:

1. **Prepare.** Open `tmux`, set the [names in the commands](#names-in-the-commands), and get
   the newest `main` as in [Prepare](operations/release.md#prepare).
2. **See what would change.** This changes nothing on the site. It only lists the images and
    settings that would be different. If you didn't expect one of them, stop and find out why. If
    the image of a model is among them, [ask the old model
    first](operations/release.md#when-the-image-of-a-model-changes):

    ```sh
    make release ARGS="--pull-only $SITE"
    ```

3. **Take the site lease and show the maintenance page.** Take the lease in the shell that you use
    for the release. If this prints nothing, [somebody else has
    it](operations/release.md#if-somebody-else-has-the-lease):

    ```sh
    exec 8<"$SITE_LEASE"
    flock --exclusive --nonblock 8 && echo "You have the site lease."
    ```

    Then show the page, on the machine in front:

    ```sh
    echo unknown >"$EDGE_TLS_VM_DIR/maintenance"
    ```

    Open the website in a browser. Go on only when you see the maintenance page.

4. **Turn off the timer of the refresh, and release.** `release_receipt` at the end means
    that the new version runs:

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    make release ARGS="$SITE"
    ```

    If it fails, it usually goes back to the old version by itself. Read its last line, and
    look it up in [How it ended](operations/release.md#how-it-ended).

5. **Only if the image of a model has changed:** ask the new model the same questions, and
   compare the answers.
6. **Take the maintenance page off, and search at once.** If there are no results, show the page
    again and [go back](#go-back) to the old version. The command runs on the machine in front too:

    ```sh
    rm -- "$EDGE_TLS_VM_DIR/maintenance"
    ```

7. **Finish.** This turns the nightly refresh on again:

    ```sh
    as_refresh python3 -B -m depositarai.operations.deployment.release.run --refresh-units
    ```

    Then give back the site lease with `exec 8<&-`, and write down the release as in
    [Finish](operations/release.md#finish).

## Go back

If visitors see something wrong, show the maintenance page first. From 19:25 to 20:48 UTC, which
is 3:25 to 4:48 in Taiwan, leave it on and wait until the nightly refresh has ended.

If `install` made your site, [go back with
`install`](operations/update-the-site.md#go-back-to-the-version-before). Otherwise, follow [Go
back](operations/release.md#go-back) from the start. Both show how you find the commit that ran
before, and you put that one on the site again. Don't begin with the steps above, because they take
the newest `main`.

## A dataset doesn't appear

Run this in a full checkout with the search API's settings, mounted files and network access.
Use a test question and the dataset's name or ID. The command runs a search and shows where the
dataset dropped out.

```sh
python3 scripts/depositarai.py explain-search 'rainfall' 'rain-1' --top-k 5
```

## A dataset must disappear now

[Take it out of the search](operations/withdraw-a-dataset.md) with two commands.
It is gone about a minute later. If the hourly check is running, you have to wait for up to 21
minutes, and during the nightly refresh until 20:48 UTC, which is 4:48 in Taiwan.

If the publisher deletes a dataset or makes it private, the hourly check takes it out by itself. But
the check skips an hour when another program has its lock, and it can fail. So if it matters, search
for the dataset yourself, and use the two commands if it is still there.

**Without the nightly refresh, there is no hourly check, and the two commands don't work.** If your
settings say `refresh: {enabled: false}`, [turn it
on](operations/nightly-refresh.md#turn-it-on-or-off). `install` then makes what the commands need.
If this machine can't have the refresh, show the maintenance page, wait until the dataset is gone at
the source, and [make the catalog anew](operations/update-the-site.md#make-the-catalog-anew).

## An alarm came

Every alarm is an e-mail from Healthchecks. `DOWN` at the start of the subject means that
something is wrong, and `UP` that it is over. Then comes the name of the alarm. While an
alarm lasts, no second e-mail comes.

Open the site and search for something first, to see how much visitors notice. If you see an
error code or a message that you don't know, look it up in
[Messages and codes](operations/messages.md).

| When to act | Subject of the e-mail | What it means |
| --- | --- | --- |
| **Now** | [`depositar-office-vm`](operations/alarms.md#depositar-office-vm) | The website doesn't open, probably for visitors too. Begin on the machine in front. |
| **Now** | [Search workload has unready…](operations/alarms.md#search-workload-has-unready-or-missing-pods) | A program of the search isn't ready. After a restart, this ends by itself within minutes. |
| **Now** | [Half or more of edge turn responses…](operations/alarms.md#half-or-more-of-edge-turn-responses-are-5xx) | At least half of the answers to searches are errors of the server (5xx). Searches that fail in another way don't count. |
| **Now** | [Many searches show only plain results](operations/alarms.md#many-searches-show-only-plain-results) | In half an hour, at least three searches, and at least half of those that needed the answer model, had to do without it. The model may hang, or too many people search at once. |
| **Today** | [Log collection interrupted](operations/alarms.md#log-collection-interrupted) | For five minutes, the collector or one of the two log stores has been missing or down. |
| **Today** | [Grafana](operations/alarms.md#grafana) | Nothing was heard from Grafana for 15 minutes. Until it is repaired, none of its alarms reaches you, so look at the site yourself. |
| **Today** | [Dataset visibility check stale](operations/alarms.md#dataset-visibility-check-stale) | For three hours, nobody has checked which datasets are no longer public. |
| **Today** | [`depositar-k3s-refresh`](operations/alarms.md#depositar-k3s-refresh) | The last refresh failed, waits for you, came late or didn't run, or none has worked for 50 hours. Look at it before the next one starts at 19:30 UTC, which is 3:30 in Taiwan. |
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

Until you [set up the e-mails](operations/alarms-by-e-mail.md) once, the alarms of
Grafana show only in Grafana. [A test alarm](operations/alarms-by-e-mail.md#send-a-test-alarm) shows
whether they reach you.
