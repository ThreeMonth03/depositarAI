# Use a tunnel to the machine in front

You need this page only if the [machine in front of the site](machine-in-front.md) can't reach the
site. Then the machine of the site, here called the host, opens an SSH connection to the machine in
front, and keeps it. The machine in front sends its requests back through this connection. The
certificates stay the same, so nobody else on the two machines can use the tunnel. We use this only
for our own site.

Two SSH connections lie one in the other. The outer one uses the SSH server that the machine in front has already.
The inner one goes to a small SSH server of the operator's own account, which allows this one tunnel
and nothing else. `loopback_ipv4` is the loopback address in numbers.

## Set it up

1. **Set up the SSH server on the machine in front,** in the checkout. `sshd_bin` is the path of `sshd`:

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
    halves to the machine in front, and compare their fingerprints. The first line goes into
    `~/.ssh/authorized_keys` of the machine in front, and the second one into `tunnel_authorized_keys` in
    `~/.config/depositar-edge-tls/`:

    ```text
    restrict,command=".config/depositar-edge-tls/sshd-stdio" ssh-ed25519 <transport_public_key>
    restrict,port-forwarding,permitlisten="<loopback IPv4>:<forward_port>" ssh-ed25519 <forward_public_key>
    ```

3. **Write two files on the host,** in the same folder. `known_hosts` has one line for the SSH
    server of the machine in front, and one for the name `depositar-edge-tls-inner` with the new `host_key.pub`.
    `reverse.json` has the ports. `forward_port` is a free port of the machine in front, and `k3s_origin_port` is
    the port of the listener on the host:

    ```json
    {
      "ssh_target": "<user>@<front-machine>",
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

    On the machine in front, `"$sshd_bin" -T -f "$vm_ssh/sshd.conf"` must show `allowtcpforwarding remote`,
    `allowstreamlocalforwarding no`, `gatewayports no`, `maxsessions 0`, `clientaliveinterval 5` and
    `clientalivecountmax 3`.

5. **Make the settings of the machine in front.** Do [Set up the machine](machine-in-front.md#set-up-the-machine)
    up to the functions, with a new folder in `reverse_vm_dir`, and fill the list `front_machine_allow` as
    there. Docker Compose must know `!reset`, as the versions 5.5.0 and 5.6.0 do:

    ```bash
    umask 077
    export EDGE_TLS_UID="$(id -u)" EDGE_TLS_GID="$(id -g)"
    export EDGE_TLS_VM_DIR="$reverse_vm_dir" EDGE_TLS_VM_BIND EDGE_TLS_PUBLIC_PORT
    python3 scripts/depositarai.py edge-tls render-front-machine --transport ssh-reverse \
      --public-origin "$public_origin" --front-machine-bind-address "$EDGE_TLS_VM_BIND" \
      --origin-name "$origin_dns" --origin-address "$loopback_ipv4" \
      --origin-port "$forward_port" "${front_machine_allow[@]}" > "$EDGE_TLS_VM_DIR/nginx.conf" &&
    front_machine_compose config --format json |
      jq -e '.services.edge | .network_mode == "host" and (.ports // [] | length == 0)' &&
    front_machine_compose pull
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
    up the machine](machine-in-front.md#set-up-the-machine). Then start the tunnel on the host:

    ```sh
    systemctl --user enable --now depositar-edge-tls-reverse.service
    ss -ltn
    ```

    On the host, the port of the listener must be open only on the loopback address. On the machine in front, the
    same must be true for the port of the tunnel. **Stop the service at once if** one of them shows
    another address. Otherwise start the machine in front:

    ```bash
    EDGE_TLS_VM_DIR="$reverse_vm_dir" front_machine_start_closed front_machine_compose
    ```

8. [Take the maintenance page off](machine-in-front.md#take-the-maintenance-page-off), and [check
   the machine](machine-in-front.md#check-the-machine-in-front). Then stop the service for a moment.
   Visitors must see the error page of the machine in front, and the site must come back with the service.

## If the tunnel breaks

The service starts it again after five seconds. If the port on the machine in front is still in use, an old session
holds it. The machine in front closes such a session after half a minute at most. `journalctl --user -u
depositar-edge-tls-reverse.service` shows the log.

## Change between a tunnel and a direct connection

First give the listener the values for the new way. Then switch as in step 7, to the other folder
and with its own function. The tunnel must be up before the machine in front needs it.
