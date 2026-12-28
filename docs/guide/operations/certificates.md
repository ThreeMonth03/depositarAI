# Certificates

The parts of the site prove to each other who they are with certificates. After the last day of a
certificate, the other parts refuse the connection and nobody can search, so renew each one before
it ends.

## What ends when

| Certificate | Valid for | Where it is |
| --- | --- | --- |
| [Entry and website](#renew-the-certificates-inside-the-site) | **90 days** | The Secrets `inputs.entryTLS`, `inputs.gatewayTLS` and `entry.proxy.tls` |
| [Index](#renew-the-certificate-of-the-index) | One year | The Secret `inputs.catalogTLS` |
| [Address of the site](#renew-the-certificate-of-the-address), which the browsers check | As its issuer decides | On the [machine in front of the site](machine-in-front.md) |
| [k3s](k3s-update.md) | One year | k3s looks after it, but renews it only when it starts. |

A CA (certificate authority) signs these certificates and has a certificate of its own. It is valid
for five years for the entry, and for ten years for the index and k3s. Keep the private key of a CA
in a folder that only you can open, and never put it into the cluster.

**Renew a certificate in the two weeks after the first warning.** An
[e-mail](alarms.md#product-certificate-expires-within-30-days) comes 30 days before the end, and
another one 7 days before. With 14 days or less left, a release refuses to start. For the index, the
nightly refresh refuses too. The [e-mails for k3s](k3s-update.md#the-alarm) come 90 and 14 days
before the end.

**Did `install` make your site?** Then the certificates of the entry, the website and the index are
valid for a year, and their CAs for ten years. The command replaces both long before they end, so it
is enough to [start it twice a year](update-the-site.md#renew-the-certificates). The new ones have new
names, so [write them into the settings of the monitoring](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#alarms-about-certificates-and-searches). You need the
commands on this page only for the listener and the address of the machine in front. If the nightly
refresh is on, you may also need those for [an ended
certificate](#replace-an-ended-certificate-of-the-index) or [a new CA](#replace-a-ca) of the index.

## See what expires

Run this on the host, in a checkout of the code. [Look after the
site](../operations.md#names-in-the-commands) explains the names:

```sh
manifest=$(mktemp)
helm get manifest "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" > "$manifest" &&
  PYTHONPATH=src python3 -B -m depositarai.operations.deployment.release.preflight \
    --release-tls "$manifest" --kubeconfig "$KUBECONFIG" --namespace "$SITE_NAMESPACE"
rm -- "$manifest"
```

The release checks the mounted certificates. In `findings`, look for the Secret, the file
and, when known, the date.

| Code | What to do |
| --- | --- |
| `ok` | Every checked certificate has more than 30 days left. |
| `k3s_certificate_preflight_warning`, `certificate_warning` | You have more than 14 days and at most 30. [Renew the certificate](#renew-a-certificate). |
| `k3s_certificate_preflight_blocked`, `certificate_refused` | With 14 days or less, renew before releasing. For another cause, read `findings`. |
| `secret_unavailable` | Check the Secret name and your right to read it. |
| `certificate_input_invalid` | Check the certificate in the named file or CA bundle. |
| `certificate_chain_unavailable` | Check the connection to the index and the chain it sends. |
| `k3s_tls_mounts_missing`, `k3s_tls_release_input_invalid` | Check the namespace, the manifest and the certificate mounts. |
| `k3s_release_refresh_slot_mismatch` | [Check which slot serves the searches](recovery.md#see-what-is-running). |

For the address of the site, set `site_host` to its host name, and use a computer that can open it:

```sh
echo | openssl s_client -connect "$site_host:443" -servername "$site_host" 2>/dev/null |
  openssl x509 -noout -enddate
```

## Renew a certificate

Keep the old files and Secrets until the new ones work, because they are your way back.

### Renew the certificates inside the site

This renews everything that is valid for 90 days with one release. `SITE_CA` and `OFFICE_HOP_CA` are
the folders of the two CAs, and `NEW_FILES` is an empty folder with mode 0700.

1. Make the new certificates. These commands print nothing if they work. They stop if the CA would
    end before the new certificates, so then [replace the CA](#replace-a-ca) first.

    ```sh
    PYTHONPATH=src python3 -m depositarai.operations.deployment.tls \
      issue-native "$SITE_CA" "$NEW_FILES/site"
    PYTHONPATH=src python3 -m depositarai.operations.deployment.tls \
      issue-front-machine-hop "$OFFICE_HOP_CA" "$NEW_FILES/hop"
    ```

2. See which Secrets the site uses now. Put the names into `OLD_ENTRY`, `OLD_GATEWAY` and
    `OLD_OFFICE`, and choose three new names, `NEW_ENTRY`, `NEW_GATEWAY` and `NEW_OFFICE`:

    ```sh
    helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
      jq '.inputs.entryTLS, .inputs.gatewayTLS, .entry.proxy.tls'
    ```

3. Make the new Secrets. Each one is a copy of the old one with the new files in it, so everything
    else in it stays. For each Secret, you should see `created`:

    ```bash
    new_secret() {
      local old=$1 new=$2
      shift 2
      kubectl create secret generic "$new" "${@/#/--from-file=}" --dry-run=client --output json |
        jq --slurpfile old <(kubectl -n "$SITE_NAMESPACE" get secret "$old" --output json) \
          '.data = ($old[0].data // error("no old Secret")) + .data' |
        kubectl -n "$SITE_NAMESPACE" create --filename -
    }
    cd "$NEW_FILES"
    new_secret "$OLD_ENTRY" "$NEW_ENTRY" site/ca.pem site/public-{edge,entry}.{pem,key} \
      office-hop-ca.pem=hop/ca.pem hop/public-edge-hop.{pem,key}
    new_secret "$OLD_GATEWAY" "$NEW_GATEWAY" site/ca.pem site/native-gateway.{pem,key}
    new_secret "$OLD_OFFICE" "$NEW_OFFICE" \
      office-hop-ca.pem=hop/ca.pem hop/office-origin-hop.{pem,key}
    ```

4. Do [a release](release.md#the-steps), with these names in both commands with `make release`.
    Leave the maintenance page on until it has ended, because the parts refuse each other while they
    restart:

    ```sh
    make release ARGS="$SITE --set-string \
      inputs.entryTLS=$NEW_ENTRY,inputs.gatewayTLS=$NEW_GATEWAY,entry.proxy.tls=$NEW_OFFICE"
    ```

5. [See what expires](#see-what-expires) again. The new Secrets must not be in the list.
6. [Write the new names into the settings of the monitoring](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md#alarms-about-certificates-and-searches).
   The e-mails come only for the Secrets that are named there.

If the release fails, the site goes back to the old Secrets by itself. If you see a problem later,
do step 4 again with the old names.

### Renew the certificate of the index

The search stops for some minutes. `INDEX_CA` is the folder of the CA, and `NEW_NODE` is a new
folder inside one with mode 0700. `INDEX_TLS` is the name in `inputs.catalogTLS`. This Secret keeps
its name.

1. Do [all steps before a repair](recovery.md#before-you-repair-something).
2. Make the new certificate, and save the old Secret beside it:

    ```sh
    python3 scripts/depositarai.py index-tls issue-node "$INDEX_CA" "$NEW_NODE" \
      --dns-name opensearch-search --loopback-ip 127.0.0.1
    kubectl -n "$SITE_NAMESPACE" get secret "$INDEX_TLS" --output json > "$NEW_NODE/before.json"
    ```

3. Put the new files into the Secret. The other files in it stay:

    ```sh
    kubectl create secret generic "$INDEX_TLS" --from-file="$NEW_NODE/node.pem" \
      --from-file="$NEW_NODE/node-key.pem" --dry-run=client --output json |
      kubectl -n "$SITE_NAMESPACE" patch secret "$INDEX_TLS" --patch-file /dev/stdin
    ```

4. Start OpenSearch again, because a running Pod never reads a new file. Wait until the second
    command says that it is ready:

    ```sh
    kubectl -n "$SITE_NAMESPACE" delete pod opensearch-search-0
    kubectl -n "$SITE_NAMESPACE" rollout status statefulset/opensearch-search --timeout=10m
    ```

5. [Finish as after a repair](recovery.md#when-you-are-done). The check of the refresh in it also
   looks at the certificate that the index really sends.

To go back, put the saved Secret in place, and repeat step 4:

```sh
jq '{data}' "$NEW_NODE/before.json" |
  kubectl -n "$SITE_NAMESPACE" patch secret "$INDEX_TLS" --patch-file /dev/stdin
```

### Replace an ended certificate of the index

You need this only if the nightly refresh is on, and [`install`](install.md) says that `the
certificate of the index has ended`. Without the refresh, `install` replaces it by itself.

1. Do [all steps before a repair](recovery.md#before-you-repair-something), and [set the
   names](install.md#set-the-names).
2. Put a new certificate into the Secret. `install` makes Secrets that can't change, so this deletes
   the old one, and makes it again under the same name. Kubernetes remembers the old one until it
   starts again. Then each part gets a new Pod:

    ```sh
    cd ~/depositarAI &&
    new_node=$(mktemp -d)/node &&
    python3 scripts/depositarai.py index-tls issue-node "$REFRESH_ROOT/private/index-ca" \
      "$new_node" --dns-name opensearch-search --loopback-ip 127.0.0.1 &&
    index_tls=$(helm get values "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" --output json |
      jq --exit-status --raw-output .inputs.catalogTLS) &&
    kubectl --namespace "$SITE_NAMESPACE" get secret "$index_tls" --output json \
      > "$new_node/before.json" &&
    jq --rawfile ca "$REFRESH_ROOT/private/index-ca/root-ca.pem" \
      --rawfile node "$new_node/node.pem" --rawfile key "$new_node/node-key.pem" \
      'del(.metadata.uid, .metadata.resourceVersion) | .data += ({"root-ca.pem": $ca,
        "node.pem": $node, "node-key.pem": $key} | map_values(@base64))' \
      "$new_node/before.json" > "$new_node/after.json" &&
    kubectl replace --force --filename "$new_node/after.json" &&
    sudo systemctl restart k3s &&
    kubectl --namespace "$SITE_NAMESPACE" delete pod --all &&
    kubectl --namespace "$SITE_NAMESPACE" rollout status statefulset/opensearch-search \
      --timeout=10m
    ```

    If `kubectl replace` fails, look whether the Secret is still there. If it is gone, `kubectl create
    --filename "$new_node/after.json"` makes it. Then go on with the command after it.

3. Let go of the [lock of the refresh](recovery.md#hold-the-lock), and start
   [`install`](install.md#start-the-installation) again. Then [finish as after a
   repair](recovery.md#when-you-are-done), and delete the folder in `new_node`, because it has the
   private key.

### Renew the certificate of the address

This one isn't in the cluster, but on the machine in front. Whoever looks after that machine asks
the issuer for a new one, and starts the proxy again with it. [Renew the
certificates](machine-in-front.md#renew-the-certificates) has the steps.

### Replace a CA

You need this when a CA itself ends, or when somebody else may have its private key. Leave the
maintenance page on from the first step to the last one, because all parts must first trust both
CAs:

1. Make a new CA [as for a new site](#make-the-first-certificates), and join the certificates of the
   old and the new one in one file. For the index, `index-tls bundle` does this.
2. Put the joined file in the place of the old CA, and give all parts that read it a new Pod.
3. Renew the certificates with the new CA, as above.
4. Put the new CA alone in the same place, and give the same parts a new Pod once more. Until then,
   they still trust the old one.

If `install` made your site, it replaces the CAs by itself, two years before they end.

For the index, this is `root-ca.pem` in the Secret, and the file `ca` in the settings of the nightly
refresh. OpenSearch and all search APIs read it. `conversation-api` gets a new Pod by [a restart
with Helm](release-by-hand.md#restart-one-part). For `conversation-api-<slot>`, delete the Pods.

## Make the first certificates

[`install`](install.md) makes these, and keeps them in the folder `private` of the site. Make them
yourself only if you don't use it. The folder around the new ones must have mode 0700.

### Create the certificates of the index

```sh
python3 scripts/depositarai.py index-tls create-ca "$INDEX_CA"
python3 scripts/depositarai.py index-tls issue-node "$INDEX_CA" "$NEW_NODE" \
  --dns-name opensearch-search --loopback-ip 127.0.0.1
```

Put `root-ca.pem` from the first folder, and `node.pem` and `node-key.pem` from the second one, into
the Secret of `inputs.catalogTLS`. The nightly refresh reads a copy of `root-ca.pem` that belongs to
its account and has mode 0600.

### Create the certificates inside the site

```sh
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls create-ca "$SITE_CA"
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls \
  issue-native "$SITE_CA" "$NEW_FILES/site"
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls create-ca "$OFFICE_HOP_CA"
PYTHONPATH=src python3 -m depositarai.operations.deployment.tls \
  issue-front-machine-hop "$OFFICE_HOP_CA" "$NEW_FILES/hop"
```

| Secret | Files from `site` | Files from `hop` |
| --- | --- | --- |
| `inputs.entryTLS` | `ca.pem`, and `.pem` and `.key` of `public-edge` and `public-entry` | `ca.pem` under the name `office-hop-ca.pem`, `public-edge-hop.pem`, `public-edge-hop.key` |
| `inputs.gatewayTLS` | `ca.pem`, `native-gateway.pem`, `native-gateway.key` | |
| `entry.proxy.tls` | | `ca.pem` under the name `office-hop-ca.pem`, `office-origin-hop.pem`, `office-origin-hop.key` |

Nobody makes the Secret of `entry.proxy.tls` for you. After `install`, its files from `hop` are in
`private/hop`. It also needs [files for the machine in
front](machine-in-front.md#make-the-certificates), and that page has the command.
