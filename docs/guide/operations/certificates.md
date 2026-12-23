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

A CA (certificate authority) is a key that signs the certificates of one
connection. Whoever trusts the CA accepts everything that it signed. So keep the
private keys of all CAs in a folder that only you can open, and never copy one to
the cluster or to the VM.

## See what expires

Three things look at the dates without you:

| What | When it speaks |
| --- | --- |
| [Alarms in Grafana](alarms.md#product-certificate-expires-within-30-days) | A warning 30 days before the end, and a critical alarm 7 days before. They know only the Secrets in `productHealth.secretNames` and the addresses in `productHealth.edgeTargets`. |
| Each [release](../operations.md#k3s-release-refusals) | It warns with 30 days or less left, and refuses with 14 days or less. |
| The nightly refresh | The same limits, for the certificates of the index |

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
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight \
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
another new one:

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

You need these only if the site has an [office entry](../operations.md#office-edge-tls).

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

For a trial, this script makes a whole set with its own CAs. **They end after one
day.** Never use them for a site that should keep running. `office_dns` is the host
name in `public_origin`, `origin_dns` is another name, and `edge_certs` is a new
folder outside the repository:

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
- Show the maintenance page and stop the timer of the refresh first, as for a
  [release](../operations.md#k3s-release-transaction).
- If the CA stays, only the side with the certificate changes. If the CA changes,
  first let the other side trust both CAs, then change the certificate, and then
  remove the old CA.
- Afterwards, [look at the dates again](#see-what-expires) and search through the
  entry.

### Renew the certificate of the index

If the CA is still valid for more than a year, the new certificate can come from
the same CA. Put it into the Secret of `inputs.catalogTLS`, keep
`internal_users.yml` as it is, and delete the Pod `opensearch-search-0`. Kubernetes
starts it again with the new files. Nothing else changes.

To replace the CA too:

1. Save a copy of the Secret and of the refresh's `ca` file.
2. Join the old and the new `root-ca.pem` with `index-tls bundle`. Put the result
   into the Secret as `root-ca.pem`, and into the `ca` file.
3. Restart the search API, because a running Pod keeps the old file. For
   `conversation-api`, use [the restart with Helm](../operations.md#k3s-helm-restart).
   The Deployments `conversation-api-<slot>` don't belong to Helm. Delete their
   Pods, and Kubernetes starts new ones. Check that the new Pods have both CAs.
4. Put the new `node.pem` and `node-key.pem` into the Secret, and delete the Pod
   `opensearch-search-0`. The search stops until it is ready again.
5. Put only the new `root-ca.pem` into the Secret and into the `ca` file, and restart
   the search API again.
6. Search through the entry, and
   [check the refresh without running it](../operations.md#k3s-embedding-comparison).
   Turn the timer on only if both work.

To go back while the old CA is still valid, do it in the other order: trust both
CAs, put back the old certificate, restart OpenSearch, and then trust only the old
CA. The index itself never changes.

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

[Start the VM's proxy](../operations.md#office-vm-start-gate) with the new folder,
and count the time from the stop of the old one. If `/healthz` doesn't answer with
200 through the office address after 60 seconds, go back to the old folder. That
takes another 60 seconds at most. So check before you start that the old
certificate is still valid, and that the images and settings of both sides are
ready.
