# Our own site

This page is only about the site that the maintainers run, and about its machines. It has what the
[handbook](../guide/index.md) leaves out, because no other site needs it. Addresses, host names and
accounts are in our private notes, and never on this page.

## How a request reaches the site

Visitors don't open an address of the host. They open an address of the office VM, a small virtual
machine in the office network, and it passes each request on:

```text
browser → office VM (HTTPS) → listener on the host (HTTPS with a client certificate)
        → browser check and quotas → website
```

The host accepts only the office VM. It knows it by its address and by the fingerprint of its
certificate.

## Share the host

The host also builds images and runs tests. These rules keep that away from the search.

### Who uses which CPUs

The host has 32 CPUs. The Pods of k3s use only 16–31, and everything else uses 0–15. Three files in
[`deploy/k3s/host/`](../../deploy/k3s/host/) set this. On a new host, put them in place before k3s
starts for the first time:

| File | Goes to |
| --- | --- |
| `phase2.yaml` | The settings of k3s, `/etc/rancher/k3s/config.yaml` |
| `depositaraipods.slice` | `/etc/systemd/system/` |
| `phase2-slice.conf` | `/etc/systemd/system/k3s.service.d/` |

To check it, set `K3S_RUNTIME_ENDPOINT` to the socket of containerd, `K3S_RUNTIME_NAMESPACE` to
`k8s.io`, and `K3S_POD_CGROUP` to the folder of the slice below `/sys/fs/cgroup`. The first command
must show `16-31`, and the second one must find nothing outside:

```sh
systemctl show depositaraipods.slice --property=EffectiveCPUs
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.preflight --pod-affinity \
  --runtime-endpoint "$K3S_RUNTIME_ENDPOINT" \
  --runtime-namespace "$K3S_RUNTIME_NAMESPACE" --pod-cgroup "$K3S_POD_CGROUP"
```

### Work that could disturb the search

