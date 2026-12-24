# Certificates

The parts of the site prove to each other who they are. For that, each one has a
certificate and its private key. A certificate ends on a fixed day. After that
day, the others refuse the connection, and the search stops.

| Certificate | Who uses it | Where it is | How long it is valid |
| --- | --- | --- | --- |
| [Index](#create-the-certificates-of-the-index) | OpenSearch. The search API and the nightly refresh check it. | `inputs.catalogTLS`, and the file `ca` in the settings of the refresh | One year. Its CA: ten years |
| [Inside the site](#create-the-certificates-inside-the-site) | The public entry and the website gateway | `inputs.entryTLS` and `inputs.gatewayTLS` | **90 days.** Its CA: five years |
| [Listener to entry](#create-the-certificates-of-the-office-entry) | The office listener and the public entry | `cutover.office.tls` and `inputs.entryTLS` | **90 days.** Its CA: five years |
| [Office VM to host](#create-the-certificates-of-the-office-entry) | The office VM and the office listener | A folder on the VM, and `cutover.office.tls` | As your CA decides |
| Browser to office VM | The browsers of the visitors check it. | A folder on the VM | As your CA decides |
| [k3s](k3s-update.md) | The parts of k3s, and `kubectl` | k3s looks after them. | One year. **k3s renews them only when it starts.** Their CAs: ten years |

A CA (certificate authority) is a key that signs the certificates of one
connection. Whoever trusts the CA accepts everything that it signed. So keep the
private keys of all CAs in a folder that only you can open, and never copy one to
the cluster or to the VM.

## See what expires

These look at the dates without you:

| What | When it speaks |
| --- | --- |
| [Alarms in Grafana](alarms.md#product-certificate-expires-within-30-days) | A warning 30 days before the end, and a critical alarm 7 days before. They know only the Secrets in `productHealth.secretNames` and the addresses in `productHealth.edgeTargets`. |
| Each [release](release.md#why-a-release-refuses-to-start) | It warns with 30 days or less left, and refuses with 14 days or less. |
| The nightly refresh | The same limits, for the certificates of the index |
| [The alarm about k3s](k3s-update.md#the-alarm) | 90 and 14 days before the end, for the certificates of k3s |

**So renew a certificate in the two weeks after the first warning.** Later, you can
neither release nor refresh.

To look yourself, use both commands. Each one reports an error when a file is
missing.

**On the office VM,** set `EDGE_TLS_VM_DIR` to the folder with the certificates in
use. It must also have `office-ca.crt`, the certificate of the CA that signed the
one for the browsers.

```sh
python3 scripts/depositarai.py edge-tls inventory-vm --vm-dir "$EDGE_TLS_VM_DIR"
```

It prints one row for each certificate, with the end in UTC and the full days
left. `status` is `warning` when 21 days or less are left. It is `error` at 7 days
or less, and when a file is missing or can't be read. The command exits with 1 if
any row is an `error`.

**In the cluster,** run this on the host. Set `release` and `namespace` to the Helm
release and the namespace of the site.

```sh
manifest=$(mktemp)
helm get manifest "$release" --namespace "$namespace" > "$manifest" &&
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.preflight \
  --release-tls "$manifest" --kubeconfig "$KUBECONFIG" --namespace "$namespace"
rm -- "$manifest"
```

It checks every certificate that the installed release uses. `findings` lists
those with 30 days or less left. `status` is `blocked` at 14 days or less, and when
a certificate is missing or can't be read.

The command on the VM also checks each private key without opening it. The key must
be in the same folder as its certificate. It must be an ordinary file that belongs
to your account, with mode `0600` or stricter. `key_code` says what is wrong:

| `key_code` | What to do |
| --- | --- |
| `ok` | Nothing. The command doesn't check that key and certificate belong together. The start of the VM's Nginx does. |
| `tls_key_missing` | Put the key of this certificate back, or renew both. |
| `tls_key_unsafe_path` | Use an ordinary file in an ordinary folder, without links. |
| `tls_key_wrong_owner` | Find out which account runs the entry, and give it the file. |
| `tls_key_unsafe_mode` | Check that it is the right file, then run `chmod 600` on it. |
| `tls_key_generation_mismatch` | The file has a second name (a hard link), so another folder shares it. Replace it with its own copy, or renew the certificate. |
| `tls_key_inventory_missing`, `tls_key_inventory_invalid`, `tls_key_unreadable` | Check the folder in `EDGE_TLS_VM_DIR` and whether your account may read it. |

If the folder has a link `current`, the command follows it to the folder
`generation-…` beside it.

## Create the certificates of the index

`NEW_CA` and `NEW_NODE` are new folders, inside a folder with mode 0700. The name
in the certificate must be the one that OpenSearch expects: set `INDEX_DNS` to
`opensearch-search` and `INDEX_LOOPBACK` to `127.0.0.1`. These are all commands for
the index. A new site needs only the first two:

```sh
python3 scripts/depositarai.py index-tls create-ca "$NEW_CA"
python3 scripts/depositarai.py index-tls issue-node "$NEW_CA" "$NEW_NODE" \
  --dns-name "$INDEX_DNS" --loopback-ip "$INDEX_LOOPBACK"
python3 scripts/depositarai.py index-tls bundle "$OLD_ROOT" "$NEW_CA/root-ca.pem" "$TRUST_BUNDLE"
python3 scripts/depositarai.py index-tls expiry "$TRUST_BUNDLE"
python3 scripts/depositarai.py index-tls expiry --secret-json "$PRIVATE_SECRET_JSON"
```

Put `root-ca.pem` from the first folder, and `node.pem` and `node-key.pem` from the
second one, into the Secret of `inputs.catalogTLS`. The nightly refresh reads a copy
of `root-ca.pem`, which belongs to its account and has mode 0600.

## Create the certificates inside the site

`create-ca` makes the CA in a new folder. `issue-native` makes all certificates in
another new one. The folder around them must have mode 0700, or the commands refuse to
write:

```sh
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls create-ca "$SITE_CA"
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls issue-native \
  "$SITE_CA" "$SITE_GENERATION"
```

| Secret | Files |
| --- | --- |
| `inputs.entryTLS` | `ca.pem`, `public-edge.pem`, `public-edge.key`, `public-entry.pem`, `public-entry.key` |
| `inputs.gatewayTLS` | `ca.pem`, `native-gateway.pem`, `native-gateway.key` |

## Create the certificates of the office entry

You need these only if the site has an [office entry](office-entry.md).

**From the listener to the entry.** Make a CA that is only for this connection:

```bash
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls create-ca "$OFFICE_HOP_CA"
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls issue-office-hop \
  "$OFFICE_HOP_CA" "$OFFICE_HOP_GENERATION"
```

| Secret | Files |
| --- | --- |
| `cutover.office.tls` | `ca.pem` under the name `office-hop-ca.pem`, `office-origin-hop.pem`, `office-origin-hop.key` |
| `inputs.entryTLS` | `ca.pem` under the name `office-hop-ca.pem`, `public-edge-hop.pem`, `public-edge-hop.key`. The files from above stay. |

**From the browser to the VM, and from the VM to the host.** These come from the CA
of your organization, or from your own. Each file name is fixed:

| File | Where | What it is |
| --- | --- | --- |
| `server.crt`, `server.key` | VM | The website's certificate for its public host name |
| `office-ca.crt` | VM | The CA of that certificate |
| `client.crt`, `client.key` | VM | With these, the VM proves who it is to the host. |
| `origin-ca.crt` | VM | The CA of the listener's certificate |
| `server.crt`, `server.key` | `cutover.office.tls` | The listener's certificate. Its name differs from the public host name. |
| `vm-ca.crt` | `cutover.office.tls` | The CA that signed the VM's `client.crt` |

The host accepts only the client certificates whose SHA-256 is in
`cutover.office.clientFingerprints`. Copy the files in a way that nobody else can
read, with mode 0700 for folders and 0600 for files.

To try the VM and its settings on a machine of your own, this script makes a whole set with
its own CAs. **They end after one day, and a release refuses them.** So you can't use them
for the site, and not for the
[check of the listener](office-entry.md#check-the-listener-without-visitors) either.
`office_dns` is the host name in `public_origin`, `origin_dns` is another name, and
`edge_certs` is a new folder outside the repository:

```sh
bash tests/support/generate-edge-tls-test-certs.sh "$edge_certs" "$office_dns" "$origin_dns"
```

The listener gets the files in `origin/`, the VM gets those in `vm/`, and the
computer that tests the entry trusts `probe/office-ca.crt`.

## Renew a certificate

These rules hold for all of them:

- Make the new files in a new folder, and keep the old ones until the new ones
  work. Make a new Secret with a new name too, so that a Helm rollback finds the
  old one. Only the Secret of the index keeps its name.
- First do [all steps before a repair](recovery.md#before-you-repair-something). If you
  use a release for the change, its own steps are enough.
- A running Pod never sees a new file, because the files are mounted one by one. So
  every part that uses a changed Secret must get a new Pod.
- If the CA stays, only the side with the certificate changes. If the CA changes,
  first let the other side trust both CAs, then change the certificate, and then
  remove the old CA.
- Afterwards, [look at the dates again](#see-what-expires) and search through the
  entry.

### Renew the certificate of the index

If the CA is still valid for more than a year, the new certificate can come from
the same CA. Put it into the Secret of `inputs.catalogTLS`, keep
`internal_users.yml` as it is, and delete the Pod `opensearch-search-0`. Kubernetes
starts it again with the new files. When it is ready,
[finish as after a repair](recovery.md#when-you-are-done). The check of the refresh in it
looks at the certificate that the index really sends. Nothing else changes.

To replace the CA too:

**The page, the lock and the timer stay as they are until the last step,** also when another
page says that you can open the site. Before and after each restart of OpenSearch, look at
its Pod. Go on only when the UID is a new one and `READY` says `True`:

```sh
kubectl --namespace "$SITE_NAMESPACE" get pod opensearch-search-0 \
  --output 'custom-columns=UID:.metadata.uid,READY:.status.conditions[?(@.type=="Ready")].status'
```

1. Save a copy of the Secret and of the refresh's `ca` file.
2. Join the old and the new `root-ca.pem` with `index-tls bundle`. Put the result
   into the Secret as `root-ca.pem`, and into the `ca` file.
3. Restart the search APIs, one after the other. For `conversation-api`, use only the
   conditions and the command of [the restart with Helm](release.md#restart-one-part), not
   its end. The Deployments `conversation-api-<slot>` don't belong to Helm. Delete their
   Pods, and wait for the new ones with `kubectl rollout status`. Check that the new Pods
   have both CAs, and that
   [the same API still gets the searches](recovery.md#see-what-is-running).
4. Put the new `node.pem` and `node-key.pem` into the Secret with one change, and delete
   the Pod `opensearch-search-0`. The search stops until the new Pod is ready. Then
   [check its certificate](install.md#check-the-certificate-and-the-administrator)
   with the new `root-ca.pem` alone.
5. Put only the new `root-ca.pem` into the Secret and into the `ca` file, and delete the Pod
   `opensearch-search-0` once more. **OpenSearch too keeps trusting the old CA until it gets
   a new Pod.** When this one is new and ready too, restart the search APIs again, as in
   step 3.
6. [Finish as after a repair](recovery.md#when-you-are-done). This lets go of the lock,
   checks the refresh and the certificate of the index, and only then opens the site.

To go back while the old CA is still valid, do it in the other order: trust both
CAs, put back the old certificate, restart OpenSearch, check it with the old CA, and then
trust only the old CA. Every change of the Secret again needs new Pods. The index itself
never changes, and the copies from step 1 stay until all is well.

### Renew the certificates inside the site

Make new certificates and new Secrets. Copy the files of the office entry from the
old `inputs.entryTLS`. Then name both Secrets in a release:

```sh
make release ARGS="$SITE --set-string inputs.entryTLS=$NEW_ENTRY_TLS,inputs.gatewayTLS=$NEW_GATEWAY_TLS"
```

The release writes the number of the new certificates into the settings of the
entry and of the gateway. Until both have restarted, the entry can refuse
searches, so keep the maintenance page on.

### Renew the certificates of the office entry

| What changes | Order |
| --- | --- |
| The website's certificate (`server.crt` on the VM) | Only the VM's proxy starts again, with the new folder. |
| The VM's client certificate | First release with the SHA-256 of the old **and** the new one in `cutover.office.clientFingerprints`. If the CA changes too, `vm-ca.crt` has both CAs. Then start the VM's proxy with the new files. When it works, release again without the old ones. |
| The listener's certificate | If its CA changes, let the VM trust both CAs in `origin-ca.crt` first. Then release with the new Secret, and remove the old CA on the VM. |
| The certificates between listener and entry | Make new ones as [above](#create-the-certificates-of-the-office-entry), and release with new Secrets for `cutover.office.tls` and `inputs.entryTLS`. |

A release that changes the listener stops the office entry for a moment, because
two listeners can't have the same port.

[Start the VM's proxy](office-entry.md#set-up-the-vm) with the new folder,
and count the time from the stop of the old one. If `/healthz` doesn't answer with
200 through the office address after 60 seconds, or if a command or the certificate
fails, [go back to the old folder](#go-back-to-the-old-folder-of-the-vm) at once. That takes
another 60 seconds at most. If the site still doesn't answer then, stop the proxy, and go on
with [Recovery](recovery.md). So check before you start that the old certificate is still
valid, and that the images and settings of both sides are ready.

#### Go back to the old folder of the VM

A folder works only with the listener and the kind of connection that it was made for:

1. If the listener has other values than before, put the old ones back with a
   [release](release.md#change-a-setting): `bindAddress`, `bindPort`, `vmCIDR`,
   `clientFingerprints` and `tls`. This takes about ten minutes, and the maintenance page
   stays on. In the order of the table above, it isn't necessary, because the listener
   accepts the old and the new side until the end.
2. Start the saved folder with its own function from
    [Set up the VM](office-entry.md#set-up-the-vm), and with the names exported as there.
    `old_compose` is `office_vm_direct_compose` for a direct connection, or
    `office_vm_compose` for a tunnel. The tunnel must be up first:

    ```bash
    EDGE_TLS_VM_DIR="$old_vm_dir" office_vm_start_with_retention "$old_compose"
    ```

3. [Search through the entry](office-entry.md#search-through-the-entry).
