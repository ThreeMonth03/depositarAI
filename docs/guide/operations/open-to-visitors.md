# Open the site to visitors

After [the installation](install.md), only the machine itself can open the site. This page says
what you have to do before other people may come in. You need experience with Linux and Kubernetes
for it, and about a week, because it takes two days to see that old logs are really deleted.

Three things that you should know:

- [The refresh at night](install.md#the-refresh-at-night) must be on. Without it, the site would
  still show a dataset that its owner has deleted.
- We have opened one site this way, our own, and only to the network of our institute. We haven't
  tried it on a machine that you installed with `install`.
- If a service on the internet runs your language models, it gets every question of your visitors.
  The page **Data and privacy** [names the service](visitor-data.md#what-visitors-can-read-about-it).

## What you need

| Part | What it is for |
| --- | --- |
| A second machine, the office VM | Visitors open this one. It passes their requests on, so that nobody reaches the machine of the site itself. It needs Docker Compose. |
| An address with a certificate | The browsers of your visitors must trust the certificate. |
| A name and an e-mail address | The website shows both to everybody, for questions about visitor data. |
| 3 CPU cores and 1 GB of memory more | The entry has a protection against bots and counts the searches of each visitor. So the machine of the site needs at least 6 cores. |

Our notes about [our own site](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md)
have the steps for the office VM.

The commands here use the names from [Names in the commands](../operations.md#names-in-the-commands).
Without another choice, `install` calls both `SITE_NAMESPACE` and `HELM_RELEASE` `depositarai`.

## Limit the logs of the machine

Kubernetes writes what each part prints into files on the disk. Questions can be among it, so
these files have to stay small and disappear after a day:

1. Tell k3s how large the files may get, and restart it:

    ```sh
    sudo tee -a /etc/rancher/k3s/config.yaml <<'YAML'
    kubelet-arg:
      - container-log-max-size=10Mi
      - container-log-max-files=3
    YAML
    sudo systemctl restart k3s
    ```

2. Check that Kubernetes has read it. **Go on only if** you see `10Mi` and `3`:

    ```sh
    node=$(kubectl get nodes --output 'jsonpath={.items[0].metadata.name}')
    kubectl get --raw "/api/v1/nodes/$node/proxy/configz" |
      jq '.kubeletconfig | {containerLogMaxSize, containerLogMaxFiles}'
    ```

3. Turn on the timer that deletes the older files. The line with `sed` writes the namespace of your
    site into it:

    ```sh
    cd ~/depositarAI
    sudo install -m 0644 deploy/systemd/depositarai-k3s-expiry.{service,timer} /etc/systemd/system/
    sudo sed -i "s|/pods/depositarai_|/pods/${SITE_NAMESPACE}_|" \
      /etc/systemd/system/depositarai-k3s-expiry.service
    sudo systemctl daemon-reload
    sudo systemctl enable --now depositarai-k3s-expiry.timer
    ```

4. Try it once. Let a Pod in a namespace for tests write more than 30 MB, and look into
   `/var/log/pods`. There may be three files at most. Then delete the Pod.
5. A day later, [see that the timer has run](visitor-data.md#see-that-it-is-deleted) and has left no
   old file. Then write `sourceLogExpiryReady: true` into your settings. The privacy page promises
   that old logs are deleted every day, so the chart accepts no entry without this.

## Close the machine

Only the office VM may reach this machine. [Close the ports](install.md#close-the-ports) stops
everybody else at the ports of Kubernetes, 6443 and 10250 (TCP) and 8472 (UDP). But `ufw` doesn't
close the port of the site, because Kubernetes forwards it past those rules. There, the chart lets
in only the address in `vmCIDR`. A firewall in front of the machine should stop everybody else at
this port too.

The chart lets each part of the site ask only the services that it needs. There is one way to the
internet: if a language model runs there, the search API may reach every public address at the port
of the model, which is usually 443. Kubernetes can't allow a service by its name. Every other part
has to stay inside. Check this on your machine: a new Pod in the namespace of the site must not
reach an address on the internet.

## Turn on the entry

The listener is the part of the site that accepts requests from the office VM. First only the
machine itself may reach it, with certificates for a test:

1. [Prepare the network and the
   certificates](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#prepare-the-network)
   of the office VM. Afterwards, you have a Secret with the certificates of the listener. Then make
   the [certificates for the
   test](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#check-the-listener-without-visitors)
   and a second Secret with them.
2. Find the image of the listener for your version of the code. A release never changes this image
   by itself, because the entry is closed while it changes:

    ```sh
    PYTHONPATH=src python3 -B -m depositarai.operations.image_registry | jq -r '.images["public-edge"]'
    ```

3. Add this part to your settings. In `~/my-site.yaml`, `publicEntry` is there already, so change
   it instead of writing it twice. [Limits](../reference/limits.md#quotas) explains the quotas:

    ```yaml
    operator:
      name: Example Library
      email: search@example.org
    publicEntry: {enabled: true}
    sourceLogExpiryReady: true
    entryPolicy: {quota_per_guest: 20, quota_per_network: 60, quota_global: 300}
    cutover:
      publicOrigin: https://search.example.org
      office:
        precheck: true
        vmCIDR: 127.0.0.1/32
        clientFingerprints: [the SHA-256 of the test certificate of the client]
        tls: the name of the Secret with the test certificates
    images:
      office-origin: the image from step 2
    ```

4. Start `install` again, and open a way to the listener:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" port-forward --address 127.0.0.1 \
      deployment/office-origin 18443:8443
    ```

5. Do the [last step of the
   check](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#check-the-listener-without-visitors).
   It sends four requests and says what each answer has to be.

## See that old data is deleted

Do all steps of [Set up the deletion](visitor-data.md#set-up-the-deletion) now, except for the log
of the office VM, which doesn't exist yet. The test of the monitoring takes two days. Until it has
passed, nobody may come in, and nothing may collect logs except for the test.

## Let visitors in

1. Replace the part `cutover` in your settings, and set `monitoring` to `true`. Otherwise the
   privacy page tells your visitors that nobody keeps the logs. Then start `install` again. [The
   listener on the
   host](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#set-up-the-listener-on-the-host)
   explains the values of `cutover`:

    ```yaml
    monitoring: true
    cutover:
      publicOrigin: https://search.example.org
      office:
        enabled: true
        bindAddress: 192.0.2.10
        bindPort: 18443
        vmCIDR: 192.0.2.7/32
        clientFingerprints: [the SHA-256 of the certificate of the VM]
        tls: the name of the Secret with the certificates
    ```

2. [Set up the VM](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#set-up-the-vm).
   It shows a maintenance page until its last checks have passed.
3. [Search like a
   visitor](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#search-like-a-visitor).

**Stop if** one step doesn't end as it should. [Close the entry](alarms.md#close-or-limit-the-entry)
says how you shut visitors out again.

From now on, visitors notice when you change something. [A new version, and the way
back](release.md) says how you show them a maintenance page meanwhile.

## Turn on what runs by itself

The [nightly refresh and the hourly check](install.md#the-refresh-at-night) run since the
installation. Two things are left:

1. [The monitoring](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md)
   with its [alarms](alarms.md#get-the-alarms-by-e-mail). It may collect the logs of visitors only
   if the test of the deletion has passed.
2. [The two checks from outside](#set-up-the-checks-from-outside)

**The site is ready when** a search shows results, both checks from outside say `ok`, and the
refresh worked in its first two nights.

### Set up the checks from outside

Two checks at Healthchecks.io watch the site from outside the cluster. If one fails,
[Alarms](alarms.md#checks-from-outside) says what to do.

| Check | Runs on | What it reports |
| --- | --- | --- |
| `depositar-office-vm` | Office VM | Whether the website works through the office VM: `/healthz`, the home page, and the scripts and styles on it |
| `depositar-k3s-refresh` | Machine of the site | Whether the nightly refresh did its work |

Both machines run the same script, `scripts/operations/heartbeat.py`, from a systemd timer of an
ordinary account, every five minutes.

1. In Healthchecks, create the two checks. Set the period to **5 minutes** and the grace time to
   **10 minutes**, and check who gets the messages.
2. On both machines, log in as the account that will own the timer. Name the check, create the
    folders, and let the timer run while nobody is logged in. On the VM, set `check` to `website`:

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

    On the VM, copy `scripts/operations/heartbeat.py` from the same version to a private folder.
    The website check needs no other file from the checkout. Then write `heartbeat-website.env`.
    Leave out `HEARTBEAT_CA` if the system already trusts the website's certificate.

    ```sh
    HEARTBEAT_SCRIPT=/absolute/path/to/heartbeat.py
    HEARTBEAT_SITE=<public_origin of the site, starting with https://>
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

6. [Read both checks](alarms.md#read-both-checks), and confirm in Healthchecks that both signals
   arrived. Until the first night is over, the refresh check fails with `refresh_unavailable`. That
   shows you that the message reaches you, and the message that it works again follows after that
   night.

To use another Ping URL, write the file again. The next run uses it. To update the script on the
VM, copy the new file over the old one.