Some work needs the disk, the GPUs or many CPUs of the host for a while. Before you start, know how
long each step and its undoing take, and stay away from [the times of the nightly
refresh](../guide/operations.md#what-runs-when). Search for the same things before and during the
work, at least 20 times. Stop and undo the last step if one of these is true:

- A search takes 25 percent or 250 ms longer than before.
- One search in a hundred fails, or one percentage point more than before.
- The site runs another version than before.
- Of the CPUs 0–15, less than 80 percent are idle, or 10 percentage points less than before.
  `LC_ALL=C mpstat -P 0-15 1 60` measures this for a minute.

The commands in [Check that the time is enough](#check-that-the-time-is-enough) stop a step that
doesn't fit. After work on the GPUs or on k3s, [check the
models](../guide/operations/install.md#check-the-models-on-the-gpus).

### Folders for temporary files

Each test or build makes one folder in `$SCRATCH_ROOT`, named `run-` and something unique. In it, a
file `.depositarai-scratch` says whose folder it is and whether it can go:

```text
owner: agent-name
purpose: build cache
regenerable: no
```

Write `yes` only when the run is over and everything in the folder can be made again. Data, results,
models and indexes belong somewhere else. A timer deletes the folders with `yes` after seven days.
It leaves a folder alone if it finds a link, a mount or a name in it that it doesn't expect. This
shows what it would delete:

```sh
python3 -I -B scripts/operations/cleanup_scratch.py "$SCRATCH_ROOT" --dry-run
```

To write to such a folder again, take the lock of `$SCRATCH_ROOT` with `flock` and set the file back
to `no`. The timer is `depositarai-scratch-cleanup` in `deploy/systemd`. It is a user unit, and its
service names the file with its two paths.

To move a finished folder to the archive, stop everything that writes to it. `ARCHIVE_DIR` is a new
folder there. Delete the original only if all of these commands succeed:

```sh
rsync -aHAXx -- "$RUN_DIR/" "$ARCHIVE_DIR/" &&
  diff -rq --no-dereference -- "$RUN_DIR" "$ARCHIVE_DIR" &&
  archive_delta=$(rsync -aHAXxni --checksum -- "$RUN_DIR/" "$ARCHIVE_DIR/") &&
  test -z "$archive_delta"
```

## Prepare the network

For a new office VM, settle these things with whoever runs the network:

1. The address and port of the VM that the office can reach, and those of the host that the VM can
   reach. If the VM can't reach the host at all, [use a tunnel](#use-a-tunnel).
2. The one address from which the requests of the VM arrive at the host. Other machines may share
   it. They have no certificate, so the host turns them away.
3. The firewall lets only this address reach the port of the host, and only the office networks
   reach the port of the VM. Nobody may forward the port of the VM to the internet, because the VM
   would then see the address of the router in place of the visitor's.

## Certificates of the office VM

These come from the CA of the organization, or from one of our own. The certificates between the
listener and the entry are in the [handbook](../guide/operations/certificates.md). Each file name is
fixed. Folders have the mode 0700, and files 0600:

| File | Where | What it is |
| --- | --- | --- |
| `server.crt`, `server.key` | VM | The certificate of the website for its public host name |
| `office-ca.crt` | VM | The CA of that certificate |
| `client.crt`, `client.key` | VM | With these, the VM proves to the host who it is. |
| `origin-ca.crt` | VM | The CA of the listener's certificate |
| `server.crt`, `server.key` | Secret `cutover.office.tls` | The listener's certificate. Its name differs from the public host name. |
| `vm-ca.crt` | Secret `cutover.office.tls` | The CA of the VM's `client.crt` |

This shows how long those on the VM are still valid. Run it there. `EDGE_TLS_VM_DIR` is the folder
of the running proxy:

```sh
python3 scripts/depositarai.py edge-tls inventory-vm --vm-dir "$EDGE_TLS_VM_DIR"
```

`status` is `warning` with 21 days or less left, and `error` with 7 days or less or if a file can't
be read. `key_code` is about the private key. If it isn't `ok`, make the key an ordinary file
without links that belongs to the account of the proxy, with the mode 0600, in the same folder.

**To renew one,** put all files into a new folder on the VM, and keep the old one as the way back.
Then follow the row of what changes. If its CA changes too, the other side must first trust both
CAs:

| What changes | Order |
| --- | --- |
| `server.crt` on the VM | [Start the proxy](#set-up-the-vm) with the new folder. |
| `client.crt` on the VM | Release with the fingerprints of the old **and** the new one in `cutover.office.clientFingerprints`, and with both CAs in `vm-ca.crt` if the CA changes. Start the proxy with the new folder. When it works, release without the old one. |
| `server.crt` of the listener | If its CA changes, put both into `origin-ca.crt` on the VM first. Then release with a new Secret. |

If the site doesn't answer 60 seconds after you stopped the old proxy, [start the old
folder](#go-back-to-the-old-folder) at once. So check before that its certificates are still valid.

### Go back to the old folder

A folder works only with the listener that it was made for. If the listener has other values than
before, first put the old ones back with a
[release](../guide/operations/release.md#change-a-setting). With the order above, this isn't
necessary. Then define the functions of [Set up the VM](#set-up-the-vm), export its names, and start
the old folder with the function for its kind of connection, `office_vm_direct_compose` or
`office_vm_compose`:

```bash
EDGE_TLS_VM_DIR="$old_vm_dir" office_vm_start_with_retention "$old_compose"
```

At last, [search like a visitor](#search-like-a-visitor).

## Set up the listener on the host

The listener is the Deployment `office-origin`. Fill in `cutover.office` in the values of the site:

| Value | What it is |
| --- | --- |
| `bindAddress`, `bindPort` | The address and port of the host for the VM. With a tunnel, the loopback address and `k3s_origin_port`. |
| `vmCIDR` | The address from which the requests arrive, with `/32`. With a tunnel, the address of the host in the network of the Pods: `ip -4 address show cni0` |
| `clientFingerprints` | The SHA-256 of the VM's certificate: `openssl x509 -in client.crt -outform DER \| sha256sum` |
| `tls` | The Secret with the certificates |

Also set `images.office-origin` to the full name of the `public-edge` image with its digest, as in
`images.json` from [the installation](../guide/operations/install.md#install-the-job). A release
never changes this image by itself. Only one listener can hold the port, so the entry is down for a
moment whenever the listener gets a new Pod.

### Check the listener without visitors

On a new host, do this before the first visitor comes in, while the nightly refresh is still off. It
starts the whole site, but only the host itself can reach the listener.

You need certificates for a test that are valid for more than 14 days, from a CA of your own: one
for the host name of the site, one for a client, and one for a second client that the host doesn't
know. Make a Secret of them [like the real one](#certificates-of-the-office-vm), with the three
files [from the listener to the
entry](../guide/operations/certificates.md#create-the-certificates-inside-the-site).

1. Write these values into the file `OFFICE_PRECHECK_VALUES`:

    ```yaml
    cutover:
      office:
        vmCIDR: 127.0.0.1/32
        clientFingerprints: [<SHA-256 of the test client certificate>]
        tls: <name of the test Secret>
    images:
      office-origin: <the full name of the public-edge image, with its digest>
    ```

2. Look at which cluster you are going to change. **Stop if** this isn't the right host:

    ```sh
    export KUBECONFIG=         # an administrator's kubeconfig
    export K3S_IMAGE_STORE=    # a folder on the disk with the images of k3s
    kubectl cluster-info && kubectl get nodes,namespaces
    ```

3. Write the settings of the entry into the cluster. A release does this itself only when
    `cutover.office.enabled` is true, and here it is still false. **Go on only if** the last line
    appears:

    ```sh
    PRECHECK_DIR=$(mktemp -d) &&
    echo '{}' | tee "$PRECHECK_DIR/installed.json" > "$PRECHECK_DIR/images.json" &&
    PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.settings \
      depositarai-shadow "$PRECHECK_DIR" -f "$SITE_VALUES" -f "$OFFICE_PRECHECK_VALUES" \
      --set cutover.office.enabled=true && echo "The settings are in the cluster."
    ```

4. Release, and open a way to the listener:

    ```bash
    bash scripts/operations/k3s-release.sh shadow depositarai-shadow "" \
      -f "$SITE_VALUES" -f "$OFFICE_PRECHECK_VALUES" -f "$PRECHECK_DIR/settings.json" \
      --set cutover.office.precheck=true,cutover.office.enabled=false || exit 1
    kubectl -n depositarai-shadow port-forward --address 127.0.0.1 \
      deployment/office-origin 18443:8443
    ```

5. In a second terminal, set `PUBLIC_ORIGIN` to the address of the site and the other names to the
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

The next release needs the real values again, with `precheck: false` and `enabled: true`.

## Set up the VM

The VM runs one container with Nginx. You need a checkout of the commit that the site runs, Docker
Compose, and a new folder for each set of files. Set these names:

| Name | What it is |
| --- | --- |
| `EDGE_TLS_VM_DIR` | The new folder, with the VM's certificates in it |
| `EDGE_TLS_VM_BIND`, `EDGE_TLS_PUBLIC_PORT` | The address and port that visitors open |
| `public_origin` | The address in the browser, for example `https://search.example.org` |
| `origin_address`, `origin_port` | The address and port of the host |
| `origin_dns` | The name in the listener's certificate |
| `office_ca` | The path of `office-ca.crt` |
| `office_client_cidrs_file` | A file with the networks that may come in, one in each line, such as `192.0.2.0/24` |
| `office_retention_steps` | A Bash script of our own. It checks that the VM shows the maintenance page and that [old data is deleted](../guide/operations/visitor-data.md#see-that-it-is-deleted), and ends with an error if not. |

First define these functions. The last one puts up the maintenance page, starts the container, runs
the checks, and takes the page off only if all of them pass:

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

If another proxy runs already, visitors must see its maintenance page before you stop it. It reads
the page from its own folder, so `running_vm_dir` is the folder of the proxy that runs now:

```sh
echo unknown > "$running_vm_dir/maintenance"
curl --cacert "$office_ca" --silent --show-error --output /dev/null --dump-header - "$public_origin/" |
  grep -Eic '^HTTP/[0-9.]+ 503|^X-DepositAR-Maintenance: planned'
```

**Go on only if** this prints `2`. Stop the old proxy with its own Compose file and its own
`EDGE_TLS_VM_DIR`, and keep its folder. Then make the settings of Nginx and start:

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

### Check a new office VM

If the site doesn't answer 60 seconds after the start, [go back to the old
folder](#go-back-to-the-old-folder). Otherwise:

1. [Search like a visitor](#search-like-a-visitor). Each cookie in the browser must be `Secure`.
2. Try the site from a computer in each network on the list, and from one that isn't on it. **Stop
   the proxy if** the last one gets an answer. A router in front of the VM then hides the real
   addresses.
3. Search from one network, from another one, and from the first one again, and run this on the host
    after each search. It prints a name for the network of the newest search. Nobody else may search
    meanwhile:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" exec quota-redis-0 -- \
      sh -c 'cat "$(ls -t /data/appendonlydir/*.incr.aof | head -n 1)"' |
      grep -ao 'network:[0-9a-f]\{64\}' | tail -n 1
    ```

    The first and the third name must be the same, and the second one another. If all three are the
    same, all visitors share one quota, and the cause is the same router.

## Use a tunnel

If the VM can't reach the host, the host opens an SSH connection to the VM and keeps it. The VM
sends its requests back through this connection. The certificates stay the same, so nobody else on
the two machines can use the tunnel.

Two SSH connections lie one in the other. The outer one uses the SSH server that the VM has already.
The inner one goes to a small SSH server of the operator's own account, which allows this one tunnel
and nothing else. `loopback_ipv4` is the loopback address in numbers.

1. **Set up the SSH server on the VM,** in the checkout. `sshd_bin` is the path of `sshd`:

    ```sh
    umask 077
    vm_ssh="$HOME/.config/depositar-edge-tls"
    install -d -m 0700 "$vm_ssh"
    ssh-keygen -t ed25519 -N '' -f "$vm_ssh/host_key"
    install -m 0700 src/depositarai/operations/deployment/edge_tls_ssh_stdio.py "$vm_ssh/sshd-stdio"
    install -m 0600 deploy/edge-tls/ssh-reverse-sshd.conf "$vm_ssh/sshd.conf"
    printf 'HostKey "%s"\nAllowUsers %s\n' "$vm_ssh/host_key" "$(id -un)" >> "$vm_ssh/sshd.conf"
    "$sshd_bin" -t -f "$vm_ssh/sshd.conf"
    ```

2. **Make two keys on the host,** `transport_id` and `id`, in `~/.config/depositar-edge-tls/` with
    `ssh-keygen -t ed25519 -f`. The folder has the mode 0700, and the files 0600. Copy the public
    halves to the VM, and compare their fingerprints. The first line goes into
    `~/.ssh/authorized_keys` of the VM, and the second one into `tunnel_authorized_keys` in
    `~/.config/depositar-edge-tls/`:

    ```text
    restrict,command=".config/depositar-edge-tls/sshd-stdio" ssh-ed25519 <transport_public_key>
    restrict,port-forwarding,permitlisten="<loopback IPv4>:<forward_port>" ssh-ed25519 <forward_public_key>
    ```

3. **Write two files on the host,** in the same folder. `known_hosts` has one line for the SSH
    server of the VM, and one for the name `depositar-edge-tls-inner` with the new `host_key.pub`.
    `reverse.json` has the ports. `forward_port` is a free port of the VM, and `k3s_origin_port` is
    the port of the listener on the host:

    ```json
    {
      "ssh_target": "<user>@<VM>",
      "ssh_port": 22,
      "forward_port": 18443,
      "k3s_origin_port": 29443
    }
    ```

4. **Check that the tunnel allows nothing else.** Set `vm_target` to the `ssh_target` and `ssh_port`
    to the port, and run this on the host. **Each of the last five commands must fail at once,**
    because a session or a forwarding is refused. If a message is about a key, repair the keys
    first:

    ```bash
    cd "$HOME/.config/depositar-edge-tls"
    options=(-F none -T -o BatchMode=yes -o IdentitiesOnly=yes -o IdentityAgent=none
      -o StrictHostKeyChecking=yes -o UserKnownHostsFile=known_hosts
      -o GlobalKnownHostsFile=/dev/null)
    outer=(ssh "${options[@]}" -i transport_id -p "$ssh_port" -- "$vm_target")
    inner() {
      timeout 10s ssh "${options[@]}" -o ExitOnForwardFailure=yes -i id \
        -o "ProxyCommand=${outer[*]} edge-tls-transport" "$@"
    }
    inner_target="${vm_target%@*}@depositar-edge-tls-inner"
    timeout 10s "${outer[@]}" true
    inner -- "$inner_target" true
    inner -W "$loopback_ipv4:22" -- "$inner_target"
    inner -N -R "$loopback_ipv4:18444:$loopback_ipv4:22" -- "$inner_target"
    inner -N -R ".config/depositar-edge-tls/denied.sock:$loopback_ipv4:22" -- "$inner_target"
    ```

    On the VM, `"$sshd_bin" -T -f "$vm_ssh/sshd.conf"` must show `allowtcpforwarding remote`,
    `allowstreamlocalforwarding no`, `gatewayports no`, `maxsessions 0`, `clientaliveinterval 5` and
    `clientalivecountmax 3`.

5. **Make the settings of the VM.** Do [Set up the VM](#set-up-the-vm) up to the functions, with a
    new folder in `reverse_vm_dir`, and fill the list `office_allow` as there. Docker Compose must
    know `!reset`, as the versions 5.5.0 and 5.6.0 do:

    ```bash
    umask 077
    export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
    export EDGE_TLS_VM_DIR="$reverse_vm_dir" EDGE_TLS_VM_BIND EDGE_TLS_PUBLIC_PORT
    python3 scripts/depositarai.py edge-tls render-vm --transport ssh-reverse \
      --public-origin "$public_origin" --vm-bind-address "$EDGE_TLS_VM_BIND" \
      --origin-name "$origin_dns" --origin-address "$loopback_ipv4" \
      --origin-port "$forward_port" "${office_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
    office_vm_compose config --format json |
      jq -e '.services.edge | .network_mode == "host" and (.ports // [] | length == 0)' &&
    office_vm_compose pull
    ```

6. **Install the service on the host.** Its checkout must stay where it is, and its account needs
    lingering. A Python that works with this checkout must be in the `PATH` that
    `systemctl --user show-environment` shows:

    ```sh
    service_dir="$HOME/.local/share/depositar-edge-tls"
    install -d -m 0700 "$service_dir"
    ln -sfn "$(pwd -P)" "$service_dir/operator"
    install -D -m 0644 deploy/edge-tls/ssh-reverse.service \
      "$HOME/.config/systemd/user/depositar-edge-tls-reverse.service"
    systemctl --user daemon-reload
    ```

7. **Switch.** Show the maintenance page on the old proxy, check it, and stop the proxy, as in [Set
    up the VM](#set-up-the-vm). Then start the tunnel on the host:

    ```sh
    systemctl --user enable --now depositar-edge-tls-reverse.service
    ss -ltn
    ```

    On the host, the port of the listener must be open only on the loopback address. On the VM, the
    same must be true for the port of the tunnel. **Stop the service at once if** one of them shows
    another address. Otherwise start the VM:

    ```bash
    EDGE_TLS_VM_DIR="$reverse_vm_dir" office_vm_start_with_retention office_vm_compose
    ```

8. [Check the new office VM](#check-a-new-office-vm). Then stop the service for a moment. Visitors
   must see the error page of the VM, and the site must come back with the service.

If the tunnel breaks, the service starts it again after five seconds. If the port on the VM is still
in use, an old session holds it. The VM closes such a session after half a minute at most.
`journalctl --user -u depositar-edge-tls-reverse.service` shows the log.

**To change between tunnel and direct connection,** first give the listener the values for the new
way. Then switch as in step 7, to the other folder and with its own function. The tunnel must be up
before the VM needs it.

## Change the settings of the VM

All settings of the VM are in `nginx.conf` in its folder. Don't edit it by hand. Set the names and
define the functions as in [Set up the VM](#set-up-the-vm). `vm_compose` is the function that
started the running proxy:

```bash
vm_compose=office_vm_direct_compose    # with a tunnel: office_vm_compose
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

2. Make the new one with the same `render-vm` command as at the start, but write it to
    `nginx.conf.new`. With a tunnel, this is the command with `--transport ssh-reverse`. Then look
    at the difference. **Go on only if** nothing else has changed than what you wanted:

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

4. Look at the answer of the site. This must print `2`, or `1` for a name with `--no-hsts`:

    ```sh
    curl --cacert "$office_ca" --silent --show-error --output /dev/null --dump-header - "$public_origin/healthz" |
      grep -Eic '^HTTP/[0-9.]+ 200|^Strict-Transport-Security: max-age=86400'
    ```

    If it prints less, copy `nginx.conf.before` to `nginx.conf` and load it again.

For another network, keep an SSH connection to the VM open, and then try the site from each network.
For another address of the site, make a new folder with new certificates, and leave the running one
as it is. HSTS makes browsers insist on HTTPS for one day, so the certificate must stay valid for
that long, also if you go back.

## Search like a visitor

This opens the site in a real browser, passes the browser check, searches, and clicks on a result.
Do it after each switch, release and way back. You need a Linux computer that can reach the site and
trusts its certificate. Install the tools once, in the checkout:

```sh
bash scripts/ci/install/install-tool.sh node "$HOME/.local/depositarai-node"
export PATH="$HOME/.local/depositarai-node/bin:$PATH"
bash scripts/ci/install/install-npm.sh web
(cd web && npm exec -- playwright install chromium)
```

Then ask questions that have results. `evidence_dir` is a private folder:

```sh
node scripts/operations/office-smoke.cjs --entry "$public_origin" --output "$evidence_dir" \
  '找臺灣河川水質監測資料' '找花蓮縣河川水質監測資料'
```

It exits with 0 if all is well, and with 1 if the entry, a search or the click failed. With
`monitoring_unknown`, the website [doesn't know the
periods](../guide/operations/visitor-data.md#what-visitors-can-read-about-it) that its page shows to
visitors. 2 means that the tool itself failed, which says nothing about the site. Each run makes a
folder with a screenshot of each search and `summary.json`. With the `interaction_request_id` in it,
you can [follow the click through the logs](../guide/operations/alarms.md#follow-one-request).

## Write down each release

The record of a release on GitHub is public. The weekly cleanup of the images reads it to see which
ones the site may still need. So write it down after each release and each way back. `COMMIT` is one
of the [names in the commands](../guide/operations.md#names-in-the-commands):

```sh
gh api 'repos/{owner}/{repo}/deployments' -f "ref=$COMMIT" -f environment=live \
  -F auto_merge=false -F 'required_contexts[]' --jq .id
```

### Old images in the registry

Every Monday at 6:17 UTC, the workflow `Old images` lists which images nobody needs any more. It
deletes them only if the repository variable `DELETE_OLD_IMAGES` is `true`. Before you set it, run
the workflow by hand and read the list. No running Pod may use one of these digests:

```sh
gh workflow run old-images.yml
gh run watch    # choose the run
gh run view --log    # choose it again
gh variable set DELETE_OLD_IMAGES --body true
```

The workflow keeps:

- what is younger than 14 days or has no tag
- the newest five versions of each package
- the images of all commits on `main` since the oldest release that the site may still need: those
  of the last 30 days, and always the running one and the one before
- all versions of `public-edge`, because `images.office-origin` can stay on an old one for months
- the CI image of `main`, and the signature of every image that stays

## Practise a rebuild

You can build a second index next to the live site. It has its own namespace and its own volumes,
and no visitor sees it. It shows you whether your notes are complete and how long the build takes.
It uses the embedding model of the live site, so searches can get slower meanwhile.

You need 32 GiB for the index and 2 GiB for the work, both with 50,000 free inodes, and 1.5 CPU
cores and 10 GiB of memory for OpenSearch and the Job. Plan eight hours. They must end before 19:25
UTC.

### Check that the time is enough

Run this in the shell before the practice. It defines `phase2_window`, which fails if a step doesn't
fit before the next refresh. Its three numbers are the seconds for the step, for checking it and for
undoing it. `mutate` checks the time and then runs a command. Undoing is always allowed.

```bash
set -euo pipefail
export KUBECONFIG="$HOME/.kube/config"
umask 077
phase2_window() {
  local now opens clock reserve=0 seconds
  local day=86400 refresh_start=$((19 * 3600 + 25 * 60))
  local refresh_end=$((20 * 3600 + 48 * 60))
  if (( $# != 3 )); then
    printf '%s\n' 'Provide rollout, verification and rollback seconds.' >&2
    return 1
  fi
  for seconds in "$@"; do
    if [[ ! $seconds =~ ^[1-9][0-9]{0,4}$ ]]; then
      printf '%s\n' 'Each phase needs a positive budget in seconds.' >&2
      return 1
    fi
    reserve=$((reserve + seconds))
  done
  now=$(date -u +%s) || return 1
  opens=$(date -ud '2026-12-15 04:30 UTC' +%s) || return 1
  clock=$((now % day))
  if (( now < opens || (clock >= refresh_start && clock < refresh_end) )); then
    printf '%s\n' 'The maintenance window is closed.' >&2
    return 1
  fi
  if (( reserve >= (refresh_start - clock + day) % day )); then
    printf '%s\n' 'Rollout, verification and rollback must finish before 19:25 UTC.' >&2
    return 1
  fi
}
mutate() {
  phase2_window "${@:1:3}" || return 1
  shift 3
  "$@"
}
```

### Run the practice

1. [Copy the metadata](../guide/operations/install.md#copy-the-metadata) as for an installation.
2. Set `REHEARSAL_NS=depositarai-bootstrap-drill`. Write a file `REHEARSAL_INPUTS` with the volumes
   and claims for that namespace: the index (`data-index-opensearch-search-0`), the code, the
   bundle, the word lists and the work folder. Every volume needs a new name and a folder of its
   own, with the owner and the mode from [Create the
   volumes](../guide/operations/install.md#create-the-volumes). The file also has the settings, the
   certificates and the administrator's Secret for this OpenSearch.
3. Write a file `REHEARSAL_VALUES` with the names of these objects, the node labels, the digests of
   the same images as on the live site, and `identity.embeddingManifest`.
4. Set `SITE_LEASE` to the lock file of the site, and `LIVE_REFRESH_ROOT` to the folder of the live
   refresh. Nobody else may hold one of the two locks.
5. Run the block. It installs the Job and then waits for you. Read `render.yaml`: every object must
   be in the namespace of the practice, and none may be a route. In a second terminal, [check the
   certificate and the
   administrator](../guide/operations/install.md#check-the-certificate-and-the-administrator) with
   the names of the practice.

**Stop with Ctrl+C if** that check fails, or if one of these is true later. Search the live site for
the same things at least 20 times before you start, and again and again while the Job runs:

- one search in a hundred fails, or one percentage point more than before
- a search takes 25 percent or 250 ms longer than before
- the site runs another version than before
- a disk or the free CPUs come near their limit
- you can't measure one of these

If the check is good, type `ready`:

```bash
(
  set -euo pipefail
  ns=depositarai-bootstrap-drill
  live=depositarai-shadow
  k() { kubectl --request-timeout=30s -n "$ns" "$@"; }
  exec 8<"$SITE_LEASE" 9<"$LIVE_REFRESH_ROOT"
  flock -xn 8
  flock -xn 9
  phase2_window 36500 120 900
  kubectl create namespace "$ns"
  k create -f "$REHEARSAL_INPUTS"
  chart() {
    local action=$1
    shift
    helm "$action" bootstrap deploy/k3s/chart -n "$ns" \
      -f deploy/k3s/values-shadow-cpu.yaml -f "$REHEARSAL_VALUES" \
      -f "$BOOTSTRAP_RECORD/catalog-values.json" \
      --set catalogStaging.enabled=true,route.enabled=false,storage.index=32Gi \
      --set catalogStaging.allowRoutedBootstrap=true,catalogStaging.useLiveEmbedding=true \
      --set catalogStaging.embeddingCPU=2,catalogStaging.wallSeconds=36000 "$@"
  }
  chart template > "$BOOTSTRAP_RECORD/render.yaml"
  PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.preflight \
    --release-tls "$BOOTSTRAP_RECORD/render.yaml" \
    --kubeconfig "${KUBECONFIG:?select the rehearsal kubeconfig}" --namespace "$ns" || exit 1
  chart install
  kubectl -n "$ns" rollout status statefulset/opensearch-search --timeout=5m
  settings=$(k get job/catalog-staging -o json |
    jq -er '.spec.template.spec.volumes[] | select(.name=="settings").configMap.name')
  k get "configmap/$settings" -o json |
    jq -er '.data["inputs.json"]' > "$BOOTSTRAP_RECORD/inputs.json"
  expected=$(jq -er '.embedding.services["ollama-embedding"].image' \
    "$BOOTSTRAP_RECORD/inputs.json")
  actual=$(kubectl -n "$live" get deployment/filtered-embedding -o json |
    jq -er '.spec.template.spec.containers[] | select(.name=="filtered-embedding").image')
  test "$actual" = "$expected"
  read -r -p 'Type ready after TLS, admin and live health checks pass: ' approval
  test "$approval" = ready
  phase2_window 36200 120 900
  policy=bootstrap-drill-to-embedding
  kubectl -n "$live" create -f - <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: $policy
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: depositarai-shadow
      app.kubernetes.io/component: filtered-embedding
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: $ns
          podSelector:
            matchLabels:
              app.kubernetes.io/name: depositarai-shadow
              app.kubernetes.io/component: catalog-staging
      ports: [{port: 11434, protocol: TCP}]
EOF
  cleanup() {
    local status=0
    kubectl --request-timeout=45s -n "$live" delete networkpolicy "$policy" \
      --ignore-not-found || status=1
    if ! k get job/catalog-staging -o json | jq -e '.status.completionTime' >/dev/null; then
      k patch job/catalog-staging --type merge -p '{"spec":{"suspend":true}}' || status=1
      kubectl -n "$ns" wait --for=delete pod -l job-name=catalog-staging \
        --field-selector=status.phase!=Failed --timeout=120s \
        || test -z "$(k get pods -l job-name=catalog-staging -o name \
          --field-selector=status.phase!=Failed)" || status=1
    fi
    return "$status"
  }
  trap cleanup EXIT
  trap 'exit 130' INT TERM
  chart upgrade --set catalogStaging.suspend=false
  deadline=$((SECONDS + 36200))
  while (( SECONDS < deadline )); do
    condition=$(k get job/catalog-staging -o json |
      jq -r '.status.conditions[]? | select(.status=="True") | .type')
    if grep -qx Complete <<< "$condition"; then break; fi
    if grep -Exq 'Failed|FailureTarget' <<< "$condition"; then
      k logs job/catalog-staging -c catalog-staging > "$BOOTSTRAP_RECORD/stage.json"
      exit 1
    fi
    sleep 15
  done
  grep -qx Complete <<< "$condition"
  k logs job/catalog-staging -c catalog-staging > "$BOOTSTRAP_RECORD/stage.json"
  jq -e --slurpfile expected "$BOOTSTRAP_RECORD/inputs.json" '
    .status == "vectors-complete" and .known_id_hit and .write_block and
    .manifest_sha256 == $expected[0].manifest_sha256 and
    .document_count == $expected[0].document_count and
    .computed_documents == .document_count and .reused_documents == 0 and
    .vector_chunk_count == $expected[0].vector_chunk_count
  ' "$BOOTSTRAP_RECORD/stage.json"
  cleanup
  trap - EXIT
)
```

The block holds both locks until it ends. So the hourly check for withdrawn datasets can't run, and
after three hours [its alarm](../guide/operations/alarms.md#dataset-visibility-check-stale) comes.
That is normal here.

When it ends, also after Ctrl+C, the block stops the Job and removes the rule that let it use the
live embedding model. Check that both have happened, that the site runs the same version as before,
and that a search is as fast as before.

Then write down how long each part took. The practice index and its volumes stay until you delete
the namespace and the folders.

## Leftovers

| What | When it goes away |
| --- | --- |
| `~/releases` and `~/release-tools` in the home of the refresh account. Releases ran from there until December 2026. | When no unit uses them any more. The command below shows it. |

This prints the units, and then the real path of the Python that each one starts. `as_refresh` is
one of the [names in the commands](../guide/operations.md#names-in-the-commands). If the unit for
the shared searches is a user unit, read it with `systemctl --user cat` as its account:

```sh
{
  as_refresh systemctl --user cat depositarai-k3s-{refresh,visibility}.service
  systemctl cat depositarai-trace-expiry.service
} | tee /dev/stderr | sed -En 's/^ExecStart="?([^" ]+).*/\1/p' | xargs sudo readlink -f
```

There must be three units and three paths. If none of them has `/releases/` or `/release-tools/` in
it, delete both folders and this section.

### The search user of the first installation

Do this once, after the first release of a commit from December 25, 2026 or later. The installation
used to make a search user with a fixed name. Today every index has one of its own, and nothing else
deletes the old one.

Set the [names in the commands](../guide/operations.md#names-in-the-commands), take the site lease,
and set `REFRESH_CONFIG` to the [settings file of the
refresh](../guide/operations/nightly-refresh.md#check-it-without-running-it). This deletes the user
and its role:

```bash
peer=$(kubectl --namespace "$SITE_NAMESPACE" get pod opensearch-search-0 \
  --output 'jsonpath={.status.podIP}')
as_refresh python3 -B - "$REFRESH_CONFIG" "$peer" <<'PY'
import json
import sys
from pathlib import Path

from depositarai.operations.catalog.transport import OLD_USER_PATHS, OpenSearchClient
from depositarai.secrets import read_secret

settings = json.loads(Path(sys.argv[1]).read_text())
client = OpenSearchClient(
    sys.argv[2],
    Path(settings["ca"]).read_bytes(),
    read_secret(Path(settings["admin_password"])),
)
for path in OLD_USER_PATHS:
    print(client.request("DELETE", path)[0])
PY
```

It prints three numbers. 200 means deleted, and 404 means that there was nothing to delete. Then
search on the site, and give back the lease.

### Going back to a commit from before the end of 2026

<!-- Remove after 2027-03-31: nobody goes back that far any more. -->

- If the commit has no `scripts/operations/k3s-release-tools.sh`, this host can't release it any
  more. Undo the change on `main` and release that. Until then, you can [go back by
  hand](../guide/operations/release.md#go-back-by-hand).
- If its `deploy/k3s/chart/values.yaml` has no `operator`, but `helm get values` shows one for the
  site, its chart refuses this setting. So go back by hand too.
- If that file has an `antibotStore`, it needs a Secret whose name newer releases don't keep. Take
  the newest one, and add it to `ARGS` in both commands with `make release` as
  `--set inputs.antibotStore=` and the name without `secret/`:

    ```sh
    kubectl --namespace "$SITE_NAMESPACE" get secrets --sort-by .metadata.creationTimestamp \
      --output name | grep antibot-store
    ```

  Older releases made these Secrets. You can delete one when no revision in `helm history` needs it.
- Names and folders were different then. Before you run any other command of that version, read its
  own guide: `git show "$COMMIT:docs/guide/operations.md"`.
