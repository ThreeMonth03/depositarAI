# Open the site to visitors

After [the installation](install.md), only the machine itself can open the site. This page says
what you have to do before other people may come in. You need experience with Linux and Kubernetes
for it, and about a week, because it takes two days to see that old logs are really deleted. First
you let in only two networks for tests, and at the end everybody.

Three things that you should know:

- Keep [the nightly refresh and hourly check](install.md#the-refresh-at-night) on. Without them, set
  `refresh.withdrawals: manual`. Then somebody must [take out each dataset](withdraw-a-dataset.md)
  that is no longer public, also at weekends. Try this once before you let everybody in.
- This setup has only been tried on a restricted network. It still needs a trial with visitors
  from the open internet and with a site from `install`.
- If a service on the internet runs your language models, it gets the questions of your visitors. One
  that writes only the AI summary may get them too. The page **Data and privacy** [names the
  service](visitor-data.md#what-visitors-can-read-about-it).

## What you need

| Part | What it is for |
| --- | --- |
| A second machine | Visitors open this one. It passes their requests on, so that nobody reaches the machine of the site itself. [The machine in front of the site](machine-in-front.md) has the steps for it. |
| An address with a certificate | The browsers of your visitors must trust the certificate. |
| A name and an e-mail address | The website shows both to everybody, for questions about visitor data. |
| 6 CPU cores in all, and 1 GB of memory more | The entry has a protection against bots and counts the searches of each visitor. Kubernetes keeps about 3 cores free for it. |
| 58 GiB of disk space and 1.3 GB of memory more | The [full monitoring](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md) raises the alarms. It also keeps the logs, and deletes them in time. |

Settle this before you start, because it can take longer than the rest:

- **Who answers visitors.** The privacy page promises an answer within 30 days if somebody asks you
  to delete a search. In Taiwan, a [request for a
  copy](visitor-data.md#somebody-asks-for-a-copy) has 15 days. So somebody has to read the mail to
  your address, also in the holidays, and [be able to delete a
  search](visitor-data.md#somebody-asks-you-to-delete-a-search).
- **Your data protection office.** Show it [what is kept](visitor-data.md#what-is-kept-and-for-how-long)
  and the page **Data and privacy** of your site. No page of this guide is legal advice.
- **Whoever runs your network.** [Prepare the network](machine-in-front.md#prepare-the-network) has
  the list for them.
- **The bill,** if a service on the internet runs your language models. A public site needs [a paid
  account with a limit for the cost](models.md#how-much-quota-a-search-needs).
- **Who gets the alarms,** and closes the site if necessary, also at night and at weekends.

The commands here use the names from [Names in the commands](../operations.md#names-in-the-commands).
Without another choice, `install` calls both `SITE_NAMESPACE` and `HELM_RELEASE` `depositarai`.

## Limit the logs of the machine

Kubernetes writes what each part prints into files on the disk. Questions can be among it, so
these files have to stay small, and a full one has to be gone after two days:

1. Print the settings of the machine. Keep this terminal open, because you compare them after the
    restart.

    ```sh
    settings() {
      node=$(kubectl get nodes -o 'jsonpath={.items[0].metadata.name}')
      kubectl get --raw "/api/v1/nodes/$node/proxy/configz" |
        jq '.kubeletconfig | {cpuManagerPolicy, reservedSystemCPUs,
          cpuManagerPolicyOptions, cgroupRoot, seccompDefault,
          containerLogMaxSize, containerLogMaxFiles}'
    }
    settings
    ```

2. Write the limits into a file of their own and restart k3s. The `+` adds them to the arguments that
    stand in other files. Without it, they would replace those, so write it in every later file too.

    ```sh
    sudo install -d -m 0755 /etc/rancher/k3s/config.yaml.d
    file=/etc/rancher/k3s/config.yaml.d/90-log-limits.yaml
    sudo tee "$file" <<'YAML'
    kubelet-arg+:
      - container-log-max-size=10Mi
      - container-log-max-files=3
    YAML
    sudo systemctl restart k3s
    ```

3. Run `settings` again. **Go on only if** the first five values are the same as before and the two
    limits are `10Mi` and `3`.

4. Turn on the timer that deletes the older files. **If this only prints a path,** the machine has
    that file already. If it is the service, go on with step 5 if its `ExecStart` covers your site,
    your monitoring and Traefik, or only add what is missing below. If it is the timer, look which
    program it starts. The line with `sed` writes the namespace of your site into the service. In
    `depositarai_*`, the underscore separates the namespace from the Pod name:

    ```sh
    cd ~/depositarAI && : "${SITE_NAMESPACE:?}" &&
      unit=/etc/systemd/system/depositarai-k3s-expiry.service &&
      timer=${unit%.service}.timer &&
      { if [ -e "$unit" ] || [ -L "$unit" ]; then echo "$unit"; false
        elif [ -e "$timer" ] || [ -L "$timer" ]; then echo "$timer"; false
        fi; } &&
      sudo install -m 0644 deploy/systemd/depositarai-k3s-expiry.{service,timer} \
        /etc/systemd/system/ &&
      sudo sed -i "s|/pods/depositarai_|/pods/${SITE_NAMESPACE}_|" \
        /etc/systemd/system/depositarai-k3s-expiry.service &&
      sudo systemctl daemon-reload &&
      sudo systemctl enable --now depositarai-k3s-expiry.timer
    ```

    If your monitoring runs in a namespace of its own, the timer must clean that one too. Write its
    name in place of `metrics`. If your cluster has Traefik in front of the site, run the same
    commands again with `kube-system_traefik-*` in place of `metrics_*`:

    ```sh
    sudo sed -i 's#-path "[^"]*"#( & -o -path "/var/log/pods/metrics_*/*/*" )#' \
      /etc/systemd/system/depositarai-k3s-expiry.service
    sudo systemctl daemon-reload
    ```

5. Try the limits. For two minutes, a Pod writes more than three files can hold. Then it is deleted:

    ```sh
    bash scripts/operations/check-pod-limits.sh logs
    ```

    **Go on only if** this prints `Limited:`. If it prints five files instead, Kubernetes still uses
    its own limit.

6. Try the service of the timer. This puts a new empty file that looks two days old beside the logs
    of your site:

    ```sh
    folder=$(sudo find /var/log/pods -mindepth 3 -maxdepth 3 -name '*.log' \
      -path "/var/log/pods/${SITE_NAMESPACE:?}_*" -printf '%h\n' -quit) &&
      old=$(sudo mktemp "${folder:?}/0.log.20200101-XXXXXX") &&
      sudo touch -d '2 days ago' "$old" &&
      sudo systemctl start depositarai-k3s-expiry.service &&
      sudo ls "$folder"
    ```

    **Go on only if** this prints a list that has a file ending in `.log`, and none whose name
    begins with `0.log.20200101-`.

7. The timer runs at midnight. **Go on only if** on the next day, `systemctl list-timers
   depositarai-k3s-expiry.timer` shows this time under `LAST`. Then write
   `logCleanupConfirmed: true` into your settings. The privacy page promises that old logs are
   deleted every day, so the chart accepts no entry without this.

## Close the machine

Only the machine in front may reach the machine of the site. [Close the
ports](install.md#close-the-ports) stops everybody else at the ports of Kubernetes, 6443 and 10250
(TCP) and 8472 (UDP). But `ufw` doesn't close the port of the site, because Kubernetes forwards it
past those rules. There, the chart lets in only the address in `frontMachineCIDR`. A firewall in front of the
machine should stop everybody else at this port too.

The chart lets each part of the site ask only the services that it needs. In two cases, the search
API can reach more than that:

- If a language model or the service of an agent runs on the internet, the API can reach every public
  IPv4 address at that port, usually 443. Kubernetes can't allow a service by its name.
- If the language model runs in another namespace, the API can reach every Pod there, at every port.

Everything else has to stay inside. Check on your machine that Kubernetes obeys this. A new Pod
asks for a connection to an address on the internet, first in the namespace `default` and then in
the one of the site:

```sh
bash scripts/operations/check-pod-limits.sh internet
```

**Go on only if** this prints `Closed:`. It shows only the rule for everything else, not what the
search API can reach.

### Check the listening ports

Other programs on the machine can accept connections too. List them before you install the site, and
again before you let visitors in. Write the port of your SSH server in place of `22`:

```sh
ss -Hltun \
  'not ( sport = :22 or sport = :6443 or sport = :10250 or sport = :8472 )'
```

The command leaves out SSH and the three ports of Kubernetes. Compare the addresses and ports with
your first list. The new lines should be only ports of k3s at `127.0.0.1` and those that you have
opened for a test. **Go on only if you know what each new line is.** The port of the site isn't in the list, because
Kubernetes forwards it without a program that listens. Try that one from another machine.

## Turn on the entry

The listener is the part of the site that accepts requests from the machine in front. First only the
machine of the site itself may reach it, with certificates for a test:

1. [Prepare the network](machine-in-front.md#prepare-the-network), and [make the
   certificates](machine-in-front.md#make-the-certificates) and a Secret with them. Then make the
   [certificates for the test](machine-in-front.md#check-the-listener-without-visitors) and a second
   Secret.
2. Find the image of the listener for your version of the code. A release never changes this image
    by itself, because the entry is closed while it changes:

    ```sh
    PYTHONPATH=src python3 -B -m depositarai.operations.image_registry | jq -r '.images["public-edge"]'
    ```

3. Add this part to your settings. Some names are in `~/my-site/site.yaml` already, such as
    `publicEntry`, so change those instead of writing them twice. The first three search limits are
    [the defaults](../reference/limits.md#quotas), and you can change them here. They don't make the
    site faster: the same page says [how many searches run at the same
    time](../reference/limits.md#when-many-people-search), and who waits. With `tightened_quotas`,
    you can later [lower the limits](alarms.md#close-or-limit-the-entry) without a release:

    ```yaml
    operator:
      name: Example Library
      email: search@example.org
    publicEntry: {enabled: true}
    logCleanupConfirmed: true
    monitoringKeepsLogs: true
    monitoringAccess: {namespace: metrics, release: metrics}
    entryPolicy:
      quota_per_guest: 20
      quota_per_network: 60
      quota_global: 300
      tightened_quotas:
        quota_per_guest: 5
        quota_per_network: 20
        quota_global: 100
        session_per_guest: 5
        session_per_network: 20
        session_global: 200
    entry:
      origin: https://search.example.org
      proxy:
        precheck: true
        frontMachineCIDR: 127.0.0.1/32
        clientFingerprints: [the SHA-256 of the test certificate of the client]
        tls: the name of the Secret with the test certificates
    images:
      frontMachineListener: the image from step 2
    ```

    The two settings for the monitoring only prepare the site for it. You install it in the
    [next section](#see-that-old-data-is-deleted).

4. Start `install` again, and open a way to the listener. Kubernetes calls it by its
   [old name](../operations.md#old-words) `office-origin`:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" port-forward --address 127.0.0.1 \
      deployment/office-origin 18443:8443
    ```

5. Do the [last step of the check](machine-in-front.md#check-the-listener-without-visitors). It
   sends four requests and says what each answer has to be.

## See that old data is deleted

The test of the monitoring takes two days. Until it has passed, nobody may search, not even your
colleagues, because the monitoring already collects each search, and nothing else may collect logs.
So first end each [way to the site](install.md#open-a-way-to-the-site), because it goes past the
entry. Open one again only for the search of the test.

Then do all steps of [Set up the deletion](visitor-data.md#set-up-the-deletion), except for the log
of the machine in front, which doesn't run yet. As soon as the monitoring runs, and after each later
installation or change of the monitoring, [write down the
settings](visitor-data.md#what-was-in-force).

<a id="let-visitors-in"></a>

## Let a few visitors in

1. Replace `entry` in your settings, and start `install` again. [Set up the
   listener](machine-in-front.md#set-up-the-listener) explains the values of `entry`:

    ```yaml
    entry:
      origin: https://search.example.org
      proxy:
        enabled: true
        bindAddress: 192.0.2.10
        bindPort: 18443
        frontMachineCIDR: 192.0.2.7/32
        clientFingerprints: [the SHA-256 of the certificate of the machine in front]
        tls: the name of the Secret with the certificates
    ```

2. [Set up the machine in front](machine-in-front.md#set-up-the-machine). Let in only the
   [two networks for the tests](machine-in-front.md#prepare-the-network). The machine shows them a
   maintenance page.
3. [Turn on the checks and the alarms](#turn-on-what-runs-by-itself).
4. [Take the page off](machine-in-front.md#take-the-maintenance-page-off), and at once [check the
   machine](machine-in-front.md#check-the-machine-in-front). A phone without Wi-Fi is outside.
5. [Write down the settings](visitor-data.md#what-was-in-force) again.

<a id="shut-visitors-out-at-once"></a>

**To shut visitors out at once,** put the maintenance page on. Do this also if one of the steps
above doesn't end as it should. It needs no lease, and works even while another program holds the
site. Type it on the machine in front, after you have [set
`EDGE_TLS_VM_DIR`](../operations.md#on-the-machine-in-front):

```sh
echo unknown > "${EDGE_TLS_VM_DIR:?}/maintenance"
```

Then ask the public address from the computer of a visitor. **The site is closed only if** the
answer is `503` and has the line `X-DepositAR-Maintenance: planned`. A search that is already under
way can still finish:

```sh
curl --silent --show-error --output /dev/null --dump-header - https://search.example.org/
```

If you can't reach the machine in front, or the answer is another one, [close the
entry](alarms.md#close-or-limit-the-entry) on the machine of the site. If that fails too, whoever
runs your network must block the public address. Only then look for the cause.

From now on, visitors notice when you change something. [A new version, and the way
back](release.md) says how you show them a maintenance page meanwhile.

## Turn on what runs by itself

The [nightly refresh and the hourly check](install.md#the-refresh-at-night) run since the
installation, and the monitoring since the [test of the deletion](#see-that-old-data-is-deleted).
Three things are left. Do them while the maintenance page is still on:

1. [The four checks from outside](#set-up-the-checks-from-outside)
2. [The alarms about certificates and
   searches](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#alarms-about-certificates-and-searches).
   Then all **14 alarms** are on.
3. [The alarms by e-mail](alarms-by-e-mail.md)

### Set up the checks from outside

Four checks at Healthchecks.io watch the site from outside the cluster. If one fails,
[Alarms](alarms.md#checks-from-outside) says what to do. In a few names, `office` and
`vm` are [old words](../operations.md#old-words) for the machine in front.

| Check | Runs on | What it reports |
| --- | --- | --- |
| `depositar-office-vm` | Machine in front | Whether the website works through this machine: `/healthz`, the home page, and the scripts and styles on it |
| `depositar-k3s-refresh` | Machine of the site | Whether the nightly refresh did its work |
| `depositar-refresh-certificate` | Machine of the site | Whether the refresh credential has more than 30 days left |
| `depositar-disk` | Machine of the site | Whether the disks of the site have space left |

Both machines run the same script, `scripts/operations/heartbeat.py`, from a systemd timer of an
ordinary account, every five minutes.

1. In Healthchecks, create the four checks. Without a refresh, leave out the two about it. Set the
   period to **5 minutes** and the grace time to **10 minutes**, and check who gets the messages.
2. On both machines, log in as the account that will own the timer. Name the check, create the
    folders, and let the timer run while nobody is logged in. On the machine in front, set `check`
    to `website`:

    ```sh
    check=refresh
    install -d -m 0700 ~/.config/depositarai
    mkdir -p ~/.config/systemd/user
    loginctl enable-linger
    ```

3. In the same shell, write the Ping URL to its own file. Type the command, paste the URL, press
    Enter and then Ctrl+D. The URL is a secret, because anyone who has it can send false reports.
    Keep it out of the settings file, which systemd can copy into its log.

    ```sh
    install -m 0600 /dev/stdin ~/.config/depositarai/heartbeat-$check.url
    ```

    Both forms of Ping URL work: `https://hc-ping.com/<uuid>` and
    `https://hc-ping.com/<ping-key>/<name>`.

4. Write the settings file. On the machine of the site, `heartbeat-refresh.env` in the same folder
    needs one line:

    ```sh
    HEARTBEAT_SCRIPT=/absolute/path/to/checkout/scripts/operations/heartbeat.py
    ```

    On the machine in front, use a checkout of the same version to watch the certificates.
    The check reads the certificates in the folder of the running proxy, so write this folder into
    `heartbeat-website.env`. `HEARTBEAT_SITE` is the address that visitors open, without a slash at
    the end. Leave out `HEARTBEAT_CA` if the system already trusts the website's certificate.

    ```sh
    HEARTBEAT_SCRIPT=/absolute/path/to/checkout/scripts/operations/heartbeat.py
    EDGE_TLS_VM_DIR=/absolute/path/to/running-proxy-folder
    HEARTBEAT_SITE=https://search.example.org
    HEARTBEAT_CA=/absolute/path/to/office-ca.crt
    ```

5. Copy `depositarai-heartbeat@.service` and `depositarai-heartbeat@.timer` from `deploy/systemd` to
    `~/.config/systemd/user/`. If other machines use the same home folder, each of them starts the
    timer too when you log in there, and reports a failure. So let the check run only on this one:

    ```sh
    mkdir -p ~/.config/systemd/user/depositarai-heartbeat@.service.d
    printf '[Unit]\nConditionHost=%s\n' "$(hostname)" \
      > ~/.config/systemd/user/depositarai-heartbeat@.service.d/this-host.conf
    ```

    Then turn on the timer:

    ```sh
    systemctl --user daemon-reload
    systemctl --user enable --now "depositarai-heartbeat@$check.timer"
    ```

6. On the site host, repeat steps 3 to 5 with `check=refresh-certificate`, its own Ping URL and
   the same settings in `heartbeat-refresh-certificate.env`.
7. Repeat steps 3 to 5 with `check=disk` and its own Ping URL. In `heartbeat-disk.env`, keep
   `HEARTBEAT_SCRIPT` and add the absolute path of `storage.folder` from your site settings:

    ```sh
    HEARTBEAT_STORAGE=/absolute/path/to/site-folder
    ```

    If an older installation keeps the refresh elsewhere, add `REFRESH_ROOT` here.
    Use the absolute path of the folder that contains `cache`.

    The images are normally on the disk with `/var/lib/rancher/k3s`. If yours are on another disk, set
    `K3S_IMAGE_STORE` to a folder on that disk, in this file and in the shell where you run
    [`site`](../operations.md). The check works if its line says `"code": "ok"`, and `Disk` in
    `site` is `ok` too.

8. [Read the four checks](alarms.md#read-both-checks), and confirm in Healthchecks that all signals
   arrived. The website check fails with `health_failed` until the maintenance page is off, and the
   refresh check with `refresh_unavailable` until the first night is over. An e-mail tells you this,
   and another one that the check works again.

To change the Ping URL, write the file again. The next run uses it. To update the website
check, update the checkout. For a copy of `heartbeat.py` on its own, replace just that file.
The copy checks the website and reports `"tls": "not watched"` to Healthchecks.

## Let everybody in

**Go on only if** visitors from both test networks can search, all four checks from outside say
`ok`, and the [log](../operations.md#did-the-nightly-refresh-work) has `refreshed` or `unchanged`
for each of the last two nights. Without a refresh, leave out its two checks and these nights.

1. If a firewall in front of the machine lets only the test networks reach the public port, have it
    opened for everybody, but never the port of the listener. On the machine in front, replace the
    test networks in `front_machine_client_cidrs_file` with these two lines. Together, they are all
    IPv4 addresses:

    ```text
    0.0.0.0/1
    128.0.0.0/1
    ```

2. [Load the new settings](machine-in-front.md#change-the-settings-of-the-machine-in-front).
3. Open the site with the computer that was outside before, and search. It must work now.
4. Before you tell anybody the address, [check
   again](machine-in-front.md#check-the-machine-in-front) that searches from two networks get two
   names. If they don't, somebody else may have searched in between, so repeat it. If it is always
   the same name, all visitors share one quota.

**If one of these fails,** [shut visitors out](#shut-visitors-out-at-once). In the first days, look
at the alarms and at the mail to your address every day. If the site gets too many searches, [limit
the entry](alarms.md#close-or-limit-the-entry).
