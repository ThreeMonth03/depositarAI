# Look after the site

This page has what you do regularly: see whether the site is well and whether the nightly
refresh worked, release a new version, go back to the old one, and answer an alarm. What
you do rarely has its own pages, such as [installing](operations/install.md),
[certificates](operations/certificates.md), [repairs](operations/recovery.md), and [opening the site
to visitors](operations/open-to-visitors.md), which takes about a week.
[Visitor data](operations/visitor-data.md) says what the site keeps about people, and how you
delete it. You can also measure [how many searches it can take](reference/limits.md#measure-it) and
[how good its results are](reference/quality.md).

**Start with this command** if you don't know the site well. Type it on the host, in your checkout
of the code. It changes nothing. The first line finds Helm and a Python that is new enough:

```sh
export PATH=~/depositarai-tools/tools/bin:/var/lib/depositarai-release/tools/bin:$PATH
python3 scripts/depositarai.py site
```

It prints the version and the catalog that the site uses now, how the last refresh ended, when the
next one starts, whether the public entry is open, and the names that the other commands need. Its
first line says which parts of this handbook are for you: those for `install`, or those for releases
with `make release`. If the cluster has two sites, add `--namespace` and `--release`. `Kubeconfig`
is the file that led the command to the cluster. **Export this file as `KUBECONFIG` before you type
another command,** so that `kubectl` and `helm` read the same cluster. If your site is in another
cluster, export the file of that one, and start again. All times are in UTC. The command doesn't
look at the [machine in front](operations/machine-in-front.md).

If it says `unknown` for the settings of the refresh, give their path after `site`. If the refresh has
paused, `Reason` leads you to [what to do](operations/nightly-refresh.md#it-has-paused). The last
lines say [which parts of the site work](operations/messages.md#what-works-now).

## How the site is built

```text
visitor → machine in front → host with k3s

on the host: entry → website server → search API → index and models
```

| Word | Meaning |
| --- | --- |
| Host | The machine that runs the whole site. It has k3s, a small Kubernetes, which manages containers. |
| Machine in front | [The only machine that visitors reach](operations/machine-in-front.md). It passes requests on to the host, and shows the maintenance page. A site for yourself has none. |
| Pod | One running program, such as the search API or the website server |
| Slot | A copy of the catalog with its own index and its own search API. The nightly refresh builds a new one and then moves the searches to it. The first one is called `first` (`seed` on older sites). All slots use the same models. |
| Release | Putting a new version of the programs on the site. Helm does it, and keeps the last ten versions, which it calls revisions. |
| Site lease | A lock file on the host. Only the person who holds it may change the site. |
| Healthchecks | A service outside that writes to you when something is wrong. The machine in front, the host and Grafana report to it. |
| Grafana | The program that watches the search, models and certificates from inside |

[How it works](architecture.md) explains the parts.

### Old words

Some names of programs, files and alarms are older than the words above:

| In a name | Meaning |
| --- | --- |
| `depositar-`, `depositar_` | This software, depositar AI, and not the catalog depositar |
| `office`, `vm` | The machine in front. Only `office-origin` runs on the host, where it takes the requests of this machine. |
| `bff` | The website server |
| `native` | The website. `native-gateway` is its certificate inside the site. |
| `scope` | The [subject check](reference/questions.md#when-a-message-is-refused) |
| `filtered-embedding` | The embedding model, for the search by meaning |
| `shadow` | The site itself, as in the network rule `shadow-dns`. It is no copy for tests. |
| `eligibility` | The list of [withdrawn datasets](operations/withdraw-a-dataset.md) |
| `visibility` | The hourly check |
| `trace` | [Searches that visitors share with you](operations/visitor-data.md#let-visitors-share-a-search) |
| `profile` | What the [nightly refresh](operations/nightly-refresh.md#files-of-new-datasets) read in a file |

## Is the site well?

Open the site and search for something. No other check says as much. Then look at these two:

```sh
export SITE_NAMESPACE=    # "Namespace" in the output of site
cat /var/lib/depositarai-refresh-status/last-run.json
kubectl --namespace "${SITE_NAMESPACE:?}" get pods
```

- The first command shows how the last refresh ended. The next section explains it.
- The second one lists all Pods. `STATUS` should be `Running`, and the two numbers under
  `READY` should be the same. `Completed` is normal for a job that has ended.

If the search fails although all Pods are ready, [follow one
request](operations/alarms.md#follow-one-request). If it works but takes long, [find out where the
time goes](operations/alarms.md#if-one-search-was-slow). If only one dataset is missing, [ask the
site why](operations/messages.md#a-dataset-doesnt-appear).

If nothing else is said, run the commands on this page on the host with your own account,
in a checkout of the code. [Names in the commands](#names-in-the-commands) has the other names that
they use.

## Did the nightly refresh work?

It runs every night, and [What runs when](#what-runs-when) has the times. Look at `status`
in `/var/lib/depositarai-refresh-status/last-run.json`. Look at `ended_at` too, which is
when it ended, so that you know that this was last night. `last_success_at` is the last
time that it worked. If the refresh refused to start, the reason is in `last-refusal.json`
in the same folder. `site` shows the last run. It shows the refusal only if it came on a later day
in UTC:

| Result | What it means | What to do |
| --- | --- | --- |
| `refreshed` | The searches use the new catalog. | Nothing, unless there is a [`next_step`](operations/nightly-refresh.md#see-whether-it-worked) |
| `unchanged` | Nothing changed at the source that matters for the search. | The same |
| `deferred` | There wasn't enough time or room, so the site keeps the old catalog tonight. | Nothing, up to 50 hours after `last_success_at`. If it is older or empty, find out why. |
| `skipped` | The refresh couldn't start, or a first run of that night was cut off early. It starts only once a day. | The same as with `deferred` |
| `paused` | The refresh waits for you. | Follow [the reason for the pause](operations/nightly-refresh.md#it-has-paused). |
| `failed` | Something broke, or the refresh didn't start on time. The site normally keeps the old catalog. | Read the log to see where it stopped. |

If the file has a `next_step`, do what it says. The log says more about a failure:
[`stage`](operations/nightly-refresh.md#see-whether-it-worked) is the step where it stopped, and
`reason` or `exception` is the cause. This shows the log, whichever account runs the refresh:

```sh
unit=depositarai-k3s-refresh.service
sudo journalctl --since "3 days ago" _SYSTEMD_USER_UNIT=$unit + USER_UNIT=$unit
```

If `site` shows `interrupted`, the refresh started but left no result. Check the log for that day.
If `site` shows a pending slot after the service ends, [finish the interrupted
refresh](operations/recovery.md#finish-an-interrupted-refresh) today. Until then, releases and
nightly refreshes stop. The hourly check can still take datasets out if both slots use the same list.

## What runs when

These are the default times. If your site [starts the refresh at another
time](operations/nightly-refresh.md#choose-when-it-starts), the first two rows move with it, and so
do the hours in which you leave the site alone.

| What | UTC | Taiwan | What it does |
| --- | --- | --- | --- |
| Nightly refresh | 19:30–20:48 | 3:30–4:48 | It gets the new catalog, and moves the searches to it at about 20:40, which is 4:40 in Taiwan. |
| AI looks for missing entries | 20:55–23:15 | 4:55–7:15 | Only [if you have turned it on](operations/nightly-refresh.md#let-ai-look-for-missing-entries). A search can take longer during this time. |
| Hourly check | Five past every hour | The same | It takes datasets out of the search that are no longer public. This can take 21 minutes. |
| Checks from outside | Every five minutes | The same | The machine in front opens the website, and the host checks the refresh, its certificate and disk space. |
| Deletion of old logs | Every day at midnight, by the clock of the host | The same | It deletes [old logs of the containers](operations/visitor-data.md#what-is-kept-and-for-how-long). |

At these times, leave the site alone:

| UTC | Taiwan | What you must not do |
| --- | --- | --- |
| 17:45–19:25 | 1:45–3:25 | Release a new version or update k3s. You may have to go back, and then this night has no refresh. [Going back](#go-back) itself is allowed. |
| 19:25–20:48 | 3:25–4:48 | Release, repair or test anything |

**If visitors see something wrong during the refresh,** show the maintenance page and wait until it
has ended. At any other time, [go back](#go-back) or repair the site at once. In
both, you turn the timer of the refresh off yourself, so that no refresh starts while you work.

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

Many commands on the pages for operators use the same names. If the first line of
[`site`](#look-after-the-site) names `install`, take [its own
block](operations/install.md#set-the-names) instead of the two blocks here, and read [what is
different there](#on-a-site-from-install).

Otherwise, set them in each new shell on the host. Keep this first block filled in, in a file of
your own, so that you only have to paste it. `site` prints most of the values:

```sh
export PATH=/var/lib/depositarai-release/tools/bin:$PATH    # finds Helm and Python
export KUBECONFIG=~/.kube/depositarai    # must be the "Kubeconfig" that site prints
export SITE_NAMESPACE=  # "Namespace" in the output of site
export HELM_RELEASE=    # "Release"
export REFRESH_ROOT=    # "Folder", after the account of the refresh
REFRESH_CONFIG=  # "Refresh settings"
export SITE_LEASE=/var/lib/depositarai-site.lock    # the same file for all of you
OBS_NAMESPACE=   # where the monitoring runs, as in: helm list --all-namespaces
OBS_RELEASE=     # its name in the same list
```

All of you must use the same file for `SITE_LEASE`. With two files, two people could each have a
lease. `site` says whether this machine has the usual one. If it has none, ask the others which file
they use. **If you can't ask anybody, change nothing.** Only the [maintenance
page](operations/open-to-visitors.md#shut-visitors-out-at-once) needs no lease. For a new site, make
the file once: `[ -e "$SITE_LEASE" ] || sudo install -m 0644 /dev/null "$SITE_LEASE"`. Type
`REFRESH_ROOT` yourself. Don't copy it from the settings of the refresh, because your shell would
run what is in that file.

The second block is always the same. `COMMIT` is the version that the site runs now. It comes from
Helm, so you get it also while `site` says `unknown`. `as_refresh` runs a command in the checkout of
this version, with the account of the refresh. Without a version, it stops:

```sh
SITE="$HELM_RELEASE $SITE_NAMESPACE $REFRESH_ROOT"
COMMIT=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
  jq -r '.sourceRevision // empty')
as_refresh() {
  sudo -Hu "$(sudo stat -c %U "$REFRESH_ROOT")" bash -c '
    cd /var/lib/depositarai-release/"$0" &&
    export PATH=/var/lib/depositarai-release/tools/bin:/usr/local/bin:/usr/bin &&
    PYTHONPATH=src XDG_RUNTIME_DIR=/run/user/$UID exec "$@"' "${COMMIT:?}" "$@"
}
```

<a id="on-the-machine-in-front"></a>On the machine in front, you need only `EDGE_TLS_VM_DIR`, the
folder of the running proxy. Docker knows it. Type that path yourself:

```sh
docker inspect --format \
  '{{range .Mounts}}{{if eq .Destination "/run/edge-tls"}}{{.Source}}{{end}}{{end}}' \
  "$(docker ps --quiet --filter name=depositar-office-edge)"
EDGE_TLS_VM_DIR=    # the path that this prints
```

Only root can read the file that k3s writes for `KUBECONFIG`. So make a copy for your account
once, and a new one after each update of k3s. If your home folder is on network storage, take a
folder on a disk of the host instead:

```sh
mkdir -p ~/.kube
sudo install -m 600 -o "$(id -un)" /etc/rancher/k3s/k3s.yaml ~/.kube/depositarai
```

### The version of Helm

Each version of the site brings the Helm that it was tested with, now Helm 4. The names above find
it, so don't use another one. **If Helm 3 made your site, you have nothing to do.** Each of the two
reads what the other has stored, so you can also go back to a version with Helm 3.

Each installation and each release uses `--server-side=false`, because Helm 4 would otherwise stop at
each field that the refresh or one of you has changed in the cluster. Write it too when you change
the site with a `helm` command of your own.

### On a site from install

[Set the names](operations/install.md#set-the-names) has the block for a site that
[`install`](operations/install.md) made. Three things are different there:

- **`install` in place of `make release`.** Where a page says `make release`, [start
  `install`](operations/install.md#start-the-installation). You don't have to turn off a timer for
  it, because no refresh can start while it works.
- **No maintenance page without a machine in front.** Where a page says that you show it, tell the
  people who use the site, and press Ctrl+C where `kubectl port-forward` [opens the way to
  it](operations/install.md#open-a-way-to-the-site). Then `pgrep -af port-forward` must show none
  with your namespace. If a colleague has left one running, `kill` with the number in front of it
  ends it. Where it says that you take the page off, start this command again. Leave out the check of
  the machine in front. The site lease and all other steps stay the same.
- **The refresh runs from `~/depositarAI`,** with your own account. It does nothing if this code
  isn't the version of the site. So finish an [update](operations/update-the-site.md#get-a-new-version)
  on the day that you begin it. If `install` stops, start it again, or the next night has no refresh.

## Release a new version

**For install**, follow [Get a new
version](operations/update-the-site.md#get-a-new-version). The steps here are for a site that you
release with `make release`.

It takes about ten minutes, and visitors see the maintenance page meanwhile. [A new
version, and the way back](operations/release.md#the-steps) has the reasons, all steps, and what
to do about each result. In short:

1. **Prepare.** Open `tmux`, set the [names in the commands](#names-in-the-commands), and get
   the newest `main` as in [Prepare](operations/release.md#prepare).
2. **See what would change.** This downloads the images and changes nothing on the site. It lists
    the images that would be different, and the names of the settings. If you didn't expect one of
    them, stop and find out why. If the image of a model is among them, [note some results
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
    echo unknown >"${EDGE_TLS_VM_DIR:?}/maintenance"
    ```

    Open the website in a browser. Go on only when you see **Search is temporarily unavailable**.
    **Service temporarily unavailable** is another page: the site didn't answer.

4. **Turn off the timer of the refresh, and release.** The last line that begins with `Result:`
    says how it ended:

    ```sh
    as_refresh systemctl --user disable --now depositarai-k3s-refresh.timer
    make release ARGS="$SITE"
    ```

    If it isn't `the new version runs`, look it up in [How it
    ended](operations/release.md#how-it-ended).

5. **Only if the image of a model has changed:** ask the new model the same questions, and
   compare the answers.
6. **Take the maintenance page off, and search at once.** If there are no results, show the page
    again and [go back](#go-back) to the old version. The command runs on the machine in front too:

    ```sh
    rm -- "$EDGE_TLS_VM_DIR/maintenance"
    ```

7. **Turn the nightly refresh on again, and give back the site lease.**
   [Finish](operations/release.md#finish) has the commands.

## Go back

If visitors see something wrong, [show the maintenance
page](operations/open-to-visitors.md#shut-visitors-out-at-once) first. If only the summaries are
wrong, type `python3 scripts/depositarai.py entry summaries-on-request` instead. The search stays
open, but visitors who click still get a summary. When they are good again, `summaries-automatic`
brings them back. During [the nightly refresh](#what-runs-when), wait until it has ended.

For install, [go back with
`install`](operations/update-the-site.md#go-back-to-the-version-before). Otherwise, follow [Go
back](operations/release.md#go-back) from the start. Both show how you find the commit that ran
before, and you put that one on the site again. Don't begin with the steps above, because they take
the newest `main`.

## A dataset must disappear now

**If every minute counts,** [shut visitors
out](operations/open-to-visitors.md#shut-visitors-out-at-once) first. Then [take it out of the
search](operations/withdraw-a-dataset.md) with one command and its name, which is the last part of
its address at the source. About a minute later, no search shows it any more. If the hourly check is
running, you have to wait for up to 21 minutes, and during [the nightly refresh](#what-runs-when)
until it has ended.

If the publisher deletes a dataset or makes it private, the hourly check takes it out by itself. But
the check skips an hour when another program has its lock, and it can fail. So if it matters, search
for the dataset yourself, and use the command if it is still there. The command also works on a site
without the nightly refresh. Such a site has no hourly check, so there you take out every dataset
yourself.

If a dataset is public again, it comes back by itself, but not at once: the nightly refresh has to
read it again first. If the previous catalog still holds another text of it, the dataset stays hidden
until that catalog is replaced. With few changes this can take weeks. If its old text may be shown
again, `withdrawals … remove` ends the wait. One that you took out yourself stays out until you bring
it back.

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
| **Now** | [Many searches show only plain results](operations/alarms.md#many-searches-show-only-plain-results) | In half an hour, at least three searches, and at least half of those that needed a language model, had to do without it. The model may hang, or too many people search at once. |
| **Now** | [Model call overdue or completion uncertain](operations/alarms.md#model-call-overdue-or-completion-uncertain) | A model call is overdue, or two calls for the same role failed within about five minutes. |
| **Today** | [Model missing from GPU](operations/alarms.md#model-missing-from-gpu) | Check how much of the model is on the card and its context length. |
| **Today** | [Log collection interrupted](operations/alarms.md#log-collection-interrupted) | For five minutes, the collector or one of the two log stores has been missing or down. |
| **Today** | [Grafana](operations/alarms.md#grafana) | Nothing was heard from Grafana for 15 minutes. Until it is repaired, none of its alarms reaches you, so look at the site yourself. |
| **Today** | [Dataset visibility check stale](operations/alarms.md#dataset-visibility-check-stale) | For three hours, nobody has checked which datasets are no longer public. |
| **Today** | [`depositar-k3s-refresh`](operations/alarms.md#depositar-k3s-refresh) | The last refresh failed, waits for you, came late or didn't run, or none has worked for 50 hours. Look at it before the next refresh starts. |
| **Depends** | [`depositar-disk`](operations/alarms.md#depositar-disk) | Act today if a disk is nearly full or the host couldn't check it. If all codes end in `_warning`, act in the next few days. |
| **Today** | [Product certificate source unreadable](operations/alarms.md#product-certificate-source-unreadable) | Check the Secret or entry named in the message. |
| **Depends** | [Product certificate expires…](operations/alarms.md#product-certificate-expires-within-30-days) | A certificate of the site ends soon. With 30 days left, act within two weeks. With 7 days left, act today. From 14 days on, releases and the refresh stop. |
| **Depends** | [k3s certificate ends…](operations/k3s-update.md#the-alarm) | A certificate of k3s itself ends soon. With 90 days left, find an hour in the next weeks. With 14 days left, act in the next days. After the end, releases and the refresh stop. An update or a restart of k3s renews it. |
| **Depends** | [Sustained public entry…](operations/alarms.md#sustained-public-entry-admission-rejections) | Requests came too fast or were too many, and the entry refused some. These people must try again. See whether they are real visitors. |
| **Rarely** | [Public entry abuse signal](operations/alarms.md#public-entry-abuse-signal) | Somebody used the site in an unusual way, and the entry has blocked this visitor for 10 minutes. `rule` in the e-mail says what it was. |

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

## Close the site for a day

To shut visitors out at once, [put the maintenance page on without the other
steps](operations/open-to-visitors.md#shut-visitors-out-at-once). For a planned day:

1. Some days before, [put a notice on the page](operations/release.md#tell-visitors-about-the-work).
2. On the day, [show the maintenance page](operations/release.md#show-the-maintenance-page) with the
   time at which you open again. Without a machine in front, do
   [this instead](#on-a-site-from-install). The alarm `depositar-office-vm` then comes once.
3. Leave the host on. The refresh, the hourly check and the deletion of old searches go on behind
   the page. If the host must be off, first [prepare for the time
   offline](operations/visitor-data.md#after-a-time-offline), and later do [the checks after a
   restart](operations/recovery.md#after-a-restart-of-the-machine).
4. To open again, look at `site`, [take the page off](operations/release.md#take-the-page-off), and
   search at once.

## Change a key

[`install`](operations/install.md) can make a new key for a site that it made, for example when
somebody may have a copy of the folder `private`. The programs that use the key restart, so nobody
can search for a few minutes.

1. Go to the code of the version that the site runs, and [set the
   names](operations/install.md#set-the-names). If your site has the public entry, close it, and wait
   for `Entry closed.`:

    ```sh
    python3 scripts/depositarai.py entry close
    ```

2. Make the new key, here `edge-key`. At the end, you must see `The site now uses the new edge-key.`:

    ```sh
    python3 scripts/depositarai.py install --rotate edge-key ~/my-site/site.yaml
    ```

3. If you closed the entry, open it, and search once at the address of the site. If the page doesn't
   come, `install` may have replaced a CA too. Then [make the Secret of the listener
   again](operations/machine-in-front.md#make-the-certificates).

    ```sh
    python3 scripts/depositarai.py entry open
    ```

**If it stops,** run `install` without `--rotate` until it has finished. Do this also before you [go
back to an older version](operations/update-the-site.md#go-back-to-the-version-before), which can't
read a certificate that is only half replaced. Then change the key again, because the first attempt
may have stopped before it made one.

| Name | What it is | What else happens |
| --- | --- | --- |
| `session_redis_password` | The password of the store with the current searches | Visitors who came through the public entry lose their searches. |
| `api_key` | The key of the search API | You can't change it once the nightly refresh has worked here. |
| `native-gateway` | A certificate inside the site | |
| `edge-key` | The proof that a request came through the entry | |
| `redis-password` | The password of the store with the quotas | |
| `antibot-signing-key` | The signature under a passed browser check | Visitors must pass the check again. |
| `guest-session-secret` | The signature that tells visitors apart | Visitors lose their searches, and their quotas start again. |
| `public-edge`, `public-entry`, `public-edge-hop` | The certificates of the entry | |

The names from `edge-key` on need the public entry. When it restarts, blocked browsers can come in
again. An old certificate stays valid until it ends, so if somebody else has its key, [replace the
CA](operations/certificates.md#replace-a-ca).

## When a colleague leaves

Do this while you can still ask the colleague.

1. **Find what runs under this person's account.** `site` names the account of the refresh. On
   both machines, `ls /var/lib/systemd/linger` lists the accounts whose timers and tunnel run without
   a login. Keep such an account, because its programs and files need it. Change its password and SSH
   keys.
2. **Take over what the person kept:** [settings, keys and
   lists](operations/recovery.md#what-to-keep-elsewhere), and the accounts at Healthchecks and the
   model service. List the withdrawn datasets:
   `as_refresh python3 -I -B scripts/depositarai.py withdrawals "$REFRESH_CONFIG" list`. Those
   that somebody [took out by hand](operations/withdraw-a-dataset.md) are marked `manual`. Ask for
   the reasons.
3. **End the old access.** Remove the person's other accounts and SSH keys. A copy of the kubeconfig
   works for up to a year, so [close port 6443](operations/install.md#close-the-ports) to other
   machines. If the person could read the folder `private`, [change the keys of the
   site](#change-a-key). Replace the [key of the model
   service](operations/models.md#replace-the-key-of-a-model-service), the [ping
   key](operations/alarms-by-e-mail.md#change-the-ping-key) and each
   [CA](operations/certificates.md#replace-a-ca) whose private key the person has.
4. **[Change](operations/release.md#change-a-setting) `operator.email`** if it was the person's address.
5. **Try it alone.** Run `site`, take the site lease and give it back. The next morning, [read the
   four checks](operations/alarms.md#read-both-checks).
