# The office entry

Visitors don't talk to the host. They open an address of the office VM, a small
machine in the office network, and the VM passes each request on:

```text
browser → office VM (HTTPS) → host (HTTPS with a client certificate)
        → browser check and quotas → website
```

The host accepts nobody but the VM. It knows the VM by its network address and by
the fingerprint of its certificate.

| What you want to do | Go to |
| --- | --- |
| Set up a new entry | [Prepare the network](#prepare-the-network), and then on in this order |
| Connect a VM that can't reach the host | [Use a tunnel](#use-a-tunnel) |
| Check the entry after a release or a repair | [Search through the entry](#search-through-the-entry) |
| Tell visitors about planned work | [Show a notice](#show-a-notice) |
| Let in another network, or change the address | [Change the settings of the VM](#change-the-settings-of-the-vm) |
| Renew a certificate | [Certificates](certificates.md#renew-the-certificates-of-the-office-entry) |
| Find out where an error comes from | [Errors that the entry makes itself](#errors-that-the-entry-makes-itself) |
| See how many visitors fit | [Limits](#limits) |

## Prepare the network

Settle these things with whoever runs the network:

1. The IPv4 address and port of the VM that the office can reach, and the address
   and port of the host that the VM can reach.
2. The one address from which the VM's requests arrive at the host. Other machines
   may share it, for example behind the router of a lab. They have no certificate, so
   the host turns them away.
3. The firewall lets only this address reach the port of the host, and only the
   office networks reach the port of the VM. The port of the VM must not be forwarded
   to the internet. The VM would then see the address of the router instead of the
   visitor, and could let everybody in.

Then [create the certificates](certificates.md#create-the-certificates-of-the-office-entry).

## Set up the listener on the host

The listener is the Deployment `office-origin`. Fill in `cutover.office` in the
values of the site:

| Value | What it is |
| --- | --- |
| `bindAddress`, `bindPort` | The address and port of the host for the VM |
| `vmCIDR` | The address from step 2, with `/32` at the end |
| `clientFingerprints` | The SHA-256 of the VM's client certificate |
| `tls` | The Secret with the certificates |

With a [tunnel](#use-a-tunnel), `bindAddress` is the loopback address and `bindPort` the
`k3s_origin_port`. The requests then come from the host itself, so `vmCIDR` is the
address of the host in the network of the Pods: `ip -4 address show cni0`.

This prints the fingerprint of a certificate:

```sh
openssl x509 -in "$client_certificate" -outform DER | sha256sum
```

Also set `images.office-origin` to the full name of the `public-edge` image with its digest,
as `images.json` from [the installation](install.md#install-the-job) has it. The release
[checks no signature for it](release.md#what-the-host-needs) and never changes it by itself.

Only one listener can hold the port, so the entry is down for a moment whenever the listener
gets a new Pod. The receipt of a release says so in `office_origin_template_changed`.

When you change a certificate, make a new Secret with a new name. Then a rollback
still finds the old one.

### Check the listener without visitors

Do this before the first visitor comes in, as long as the nightly refresh is off. On
a running site, every change goes through a
[release](release.md#the-steps).

This release starts the whole site, but only the host itself can reach the listener. You
need test certificates from a CA of your own. They must be valid for more than 14 days,
or the release refuses them:

- a server certificate for the host name of the site, as `server.crt` and `server.key`
- a client certificate, and a second one that the host doesn't know. Both come from the CA
  in `vm-ca.crt`.

1. Make a Secret for the test. It has `server.crt`, `server.key` and `vm-ca.crt`, and the
   three files [from the listener to the entry](certificates.md#create-the-certificates-of-the-office-entry):
   `office-hop-ca.pem`, `office-origin-hop.pem` and `office-origin-hop.key`. The Secret
   `inputs.entryTLS` must already have its own three files for this connection.
2. Write these values into a file, `OFFICE_PRECHECK_VALUES`. Only the test client is
    allowed, and only from the host itself:

    ```yaml
    cutover:
      office:
        vmCIDR: 127.0.0.1/32
        clientFingerprints: [<SHA-256 of the test client certificate>]
        tls: <name of the test Secret>
    images:
      office-origin: <the full name of the public-edge image, with its digest>
    ```

3. Choose the cluster. The next steps write to it. Set both names as for a
    [release](release.md#what-the-host-needs), and look at what they lead to:

    ```sh
    export KUBECONFIG=         # an administrator's kubeconfig
    export K3S_IMAGE_STORE=    # a folder on the disk with the images of k3s
    kubectl cluster-info
    kubectl get nodes
    kubectl get namespace depositarai-shadow
    ```

    **Stop if** this isn't the host of your site.

4. Write the settings of the entry. A release does this only when
    `cutover.office.enabled` is true, and here it is still false. `CUTOVER_VALUES` is the
    file with all values of the site, the `SITE_VALUES` of the installation. The command
    stores the settings in the cluster, and their names in `settings.json`:

    ```sh
    PRECHECK_DIR=$(mktemp -d) &&
    echo '{}' | tee "$PRECHECK_DIR/installed.json" > "$PRECHECK_DIR/images.json" &&
    PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.settings \
      depositarai-shadow "$PRECHECK_DIR" -f "$CUTOVER_VALUES" -f "$OFFICE_PRECHECK_VALUES" \
      --set cutover.office.enabled=true && echo "The settings are in the cluster."
    ```

    **Stop if** the last line isn't `The settings are in the cluster.` The file
    `settings.json` can exist even then, but it names settings that aren't there.

5. Release, and open a way to the listener:

    ```bash
    bash scripts/operations/k3s-release.sh shadow depositarai-shadow "" \
      -f "$CUTOVER_VALUES" -f "$OFFICE_PRECHECK_VALUES" -f "$PRECHECK_DIR/settings.json" \
      --set cutover.office.precheck=true,cutover.office.enabled=false || exit 1
    kubectl -n depositarai-shadow port-forward --address 127.0.0.1 \
      deployment/office-origin 18443:8443
    ```

6. In a second terminal, set `PUBLIC_ORIGIN` to the address of the site and the other
    names to the test files. This program tries the known client, a wrong host name, the
    unknown client and no client at all:

    ```bash
    python3 - "$PUBLIC_ORIGIN" "$TEST_SERVER_CA" \
      "$TEST_CLIENT_CRT" "$TEST_CLIENT_KEY" "$UNENROLLED_CRT" "$UNENROLLED_KEY" \
      <<'PYTHON' && echo "All four answers are right."
    import socket
    import ssl
    import sys
    from contextlib import closing
    from http.client import HTTPSConnection
    from urllib.parse import urlsplit

    origin, ca, client_cert, client_key, unregistered_cert, unregistered_key = sys.argv[1:]
    authority = urlsplit(origin)
    request_id = "89abcdef0123456789abcdef01234567"

    def office_probe(host, cert=None, key=None, *, check_request_id=False):
        context = ssl.create_default_context(cafile=ca)
        if cert:
            context.load_cert_chain(cert, key)
        with socket.create_connection(("127.0.0.1", 18443), timeout=10) as peer:
            with closing(HTTPSConnection(authority.hostname, context=context)) as conn:
                conn.sock = context.wrap_socket(peer, server_hostname=authority.hostname)
                conn.request("GET", "/_edge_healthz", headers={
                    "Host": host, "X-Request-ID": request_id,
                })
                with conn.getresponse() as response:
                    if check_request_id and response.getheader("X-Request-ID") != request_id:
                        raise SystemExit("request ID mismatch")
                    return response.status

    if office_probe(authority.netloc, client_cert, client_key, check_request_id=True) != 200:
        raise SystemExit("registered certificate rejected")
    if office_probe("invalid.example.test", client_cert, client_key) != 421:
        raise SystemExit("unexpected authority result")
    if office_probe(authority.netloc, unregistered_cert, unregistered_key) != 403:
        raise SystemExit("unexpected unregistered certificate result")
    try:
        no_client = office_probe(authority.netloc)
    except ssl.SSLError:
        pass
    else:
        if 200 <= no_client < 400:
            raise SystemExit("request without a certificate accepted")
    PYTHON
    ```

**Stop if** the last line isn't `All four answers are right.` Then the listener could let
in somebody else, or nobody. Turn on `cutover.office.enabled` only after it. The next
release needs your real values again, with `precheck: false`, `enabled: true`, the real
address and fingerprint of the VM, and the real Secret.

## Set up the VM

The VM runs one container with Nginx. You need a checkout of the same commit as the
site, Docker Compose, and a new folder for this set of files, called a generation. Set
these names:

| Name | What it is |
| --- | --- |
| `EDGE_TLS_VM_DIR` | The new folder, with the VM's certificates in it |
| `EDGE_TLS_VM_BIND`, `EDGE_TLS_PUBLIC_PORT` | The address and port that visitors open |
| `public_origin` | The same as in the browser, for example `https://search.example.org` |
| `origin_address`, `origin_port` | The address and port of the host |
| `origin_dns` | The name in the listener's certificate |
| `office_ca` | The CA file of the website's certificate |
| `office_client_cidrs_file` | A file with the allowed networks, one per line, such as `192.0.2.0/24` |
| `office_retention_steps` | A Bash script of your own. It checks that the VM shows the maintenance page and that [old data is deleted](visitor-data.md#set-up-the-deletion), on the VM and on the host: the timers are on, their last run succeeded, and both Redis Pods are ready. It ends with an error if not. |

All other networks are cut off before they get an answer.

First define these functions. `office_vm_start_with_retention` puts up the
maintenance page, starts the container, runs your checks, and takes the page off only
if all of them pass. If something fails, fix it and start the same folder again:

```bash
office_vm_direct_compose() {
  docker compose -f deploy/edge-tls/vm.compose.json "$@"
}
office_vm_compose() {
  docker compose -f deploy/edge-tls/vm.compose.json \
    -f deploy/edge-tls/vm.ssh-reverse.compose.yaml "$@"
}
office_vm_start_with_retention() (
  set -o pipefail
  : "${EDGE_TLS_VM_DIR:?}" "${office_retention_steps:?}" &&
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
  bash -se < "$office_retention_steps" &&
  rm -- "$EDGE_TLS_VM_DIR/maintenance"
)
```

If another proxy runs already, visitors must see its maintenance page before you stop it.
Each proxy reads the page only from its own folder. So set `running_vm_dir` to the folder
of the proxy that runs now, not to the new one. In the second command, write the address of
your site and the path of `office_ca`:

```sh
echo unknown > "$running_vm_dir/maintenance"
curl --cacert office-ca.crt --silent --show-error --output /dev/null --dump-header - https://search.example.org/ |
  grep -Eic '^HTTP/[0-9.]+ 503|^X-DepositAR-Maintenance: planned'
```

**Stop if** this doesn't print `2`. Then delete the file `maintenance`, so that visitors can
search again, and find out why. If it prints `2`, stop the old proxy with its own Compose
file and its own `EDGE_TLS_VM_DIR`. Keep its folder, because it is the way back.

Then make the Nginx settings and start:

```bash
umask 077
export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
export EDGE_TLS_VM_DIR EDGE_TLS_VM_BIND EDGE_TLS_PUBLIC_PORT
mapfile -t office_client_cidrs < "$office_client_cidrs_file"
office_allow=()
for cidr in "${office_client_cidrs[@]}"; do
  office_allow+=(--allow-client-cidr "$cidr")
done
python3 scripts/depositarai.py edge-tls render-vm --public-origin "$public_origin" \
  --origin-name "$origin_dns" --origin-address "$origin_address" \
  --origin-port "$origin_port" "${office_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
office_vm_direct_compose pull &&
office_vm_start_with_retention office_vm_direct_compose
```

At last, check the whole way, again with your own address and path. It must print nothing:

```sh
curl --cacert office-ca.crt --fail --silent --show-error -o /dev/null https://search.example.org/healthz
```

[Search through the entry](#search-through-the-entry), ask a second question, and
start a new search. Look at the cookies in the browser: each one must be `Secure`.
Then try the site from a computer in each network on the list, and from one that isn't on
it. The last one must get no answer. If it gets one, a router in front of the VM hides the
real addresses. Stop the proxy, and talk to whoever runs the network.

The quotas count each network for itself. Each search writes a counter for its network, under
a name that doesn't show the address. This prints the newest one. **Nobody else may search
meanwhile,** so do it before you tell others the address:

```sh
newest_network() {
  kubectl --namespace "$SITE_NAMESPACE" exec quota-redis-0 -- \
    sh -c 'cat "$(ls -t /data/appendonlydir/*.incr.aof | head -n 1)"' |
    grep -ao 'network:[0-9a-f]\{64\}' | tail -n 1
}
```

Run `newest_network` on the host after each of three searches: from one network, from another
one, and from the first one again. IPv4 addresses that differ only in the last number count as
one network. The first and the third name must be the same, and the second another one. If all three are the same, all visitors share one quota, and the cause is
the same router. If nothing is printed, Redis has just written a new file, so search once more.

If a new proxy doesn't answer after 60 seconds,
[go back to the old folder](certificates.md#go-back-to-the-old-folder-of-the-vm).

## Use a tunnel

If the VM can't reach the host, the host opens an SSH connection to the VM and keeps
it. The VM then sends its requests back through this connection. The certificates
stay the same, so nobody else on the two machines can use the tunnel.

Two SSH connections lie one in the other. The outer one uses the SSH server that the
VM has already. The inner one goes to a small SSH server of your own account, which
allows this one tunnel and nothing else: no shell, no files, no other port. You don't
need an administrator on the VM.

`loopback_ipv4` is always the loopback address in numbers.

1. **Set up the SSH server on the VM,** in the checkout. Set `sshd_bin` to the path of
    `sshd`:

    ```sh
    umask 077
    vm_ssh="$HOME/.config/depositar-edge-tls"
    install -d -m 0700 "$vm_ssh"
    ssh-keygen -t ed25519 -N '' -f "$vm_ssh/host_key"
    install -m 0700 src/depositarai/operations/deployment/edge_tls_ssh_stdio.py "$vm_ssh/sshd-stdio"
    install -m 0600 deploy/edge-tls/ssh-reverse-sshd.conf "$vm_ssh/sshd.conf"
    printf 'HostKey "%s"\nAllowUsers %s\n' "$vm_ssh/host_key" "$(id -un)" \
      >> "$vm_ssh/sshd.conf"
    "$sshd_bin" -t -f "$vm_ssh/sshd.conf"
    ```

2. **Make two keys on the host,** `transport_id` and `id`, in
    `~/.config/depositar-edge-tls/`, with `ssh-keygen -t ed25519 -f`. The folder has
    mode 0700, and the files 0600. Copy the public halves to the VM in a way that you
    trust, and compare the fingerprints. `transport_id.pub` becomes one line in
    `~/.ssh/authorized_keys` of the VM:

    ```text
    restrict,command=".config/depositar-edge-tls/sshd-stdio" ssh-ed25519 <transport_public_key>
    ```

    `id.pub` becomes one line in `~/.config/depositar-edge-tls/tunnel_authorized_keys`.
    `<forward_port>` is a free port of the VM for the tunnel:

    ```text
    restrict,port-forwarding,permitlisten="<loopback IPv4>:<forward_port>" ssh-ed25519 <forward_public_key>
    ```

3. **Write down the VM's keys on the host,** in `known_hosts` in the same folder. One
    line is for the VM's own SSH server, and one for the name
    `depositar-edge-tls-inner`, with the VM's new `host_key.pub`. If the port isn't 22,
    the name has the form `[name]:port`. Then write `reverse.json` there. The ports are
    numbers without quotes, and `k3s_origin_port` is the port of the listener on the
    host:

    ```json
    {
      "ssh_target": "<專用 SSH 使用者與 VM 目的地>",
      "ssh_port": 22,
      "forward_port": 18443,
      "k3s_origin_port": 29443
    }
    ```

4. **Check that the tunnel allows nothing else.** On the VM,
    `"$sshd_bin" -T -f "$vm_ssh/sshd.conf"` must show `allowtcpforwarding remote`,
    `allowstreamlocalforwarding no`, `gatewayports no`, `maxsessions 0`,
    `clientaliveinterval 5` and `clientalivecountmax 3`. Then run this on the host, with
    your own names and ports. **Each of the last five commands must fail at once,**
    because a session or a forwarding is refused. If the message is about a key instead,
    fix the keys first:

    ```sh
    cd "$HOME/.config/depositar-edge-tls"
    vm_user=edge-operator
    : "${vm_target:?請設定專用 SSH 使用者與 VM 目的地}"
    ssh_port=22
    unused_port=18444
    outer_ssh() {
      timeout 10s ssh -F none -T -o BatchMode=yes -o IdentitiesOnly=yes \
        -o IdentityAgent=none -o StrictHostKeyChecking=yes \
        -o UserKnownHostsFile=known_hosts -o GlobalKnownHostsFile=/dev/null \
        -i transport_id -p "$ssh_port" -- "$vm_target" "$@"
    }
    proxy="ssh -F none -T -o BatchMode=yes -o IdentitiesOnly=yes"
    proxy="$proxy -o IdentityAgent=none -o StrictHostKeyChecking=yes"
    proxy="$proxy -o UserKnownHostsFile=known_hosts -o GlobalKnownHostsFile=/dev/null"
    proxy="$proxy -i transport_id -p $ssh_port -- $vm_target edge-tls-transport"
    inner_ssh() {
      timeout 10s ssh -F none -T -o BatchMode=yes -o IdentitiesOnly=yes \
        -o IdentityAgent=none -o StrictHostKeyChecking=yes \
        -o UserKnownHostsFile=known_hosts -o GlobalKnownHostsFile=/dev/null \
        -o ExitOnForwardFailure=yes -o "ProxyCommand=$proxy" -i id "$@"
    }
    outer_ssh true
    inner_ssh -- "$vm_user@depositar-edge-tls-inner" true
    inner_ssh -W "$loopback_ipv4:22" -- "$vm_user@depositar-edge-tls-inner"
    inner_ssh -N -R "$loopback_ipv4:$unused_port:$loopback_ipv4:22" \
      -- "$vm_user@depositar-edge-tls-inner"
    inner_ssh -N -R ".config/depositar-edge-tls/denied.sock:$loopback_ipv4:22" \
      -- "$vm_user@depositar-edge-tls-inner"
    ```

5. **Make the settings of the VM.** Do the steps of [Set up the VM](#set-up-the-vm) up
    to the functions, with a new folder in `reverse_vm_dir`, and fill the list
    `office_allow` as shown there. This needs a Docker Compose that knows `!reset`. It
    works with 5.5.0 and 5.6.0:

    ```bash
    umask 077
    export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
    export EDGE_TLS_VM_DIR="$reverse_vm_dir" EDGE_TLS_VM_BIND EDGE_TLS_PUBLIC_PORT
    python3 scripts/depositarai.py edge-tls render-vm --transport ssh-reverse \
      --public-origin "$public_origin" --vm-bind-address "$EDGE_TLS_VM_BIND" \
      --origin-name "$origin_dns" --origin-address "$loopback_ipv4" \
      --origin-port "$forward_port" "${office_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
    docker compose version --short &&
    office_vm_compose config --format json | python3 -c '
    import json, sys
    edge = json.load(sys.stdin)["services"]["edge"]
    if edge.get("network_mode") != "host" or edge.get("ports"):
        sys.exit("expected host network and no published ports")
    ' &&
    office_vm_compose pull
    ```

6. **Install the service on the host.** Its checkout must stay where it is, also when
    you release from another one. The account needs lingering, so that the service runs
    without a login. `systemctl --user show-environment` shows the `PATH` of the service. A
    Python that works with this checkout must be in it:

    ```sh
    service_dir="$HOME/.local/share/depositar-edge-tls"
    install -d -m 0700 "$service_dir"
    ln -sfn "$(pwd -P)" "$service_dir/operator"
    install -D -m 0644 deploy/edge-tls/ssh-reverse.service \
      "$HOME/.config/systemd/user/depositar-edge-tls-reverse.service"
    systemctl --user daemon-reload
    ```

    Change the link and the unit together. An older checkout may not have the command
    that the unit runs.

7. **Switch.** On the host, `ss -ltn` must show the port of the listener on the loopback
    address only. Show the maintenance page on the old proxy and check it, as in
    [Set up the VM](#set-up-the-vm). Stop the old proxy: for a direct connection, that is
    `EDGE_TLS_VM_DIR="$direct_vm_dir" office_vm_direct_compose stop edge`. Then start the
    tunnel on the host:

    ```sh
    systemctl --user enable --now depositar-edge-tls-reverse.service
    ```

    On the VM, `ss -ltn` must show the port of the tunnel on the loopback address only.
    **Stop if** it shows another address: turn the service off at once and look at the SSH
    settings. Otherwise start the VM:

    ```bash
    EDGE_TLS_VM_DIR="$reverse_vm_dir" office_vm_start_with_retention office_vm_compose
    ```

8. **Check it** as in [Set up the VM](#set-up-the-vm). Then stop the service for a
   moment. Visitors must see the error page of the VM, and the site must come back when
   the service runs again.

If the tunnel breaks, SSH ends and the service starts it again after five seconds. If
the port is still in use on the VM, an old session holds it. The VM closes such a
session by itself after half a minute at most. For the log, run
`journalctl --user -u depositar-edge-tls-reverse.service` on the host.

### Change between tunnel and direct connection

Keep the folders of both. The listener on the host must fit the new way: its address, its
port and `vmCIDR`. If you also change the list of networks, do that first, on the proxy
that still runs, and check it from each network. Then show the maintenance page and check
it, stop the proxy, and start the other folder with its own function:
`office_vm_direct_compose` or `office_vm_compose`. The tunnel must be up before the VM
needs it. Then [search through the entry](#search-through-the-entry).

The way back is the same, in the other direction:
[first the old values of the listener, then the old folder with its own function](certificates.md#go-back-to-the-old-folder-of-the-vm).

## Search through the entry

This opens the site in a real browser, like a visitor. It passes the browser check,
searches, and tries that a click on a result reaches the website server. Do it after
each switch, release and rollback.

You need a Linux computer that can reach the entry and trusts its certificate. Install
the tools once, in the checkout:

```sh
bash scripts/ci/install/install-tool.sh node "$HOME/.local/depositarai-node"
export PATH="$HOME/.local/depositarai-node/bin:$PATH"
bash scripts/ci/install/install-npm.sh web
(cd web && npm exec -- playwright install chromium)
```

Set `public_origin` to the address of the site and `evidence_dir` to a private folder
for the result. Give it questions that have results:

```sh
node scripts/operations/office-smoke.cjs --entry "$public_origin" --output "$evidence_dir" \
  '找臺灣河川水質監測資料' '找花蓮縣河川水質監測資料'
```

| Exit code | Meaning |
| --- | --- |
| `0` | All is well. |
| `1` | The entry, a search or the click failed. |
| `2` | The tool itself failed, or an argument is wrong. Fix this first. It says nothing about the site. |

Each run makes a folder in `evidence_dir` with a screenshot of each search and
`summary.json`: the number of cards, the time, and the messages on the page. The click
is a made-up one that the server refuses with 422, so it doesn't count in the
statistics. With the `interaction_request_id` in the summary, you can
[find it in the logs](alarms.md#follow-one-request).

To check an older version, use the program from its own checkout. If the folder for
temporary files is on a network disk, give another one with `--temp-base`.

## Show a notice

Visitors see the notice at the top of the page. You can announce planned work before it
starts, and the notice goes away by itself at the end.

The user of the [nightly refresh](nightly-refresh.md#rights-in-the-cluster) may change the
notice. Set `kubeconfig` to its file and `namespace` to that of the site:

```sh
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" \
  --namespace "$namespace" set \
  --start "$maintenance_start" --end "$maintenance_end" \
  --kind scheduled --text "系統更新期間將暫停搜尋。"
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" \
  --namespace "$namespace" show
python3 scripts/depositarai.py notice --kubeconfig "$kubeconfig" \
  --namespace "$namespace" clear
```

- Both times need the time zone, for example `2030-01-15T21:30:00+08:00`. The end is at
  most 30 days away. Visitors see the times in their own time zone.
- `--kind scheduled` shows 預定維護 (planned maintenance), and `degraded` shows 服務降級
  (reduced service).
- The text has at most 120 characters, without HTML.

Nothing restarts. The page shows the change after about a minute, when it loads again.
If it takes more than two minutes, see whether the Pod `web` is well.
`site_notice_k3s_target_invalid` means that `inputs.notice` and the running site don't
fit together. The notice doesn't stop any search. To close the site, use the
[maintenance page](release.md#2-show-the-maintenance-page).

## Change the settings of the VM

All settings of the VM are in `nginx.conf` in its folder. The container sees this folder as
`/run/edge-tls`. Don't edit the file by hand. Set and export the names, and define the
functions, as in [Set up the VM](#set-up-the-vm). `EDGE_TLS_VM_DIR` is the folder of the running
proxy. Then set `vm_compose` to the function that started it:

```bash
vm_compose=office_vm_direct_compose    # with a tunnel: office_vm_compose
docker inspect --format \
  '{{range .Mounts}}{{if eq .Destination "/run/edge-tls"}}{{.Source}}{{end}}{{end}}' \
  "$("$vm_compose" ps -q edge)"
```

**Stop if** this doesn't print the path in `EDGE_TLS_VM_DIR`. Then the running proxy reads
another folder, and you would test and change the wrong file.

1. Save the file that works. It is your way back:

    ```sh
    cp -p -- "$EDGE_TLS_VM_DIR/nginx.conf" "$EDGE_TLS_VM_DIR/nginx.conf.before"
    ```

2. Make the new one, but write it to `nginx.conf.new` in the same folder. For a direct
    connection, use the `render-vm` command of [Set up the VM](#set-up-the-vm). **With a tunnel,
    use the one of [Use a tunnel](#use-a-tunnel), step 5,** with its `--transport ssh-reverse` and
    the address and port of the tunnel. Then look at the difference:

    ```sh
    diff -- "$EDGE_TLS_VM_DIR/nginx.conf" "$EDGE_TLS_VM_DIR/nginx.conf.new"
    ```

    **Stop if** more is different than what you wanted to change. Otherwise let the running
    Nginx check the file, and put it in place only if it passes:

    ```bash
    "$vm_compose" exec -T edge nginx -t -c /run/edge-tls/nginx.conf.new &&
      mv -- "$EDGE_TLS_VM_DIR/nginx.conf.new" "$EDGE_TLS_VM_DIR/nginx.conf"
    ```

3. Load it. This loads the file without a break, and then looks at the answer of the site:

    ```bash
    "$vm_compose" exec -T edge \
      nginx -t -c /run/edge-tls/nginx.conf &&
    "$vm_compose" exec -T edge \
      nginx -s reload -c /run/edge-tls/nginx.conf &&
    python3 - "$public_origin" "$office_ca" <<'PYTHON'
    import ssl
    import sys
    from contextlib import closing
    from http.client import HTTPSConnection
    from urllib.parse import urlsplit

    origin = urlsplit(sys.argv[1])
    context = ssl.create_default_context(cafile=sys.argv[2])
    with closing(HTTPSConnection(origin.hostname, origin.port, context=context, timeout=10)) as conn:
        conn.request("GET", "/healthz", headers={"Host": origin.netloc})
        with conn.getresponse() as response:
            if response.status != 200:
                raise SystemExit("HTTPS health check failed")
            if response.headers.get_all("Strict-Transport-Security") != ["max-age=86400"]:
                raise SystemExit("HSTS header mismatch")
    PYTHON
    ```

4. If something is wrong, put the old file back, and do step 3 again:

    ```sh
    cp -p -- "$EDGE_TLS_VM_DIR/nginx.conf.before" "$EDGE_TLS_VM_DIR/nginx.conf"
    ```

- **Another network.** Keep an SSH connection to the VM open while you change the list,
  so that you can go back. Then try the site from a computer in each network.
- **Another address of the site.** Don't change the running folder. Make new
  certificates, a new folder and new values, and set up the entry again beside the old
  one.
- **HTTPS only (HSTS).** The VM tells browsers to use only HTTPS for one day. So before the
  first visitor comes, browsers must trust the certificate, and you must have tried once to
  renew it. Use `--no-hsts` only for a test name. A browser that has seen the message keeps
  to it for that day, so the certificate must stay valid when you go back.

## Errors that the entry makes itself

If a request fails before it reaches the website, one of the parts in front of it
answers. A page shows an error page in both languages. A request of the program gets
JSON:

| Status | `error.code` | Which part | Meaning |
| --- | --- | --- | --- |
| 400 | `invalid_request` | browser check | The request is malformed. |
| 403 | `challenge_required` | browser check | The browser must pass the check first, at `verification_path`. |
| 403 | `forbidden` | host | The client certificate isn't known. |
| 404 | `not_found` | browser check | This address doesn't exist. |
| 421 | `misdirected_request` | any | Another host name than `public_origin` |
| 429 | `rate_limited` | browser check | Too many requests. `retry_after_seconds` says how long to wait. |
| 502, 504 | `bad_gateway`, `gateway_timeout` | host or VM | The next part doesn't answer, or not in time. |
| 503 | `service_unavailable` | browser check | The next part doesn't answer. |
| 503 | `public_entry_maintenance` | VM or browser check | The site is closed on purpose. |

If the VM itself answers with 502 or 504, it can't reach the host: look at the network
or the tunnel. When the VM shows its maintenance page, the answer has the header
`X-DepositAR-Maintenance: planned`.

## Limits

Each part in front of the website limits how much one address can use. An address is
often a whole school or office, so ten browsers behind one address can open the site at
the same time.

| Where | Per address | Together |
| --- | --- | --- |
| VM, connections | 16 | 4,096 |
| VM, requests | 30 per second, 90 at once, 16 at the same time | |
| VM, scripts and styles | 30 per second, 200 at once, 128 at the same time | 512 at the same time |
| Host, connections from the VM | | 48 |
| Browser check, connections | 12 | 16 |
| Browser check, requests | 20 per second, 40 at once | 100 per second, 100 at once |
| Browser check, new searches, overviews, conversations and ratings | 2 per second, 6 at once | |
| Browser check, scripts and styles | 20 per second, 120 at once | 50 per second, 120 at once, 12 at the same time |
| Browser check, the catalog file | 2 per minute, 2 more at once, 1 at the same time | 4 at the same time |

- Scripts and styles have their own limit, so ten people can open the page at once and
  still search. The VM keeps a copy of these files.
- The website server works on 32 requests at a time. The limits of the browser check
  leave room for requests that don't come through the entry.
- A search may take 130 seconds. Each part outside waits ten seconds longer than the one
  behind it.
- A request may have 4 KiB. Its headers have two places of 8 KiB, and each header must
  fit into one.

How many searches a visitor may make is another limit. See
[public access](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PUBLIC_ACCESS.md).
