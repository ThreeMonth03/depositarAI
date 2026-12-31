# The machine in front of the site

Visitors never reach the machine of your site itself. They open a second machine, which passes each
request on. This page is for operators who [open their site to visitors](open-to-visitors.md). It
says how you set up this machine and the connection between the two, and how you change them later:

```text
browser → machine in front (HTTPS) → listener on the machine of the site (HTTPS with a client certificate)
        → browser check and quotas → website
```

The listener is a part of the site. It accepts only the machine in front, and knows it by its
address and by the fingerprint of its certificate. The listener runs on the site host.

The machine in front can be virtual or physical. [Old names](../operations.md#old-words) call it
`office` or `vm`, and the listener `office-origin`.

**Keep the maintenance page on until all checks have passed.** This setup has only been tried
on a restricted network, with certificates made separately. It still needs a trial with a site
from `install` and with visitors from the open internet.

## Prepare the network

Settle these things with whoever runs the network:

1. The address and port of the machine in front that visitors can reach, and those of the site's
   machine that the machine in front can reach. If it can't reach the site at all, [use a
   tunnel](tunnel.md).
2. The one address from which its requests arrive at the site. Other machines may share this
   address. They have no certificate, so the listener turns them away.
3. A firewall that lets only this address reach the port of the listener.
4. Two networks for the tests, such as `192.0.2.0/24` and `198.51.100.0/24`, because the checks
   compare them. Only they may come in until you [let everybody
   in](open-to-visitors.md#let-everybody-in), and the machine in front itself, because [its
   check](open-to-visitors.md#set-up-the-checks-from-outside) opens the site too.
5. The real addresses of the visitors must reach the machine in front. If it sees only the address
   of a router, all visitors share one quota.
6. The site has only IPv4. Don't publish an IPv6 address (an AAAA record) for its name, because
   browsers try that one first. Visitors who have only IPv6 come in only if their provider
   translates for them.

## Make the certificates

The certificate for the browsers comes from the CA that they trust. The other two, for the
connection between the two machines, can come from a CA of your own. The certificates between the
listener and the entry are on
[another page](certificates.md#create-the-certificates-inside-the-site), and `install` makes them.
Each file name is fixed. Folders have the mode 0700, and files 0600:

| File | Where | What it is |
| --- | --- | --- |
| `server.crt`, `server.key` | Machine in front | The certificate of the website for its public host name. If its CA uses intermediate certificates, they follow in the same file. |
| `office-ca.crt` | Machine in front | The root certificate of that CA. Nginx doesn't read it, but the checks on this page do. |
| `client.crt`, `client.key` | Machine in front | With these, it proves to the listener who it is. |
| `origin-ca.crt` | Machine in front | The CA of the listener's certificate |
| `server.crt`, `server.key` | Secret `entry.proxy.tls` | The listener's certificate. Its name differs from the public host name. |
| `vm-ca.crt` | Secret `entry.proxy.tls` | The CA of `client.crt` |
| `office-hop-ca.pem`, `office-origin-hop.pem`, `office-origin-hop.key` | Secret `entry.proxy.tls` | With these, the listener proves to the entry who it is. `install` makes them in `private/hop`. The Secret has a copy, which nobody renews, so [make it again](#renew-the-certificates) before they end. |

A public CA such as Let's Encrypt gives you the first file complete, as `fullchain.pem`. You find its
root certificate on its website.

These commands make a CA of your own and the two certificates between the machines. Run them in a
checkout of the code. `LINK_CA` is a new folder for the CA, and `NEW_FILES` an empty folder with the
mode 0700. `listener.example.org` and `front.example.org` are names of your choice, which visitors
never see:

```bash
umask 077
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls create-ca "$LINK_CA"
issue() {    # the files, the name in the certificate, and its use
  openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$2" -keyout "$1.key" -out "$1.csr" &&
    openssl x509 -req -sha256 -days 365 -in "$1.csr" -CA "$LINK_CA/ca.pem" -CAkey "$LINK_CA/ca.key" \
      -set_serial "0x$(openssl rand -hex 16)" -out "$1.crt" -extfile <(
      printf '%s\n' 'basicConstraints=critical,CA:FALSE' \
        'keyUsage=critical,digitalSignature,keyEncipherment' \
        "extendedKeyUsage=$3" "subjectAltName=DNS:$2"
    ) && rm -- "$1.csr"
}
issue "$NEW_FILES/listener" listener.example.org serverAuth
issue "$NEW_FILES/client" front.example.org clientAuth
```

Copy `client.crt` and `client.key` to the machine in front, and `ca.pem` from `LINK_CA` too, under
the name `origin-ca.crt`. The same `ca.pem` is `vm-ca.crt` in the Secret. This makes the Secret for
a site from `install`, with [its names](install.md#set-the-names):

```sh
hop="$REFRESH_ROOT/private/hop"
kubectl --namespace "$SITE_NAMESPACE" create secret generic listener-tls \
  --from-file=server.crt="$NEW_FILES/listener.crt" \
  --from-file=server.key="$NEW_FILES/listener.key" \
  --from-file=vm-ca.crt="$LINK_CA/ca.pem" --from-file=office-hop-ca.pem="$hop/ca.pem" \
  --from-file="$hop/office-origin-hop.pem" --from-file="$hop/office-origin-hop.key"
```

## Set up the listener

The listener is the Deployment `office-origin`. Fill in `entry.proxy` in the values of the site:

| Value | What it is |
| --- | --- |
| `bindAddress`, `bindPort` | The address and port on which the listener waits. With a [tunnel](tunnel.md), the loopback address and `k3s_origin_port`. |
| `frontMachineCIDR` | The address from which the requests arrive, with `/32`. With a tunnel, the address of the site's machine in the network of the Pods: `ip -4 address show cni0` |
| `clientFingerprints` | The SHA-256 of the certificate of the machine in front: `openssl x509 -in client.crt -outform DER \| sha256sum` |
| `tls` | The Secret with the certificates, here `listener-tls` |

Also set `images.frontMachineListener` to the full name of the `public-edge` image with its digest. [Turn
on the entry](open-to-visitors.md#turn-on-the-entry) shows how you find it, and has an example. A
release never changes this image by itself. Only one listener can hold the port, so the entry is
down for a moment whenever the listener gets a new Pod.

### Check the listener without visitors

Do this on a new machine, before the first visitor comes in. The whole site runs then, but only its
own machine can reach the listener.

You need certificates for a test that are valid for more than 14 days, all from one CA of your own:
one for the public host name of the site, and two for clients. `issue` from
[above](#make-the-certificates) makes them, with another `LINK_CA`. Only the first client goes into
`clientFingerprints`, so the listener doesn't know the second one. Then make a second Secret, in the
same way as the real one.

1. Give the site these values. With `install`, write them into its settings and start it again, as
    in [Turn on the entry](open-to-visitors.md#turn-on-the-entry), and go on with step 3. Otherwise,
    write them into the file `OFFICE_PRECHECK_VALUES`:

    ```yaml
    entry:
      proxy:
        precheck: true
        enabled: false
        frontMachineCIDR: 127.0.0.1/32
        clientFingerprints: [<SHA-256 of the test client certificate>]
        tls: <name of the test Secret>
    images:
      frontMachineListener: <the full name of the public-edge image, with its digest>
    ```

2. Look at which cluster you are going to change. **Stop if** this isn't the right one. Then
    release. `SITE_VALUES` is the file with the other values of the site:

    ```sh
    export K3S_IMAGE_STORE=    # a folder on the disk with the images of k3s
    kubectl cluster-info && kubectl get nodes,namespaces
    bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" \
      -f "$SITE_VALUES" -f "$OFFICE_PRECHECK_VALUES"
    ```

3. Open a way to the listener, and leave the command running:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" port-forward --address 127.0.0.1 \
      deployment/office-origin 18443:8443
    ```

4. In a second terminal, set `PUBLIC_ORIGIN` to the address of the site and the other names to the
    files of the test:

    ```bash
    probe() {
      curl --disable --noproxy '*' --connect-to ::127.0.0.1:18443 --cacert "$TEST_SERVER_CA" \
        --max-time 10 --silent --output /dev/null --write-out '%{http_code}\n' "$@" \
        "$PUBLIC_ORIGIN/_edge_healthz"
    }
    known=(--cert "$TEST_CLIENT_CRT" --key "$TEST_CLIENT_KEY")
    probe "${known[@]}"
    probe "${known[@]}" --header 'Host: invalid.example.test'
    probe --cert "$UNKNOWN_CRT" --key "$UNKNOWN_KEY"
    probe
    ```

    It must print `200` for the known client, `421` for the wrong host name, `403` for the unknown
    client, and an error such as `400` or `000` without a certificate. **Stop if** one of them
    differs, because the listener could let in somebody else, or nobody.

Afterwards the site needs the real values, with `precheck: false` and `enabled: true`.

## Set up the machine

The machine in front runs one container with Nginx. It needs Docker Compose, a checkout of the
commit that the site runs, and a new folder for each set of files. Set these names there:

| Name | What it is |
| --- | --- |
| `EDGE_TLS_VM_DIR` | The new folder, with the [certificates of this machine](#make-the-certificates) in it |
| `EDGE_TLS_VM_BIND`, `EDGE_TLS_PUBLIC_PORT` | The address and port that visitors open. Only `https` works there, and nothing answers at port 80. |
| `public_origin` | The address in the browser, for example `https://search.example.org` |
| `origin_address`, `origin_port` | The address and port of the listener |
| `origin_dns` | The name in the listener's certificate, here `listener.example.org` |
| `front_machine_ca` | The path of `office-ca.crt` |
| `front_machine_client_cidrs_file` | A file with the networks that may come in, one in each line, such as `192.0.2.0/24`. This machine's own address with `/32` belongs to them. |

The proxy runs as the Compose project `depositar-office-edge`. Its `vm.compose.json` mounts
`vm-maintenance.js` so nginx can show a maintenance page or report an outage. The file
`vm.ssh-reverse.compose.yaml` adds the reverse SSH tunnel.

First define these functions. The last one puts up the maintenance page, starts the container, and
checks that its log stays small:

```bash
front_machine_direct_compose() {
  docker compose -f deploy/edge-tls/vm.compose.json "$@"
}
front_machine_compose() {
  docker compose -f deploy/edge-tls/vm.compose.json \
    -f deploy/edge-tls/vm.ssh-reverse.compose.yaml "$@"
}
front_machine_start_closed() (
  set -o pipefail
  : "${EDGE_TLS_VM_DIR:?}" &&
  umask 077 &&
  printf '%s\n' unknown > "$EDGE_TLS_VM_DIR/maintenance" &&
  "$@" config --format json |
    jq -e '(.services | length > 0) and all(.services[].logging;
      .driver == "local" and .options["max-size"] == "10m"
      and .options["max-file"] == "3")' >/dev/null &&
  "$@" up -d --pull never &&
  edge_id=$("$@" ps -q edge) || return
  docker inspect --format '{{json .HostConfig.LogConfig}}' "${edge_id:?}" |
    jq -e '.Type == "local" and .Config["max-size"] == "10m"
      and .Config["max-file"] == "3"' >/dev/null ||
    { printf '%s\n' vm_listener_logging_policy_invalid >&2; return 1; }
)
```

If another proxy runs already, visitors must see its maintenance page before you stop it. It reads
the page from its own folder, so `running_vm_dir` is the folder of the proxy that runs now:

```sh
echo unknown > "${running_vm_dir:?}/maintenance"
curl --cacert "$front_machine_ca" --silent --show-error --output /dev/null --dump-header - "$public_origin/"
```

**Go on only if** the answer is `503` and has the line `X-DepositAR-Maintenance: planned`. Stop the
old proxy with its own Compose file and its own `EDGE_TLS_VM_DIR`, and keep its folder. Then make the
settings of Nginx and start. If your site has a [title of its own](another-ckan-site.md#the-title-the-logo-and-the-examples), copy its `site.yaml` to
this machine, install `python3-yaml`, and add `--site` with the path of the copy to
`render-front-machine`. The maintenance page then shows this title:

```bash
umask 077
export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
export EDGE_TLS_VM_DIR EDGE_TLS_VM_BIND EDGE_TLS_PUBLIC_PORT
mapfile -t front_machine_client_cidrs < "$front_machine_client_cidrs_file"
front_machine_allow=()
for cidr in "${front_machine_client_cidrs[@]}"; do
  front_machine_allow+=(--allow-client-cidr "$cidr")
done
python3 scripts/depositarai.py edge-tls render-front-machine --public-origin "$public_origin" \
  --origin-name "$origin_dns" --origin-address "$origin_address" \
  --origin-port "$origin_port" "${front_machine_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
front_machine_direct_compose pull &&
front_machine_start_closed front_machine_direct_compose
```

If `render-front-machine` stops and names an option, correct it and run the command again.

### Use your own reverse proxy

We run only this Nginx, so nobody has tried another proxy. Print the settings with
`render-front-machine` as above, and compare. Your proxy must do the same:

- It knows the listener by `origin-ca.crt` and the name in `origin_dns`, and shows it `client.crt`.
- It refuses every host name but yours. It sends yours as `Host` and `X-Forwarded-Host`.
- It writes the address of the visitor into `X-Real-IP`, because quotas and blocks count by it. It
  empties `X-Forwarded-For` and `Forwarded`, so that a visitor can't invent an address.
- It gives each request a new `X-Request-ID` of 32 hexadecimal digits.
- It waits as long for an answer as `proxy_read_timeout` says, and never sends a search again.
- It has a maintenance page of its own, because the file `maintenance` works only here.

Then do all [checks](#check-the-machine-in-front) before visitors come in.

### Take the maintenance page off

Visitors still see the maintenance page. Take it off only when all of this is true:

1. A computer of a visitor gets this page, and `curl` as above shows `503` and the line
   `X-DepositAR-Maintenance: planned` there.
2. `docker ps --all` shows no other container of an old proxy, except the one that is your way back.
   A stopped container keeps its log until you delete it with `docker rm`.
3. On the machine of the site, [old data is deleted](visitor-data.md#see-that-it-is-deleted).

```sh
rm -- "$EDGE_TLS_VM_DIR/maintenance"
```

### Check the machine in front

If the site doesn't answer 60 seconds after that, [put the page back at
once](open-to-visitors.md#shut-visitors-out-at-once), and look for the cause. If another proxy ran
before, you can [go back to its folder](#go-back-to-the-old-folder). Otherwise:

1. [Search like a visitor](#search-like-a-visitor). Each cookie in the browser must be `Secure`.
2. If the list has only networks for tests, try the site from a computer in each of them, and from
   one outside. **Put the maintenance page back if** the last one gets a page, not a closed
   connection or a timeout. A router in front of the machine then hides the real addresses.
3. Search from one network, from another one, and from the first one again, and run this on the
    machine of the site after each search. It prints a name for the network of the newest search.
    Nobody else may search meanwhile:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" exec quota-redis-0 -- \
      sh -c 'cat "$(ls -t /data/appendonlydir/*.incr.aof | head -n 1)"' |
      grep -ao 'network:[0-9a-f]\{64\}' | tail -n 1
    ```

    The first and the third name must be the same, and the second one another. If all three are the
    same, all visitors share one quota, and the cause is the same router. If the command prints
    nothing, Redis has just begun a new file, so search again.

## Search like a visitor

This opens the site in a real browser, passes the browser check, types a question, presses Enter,
and clicks on the first result. If an AI summary comes, it also clicks on one of its sources. It
loads nothing from the pages that the results link to. The statistics count it like a visitor.

Do it after each switch, release and way back. You need a Linux computer that can reach the site and
trusts its certificate. Install the tools once, in the checkout:

```sh
bash scripts/ci/install/install-tool.sh node "$HOME/.local/depositarai-node"
export PATH="$HOME/.local/depositarai-node/bin:$PATH"
bash scripts/ci/install/install-npm.sh web
(cd web && npm exec -- playwright install chromium)
```

Then ask two questions for which your catalog has results. `evidence_dir` is a private folder:

```sh
node scripts/operations/public-entry-smoke.cjs --entry "$public_origin" --output "$evidence_dir" \
  'river water quality' 'air quality in 2024'
```

It exits with 0 if all is well, and with 1 if the entry, a search or a click failed, or if a
question has no results. The `reason` in `summary.json` says which. With `monitoring_unknown`, the
website [doesn't know the periods](visitor-data.md#what-visitors-can-read-about-it) that its page
shows to visitors. 2 means that the tool itself failed, which says nothing about the site. Each run
makes a folder with a screenshot of each search and `summary.json`. With the
`interaction_request_id` in it, you can [follow the click through the
logs](alarms.md#follow-one-request).

## Change the settings of the machine in front

All settings of the machine in front are in `nginx.conf` in its folder. Don't edit it by hand. Set
the names and define the functions as in [Set up the machine](#set-up-the-machine). `vm_compose` is
the function that started the running proxy:

```bash
vm_compose=front_machine_direct_compose    # with a tunnel: front_machine_compose
docker inspect --format \
  '{{range .Mounts}}{{if eq .Destination "/run/edge-tls"}}{{.Source}}{{end}}{{end}}' \
  "$("$vm_compose" ps -q edge)"
```

**Go on only if** this prints the path in `EDGE_TLS_VM_DIR`. Otherwise you would change the wrong
file.

1. Save the present file as `nginx.conf.before`:

    ```sh
    cp -p -- "$EDGE_TLS_VM_DIR/nginx.conf" "$EDGE_TLS_VM_DIR/nginx.conf.before"
    ```

2. Make the new one as at the start, from `mapfile`, which reads the list of networks again, to the
    end of the `render-front-machine` command, but write it to `nginx.conf.new`. With a tunnel, this
    is the command with `--transport ssh-reverse`. Then look at the difference. **Go on only if**
    nothing else has changed than what you wanted:

    ```sh
    diff -- "$EDGE_TLS_VM_DIR/nginx.conf" "$EDGE_TLS_VM_DIR/nginx.conf.new"
    ```

3. Let the running Nginx check the new file, put it in place and load it, without a break for the
    visitors:

    ```bash
    "$vm_compose" exec -T edge nginx -t -c /run/edge-tls/nginx.conf.new &&
      mv -- "$EDGE_TLS_VM_DIR/nginx.conf.new" "$EDGE_TLS_VM_DIR/nginx.conf" &&
      "$vm_compose" exec -T edge nginx -s reload -c /run/edge-tls/nginx.conf
    ```

4. Look at the answer of the site. It must be `200` and, except for a name with `--no-hsts`, have
    the line `Strict-Transport-Security: max-age=86400`:

    ```sh
    curl --cacert "$front_machine_ca" --silent --show-error --output /dev/null --dump-header - "$public_origin/healthz"
    ```

    If it is another one, copy `nginx.conf.before` to `nginx.conf` and load it again.

For another network, keep an SSH connection to this machine open, and then try the site from each
network. For another address of the site, make a new folder with new certificates, and leave the
running one as it is. Give `entry.origin` in the settings of the site and `HEARTBEAT_SITE` of the
website check the same new address. HSTS makes browsers insist on HTTPS for one day, so the
certificate must stay valid for that long, also if you go back.

## Renew the certificates

For the five-minute website check, set these two lines in
`~/.config/depositarai/heartbeat-website.env` on the machine in front:

```sh
HEARTBEAT_SCRIPT=/absolute/path/to/checkout/scripts/operations/heartbeat.py
EDGE_TLS_VM_DIR=/absolute/path/to/running-proxy-folder
```

Use the checkout so the timer can read the inventory code. After switching the proxy, update
`EDGE_TLS_VM_DIR` if the folder changed. The timer follows `current` inside it when present.
It reads the files there, so check which folder the proxy uses after a restart.

With 21 days or less left, `warning:tls_certificate_expiring:vm_client` appears in the ping and
the log. The check stays up so that a website failure can still send an e-mail. With seven
days or less left, an expired certificate or an unreadable file, the check goes down.
The last part names the file. `vm_client` means `client.crt`, `vm_server` means `server.crt`,
`vm_origin_ca` means `origin-ca.crt` and `vm_office_ca` means `office-ca.crt`.
For example, `vm_client_chain_2` is the second certificate in `client.crt`.

This shows how long the certificates on the machine in front are still valid. Run it there.
`EDGE_TLS_VM_DIR` is the folder of the running proxy:

```sh
python3 scripts/depositarai.py edge-tls inventory-front-machine \
  --front-machine-dir "$EDGE_TLS_VM_DIR"
```

`status` is `warning` with 21 days or less left, and `error` with 7 days or less or if a file can't
be read. `key_code` is about the private key. If it isn't `ok`, make the key an ordinary file
without links that belongs to the account of the proxy, with the mode 0600, in the same folder.

**To renew one,** put all files into a new folder on the machine in front, and keep the old one as
the way back. Then follow the row of what changes. If its CA changes too, the other side must first
trust both CAs:

| What changes | Order |
| --- | --- |
| `server.crt` on the machine in front | [Start the proxy](#set-up-the-machine) with the new folder. |
| `client.crt` | [Change the settings](release.md#change-a-setting) of the site, with the fingerprints of the old **and** the new one in `entry.proxy.clientFingerprints`, and with both CAs in `vm-ca.crt` if the CA changes. Start the proxy with the new folder. When it works, take the old fingerprint out of the settings. |
| `server.crt` of the listener, or its three files from `private/hop` | If the CA of `server.crt` changes, put both into `origin-ca.crt` on the machine in front first. Then [make a new Secret](#make-the-certificates), and [write its name](release.md#change-a-setting) into `entry.proxy.tls`. |

If the site doesn't answer 60 seconds after you stopped the old proxy, [start the old
folder](#go-back-to-the-old-folder) at once. So check before that its certificates are still valid.

### Go back to the old folder

A folder works only with the listener that it was made for. If the listener has other values than
before, first [put the old ones back](release.md#change-a-setting). With the order above, this isn't
necessary. Then define the functions of [Set up the machine](#set-up-the-machine), export its names,
and start the old folder with the function for its kind of connection, `front_machine_direct_compose` or
`front_machine_compose`:

```bash
EDGE_TLS_VM_DIR="$old_vm_dir" front_machine_start_closed "$old_compose"
```

At last, [take the maintenance page off](#take-the-maintenance-page-off), in this folder, and
[search like a visitor](#search-like-a-visitor).
