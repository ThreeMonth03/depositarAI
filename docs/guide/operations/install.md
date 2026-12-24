# Install the site

This page goes from an empty host to the first search. The whole site is one Helm
release on a k3s cluster with a single node. See
[what the product needs](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#what-the-whole-product-needs)
for the hardware.

Plan about four days. For most of that time the machine works alone. First it turns the
description of every dataset into vectors on the CPU. Later you wait two days to see that old
logs are really deleted, and only then the first visitor may come in.

1. [Prepare the host](#prepare-the-host), with root access
2. [Get the tools](#get-the-tools)
3. [Create the volumes](#create-the-volumes)
4. [Write the settings and secrets](#write-the-settings-and-secrets)
5. [Build the catalog](#build-the-catalog)
6. [Start the site](#start-the-site)
7. [Turn on what runs by itself](#turn-on-what-runs-by-itself)

If the site should search another CKAN site than depositar, first read
[Use another CKAN site](another-ckan-site.md). Such a site can't renew its catalog by
itself yet.

Use the same commit of `main` for all steps, in a checkout without local changes.
Write down that commit, the names of the volumes and Secrets, and where the
values file is. You need them for every [recovery](recovery.md#the-site-record).

Set these names in every shell that you use. `kubectl` and `helm` don't work without the
first one. k3s writes such a file to `/etc/rancher/k3s/k3s.yaml`, and only root can read
it:

```sh
export KUBECONFIG=         # an administrator's kubeconfig
export K3S_IMAGE_STORE=    # a folder on the disk with the images of k3s
HELM_RELEASE=shadow
SITE_NAMESPACE=depositarai-shadow
STAGING_NAMESPACE=$SITE_NAMESPACE
SITE_VALUES=               # your file with the settings
site_account=              # the account of the site, see below
```

## Prepare the host

**k3s.** Install k3s `v1.36.7+k3s1` with one node, and turn two of its parts off
in its settings: `disable: [servicelb, local-storage]`. The site uses only volumes
that you create yourself. If the cluster already exists, list its volumes first
and check that none of them needs the local-path provisioner. Then remove that
provisioner, its ClusterRole and the StorageClass `local-path`.

**Namespaces and node labels.** Create the namespaces `depositarai-shadow` for the site
and `depositarai-gpu-plugin` for the part that hands out the GPUs. The chart accepts no
other name for the first one. Give the node the label `depositarai-data` with a value of
your choice, and write the same value into `placement.dataNodeLabel` later.

**The account of the site.** Take an ordinary account of the host. The Pods run with its
UID and GID, so write these into `identity.uid` and `identity.gid` later. The volumes
belong to it, and it runs the [nightly refresh](nightly-refresh.md). Let its timers run
without a login:

```sh
loginctl enable-linger "$site_account"
```

<a id="refresh-status-folder"></a>

**Folder for the result of the refresh.** Everybody may read it, because it holds only a
status and two times:

```sh
install -d -m 0755 -o "$site_account" /var/lib/depositarai-refresh-status
```

**Logs.** Add `container-log-max-size=10Mi` and `container-log-max-files=3` to
`kubelet-arg` in the settings of k3s, and restart it. The node must be Ready
again, and the kubelet's `configz` must show `containerLogMaxSize=10Mi` and
`containerLogMaxFiles=3`. Try it once: let a Pod in a namespace for tests write more than
30 MiB, and look into `/var/log/pods`. There may be three files at most. Then delete the
Pod, and install `depositarai-k3s-expiry.service` and its
timer from `deploy/systemd` as system units. They delete rotated log files after
a day.

**GPUs.** Install the NVIDIA driver and the NVIDIA container runtime. Then prepare what
the plug-in needs. It hands the cards out to the Pods:

- the UUIDs of the four cards, separated by commas, under the key `uuid` in the
  ConfigMap `depositarai-gpu-handoff` of the namespace `depositarai-gpu-plugin`
- the node labels `depositarai-gpu-handoff=approved` and
  `depositarai-gpu-product=approved`
- its own image on the node, because it never downloads it

If others use the machine too, check that no program holds the cards.
`nvidia-smi` shows only programs that compute, so also look for open files with
`lsof` or `fuser` on the `/dev/nvidia*` devices, as root. **Stop if** one card is in use, or
if you can't see the programs of all users.

Then apply the four files in
[`deploy/k3s/gpu/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy/k3s/gpu):
the rule about which Pods may use a GPU, the RuntimeClass, the network rule, and
the plug-in.

**Network.** Only the machine with the [office entry](office-entry.md)
may reach the port of the site. The namespaces of the site and of the monitoring
allow no connections to the outside. They can only ask the DNS server of the
cluster, which passes questions on. That is why `kube-system` may reach the
outside. Check that the rules work: a Pod in the namespace of the site must not
reach an outside address.

## Get the tools

You need git, jq, `kubectl`, and a Python 3.13 with the packages of this
repository. [Set up the Python checkout](../development.md#set-up-the-python-checkout)
explains the last one. In the examples, `python3` is the Python of that
environment.

Install Helm and the GitHub CLI in the versions that the commit pins:

```sh
RELEASE_TOOLS=    # the absolute path of a directory for the tools
bash scripts/operations/k3s-release-tools.sh "$RELEASE_TOOLS"
export PATH="$RELEASE_TOOLS/tools/bin:$PATH"
```

Keep the checkout, the Python environment, the SSH keys and all secrets on a disk
of the host. If they are on network storage, everybody who controls that storage
also controls the site.

## Create the volumes

| Claim | What is in it | Size |
| --- | --- | ---: |
| `inputs.modelCache` | The [model files](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/MODEL_STORAGE_AND_RECOVERY.md#obtain-models), in the folders `api`, `embedding` and `reranker` | 64 GiB at most |
| `inputs.catalogBundle` | The sealed files of the catalog | small |
| `inputs.catalogDictionary` | The word lists of the search engine | small |
| `data-index-opensearch-search-0` | The search index | 32 GiB |
| `data-sessions-session-redis-0` | Running searches | 512 MiB |
| `data-quota-quota-redis-0` | Quotas and challenges | 512 MiB |
| The cache of the refresh | Catalogs of the last nights. See [Nightly refresh](nightly-refresh.md). | – |
| `catalogStaging.sourceClaim` | The code that builds the catalog. Only for [that step](#build-the-catalog). | small |
| `catalogStaging.workClaim` | Vectors that are ready, so that a stopped build can go on. Only for that step. | 2 GiB |

[`deploy/k3s/shadow-volume.yaml.in`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/k3s/shadow-volume.yaml.in)
is the template of one claim and its volume. Fill in the name of the claim
(`SHADOW_CLAIM`), its size (`SHADOW_CAPACITY`), a new name for the volume
(`SHADOW_PV`), a folder that exists (`SHADOW_PATH`) and the name of the node
(`SHADOW_NODE_HOSTNAME`). If the release is in another namespace, change both
`namespace` fields.

A volume of this kind belongs to one claim and one node, has no storage class,
and stays when somebody deletes the claim. So set `storage.className` to an empty
text in the values. Kubernetes doesn't check the size of a
folder. So check the free space, the free inodes and the quota of the disk
yourself, and never use a folder inside that of another volume.

The Pods run with the UID of the account of the site. So every folder of a volume, and
everything that you copy into it, must belong to this account:

```sh
sudo chown -R "$site_account:" "$volume_folder"
```

The Job that builds the catalog refuses its work folder if others can open it. Set `WORK_DIR`
to the folder of the volume `catalogStaging.workClaim`:

```sh
sudo chmod 0700 "$WORK_DIR"
```

The Redis of the running searches (`session-redis`) doesn't start on an empty folder. So
create its first files once, as the account of the site. Set
`SESSION_DIR` to the folder of the volume `data-sessions-session-redis-0`:

```bash
(
  set -eu
  umask 077
  test -z "$(ls -A "$SESSION_DIR")"
  mkdir "$SESSION_DIR/appendonlydir"
  cd "$SESSION_DIR/appendonlydir"
  : > appendonly.aof.1.incr.aof
  echo 'file appendonly.aof.1.incr.aof seq 1 type i' > appendonly.aof.manifest
)
```

**Do this only for a new volume.** If `session-redis` stops again and again on a running
site, with exit code 1 and nothing in its log, it probably has the wrong volume. Look for
the right one. With new files it would start, but all running searches would be lost.

On a machine that you share with others,
[check that nobody uses the disk or the cards](#check-a-shared-host) before you
copy the models.

## Write the settings and secrets

The settings are Helm values. Copy
[`deploy/k3s/chart/values.yaml`](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/k3s/chart/values.yaml)
to a private file and fill it in. The
[reference](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/REFERENCE.md#settings)
explains each value. Set `prepared: true` when everything is there. The file names
Secrets and ConfigMaps, and never contains a secret itself:

| Value | Kind | What to put in it |
| --- | --- | --- |
| `inputs.catalogTLS` | Secret | The [certificates of the index](certificates.md#create-the-certificates-of-the-index) and `internal_users.yml`. See [Fill in the settings of OpenSearch](#fill-in-the-settings-of-opensearch). |
| `inputs.catalogSettings` | ConfigMap | `opensearch.yml`, `roles.yml` and `roles_mapping.yml` from `deploy/config/opensearch` |
| `catalogStaging.credentials` | Secret | `opensearch_admin_password`. Only for building the catalog. |
| `inputs.queryBinding`, `inputs.queryCredentials` | ConfigMap, Secret | You create them [after the build](#create-the-read-only-user). |
| `inputs.sessionsCredentials` | Secret | `session_redis_password` |
| `inputs.entryCredentials` | Secret | `edge-key`, `redis-password`, `guest-session-secret` and `antibot-signing-key` |
| `inputs.antibotStore` | Secret | `antibot-redis-password`. The first release reads it and then writes its own Secret. |
| `inputs.entryTLS`, `inputs.gatewayTLS` | Secret | The [certificates inside the site](certificates.md#create-the-certificates-inside-the-site) |
| `cutover.office.tls` | Secret | The [certificates of the office listener](certificates.md#create-the-certificates-of-the-office-entry) |
| `inputs.entryMode` | ConfigMap | The key `open` with the text `normal`. It [opens and closes the entry](alarms.md#close-or-limit-the-entry). |
| `inputs.eligibility` | ConfigMap | The [list of withdrawn datasets](nightly-refresh.md#withdraw-a-dataset) |
| `inputs.notice` | ConfigMap | Empty. The [notice to visitors](office-entry.md#show-a-notice) goes here. |
| `entryPolicy` | – | The [quotas](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PUBLIC_ACCESS.md) |

Every password and key is 64 random characters from `0` to `9` and `a` to `f`,
without a line break. Make a new one for each, and don't put it in a command, a
log or Git. The settings of the entry, of the website gateway and of both Redis
stores are missing here on purpose:
[the release writes them](release.md#change-a-setting). It does so only for a site with an
office entry, and this page builds no other kind.

Set `route.enabled` to `false`. Of `images`, fill in only `office-origin`. The release looks
up all others.

Three values name users of Kubernetes: `refresh.capacityReader`, `eligibility.writer` and
`notice.writer`. All three are the user of the
[nightly refresh](nightly-refresh.md#turn-it-on-for-the-first-time). Fill them in now, so that
you don't need another release for them.

### Create the API key

The website and the search API share one key. If the site has one already, use it.
Otherwise use a folder that only you can open, and set `API_KEY_FILE` to a new
name in it. The command writes the key to a temporary file and checks it. Then it
gives it the final name, but only if nothing has that name yet.

```bash
(
  set -euo pipefail
  new_key=$(mktemp "$API_KEY_FILE.new.XXXXXX")
  trap 'rm -f -- "$new_key"' EXIT
  openssl rand -hex -out "$new_key" 32
  PYTHONPATH=src python3 -B -c 'import pathlib, sys; from depositarai.secrets import read_secret
read_secret(pathlib.Path(sys.argv[1]))' "$new_key"
  ln -T -- "$new_key" "$API_KEY_FILE"
)
```

If the command was cut off, delete any leftover `.new.` file. Then run it again if
`API_KEY_FILE` doesn't exist. Keep the file, because releases and the nightly
refresh read the same key.

### Look at the result without a cluster

This prints what Helm would create, and changes nothing. Try it with the values
of the tests, and then with your own file:

```sh
helm template shadow deploy/k3s/chart --namespace depositarai-shadow \
  --kube-version 1.36.0 --values tests/deployment/k3s/values.yaml \
  --set route.enabled=false
```

## Build the catalog

The catalog is a copy of the metadata of all public datasets, and a search index
with their vectors. A Job in the cluster builds the index. It computes all vectors
on the CPU, so it doesn't need the GPUs. No site may run in the namespace yet: the Job
refuses to start if the Service `conversation-api` exists.

### Copy the metadata

This downloads the metadata, seals it, and writes down the numbers that the Job
checks later. You need three empty folders that you can write to, with mode 0700:

- `STAGING_SOURCE_DIR` for the code. It is the folder of the volume
  `catalogStaging.sourceClaim`, and it belongs to you until the next step.
- `BOOTSTRAP_CACHE` for the download
- `BOOTSTRAP_RECORD` for the results

Set `BOOTSTRAP_EMBEDDING_MANIFEST` to `identity.embeddingManifest` from your
values file.

```bash
set +x
set -euo pipefail
umask 077
rev=$(git rev-parse HEAD)
test -z "$(git status --porcelain)"
git archive --output="$STAGING_SOURCE_DIR/.source.tar" "$rev"
tar -xf "$STAGING_SOURCE_DIR/.source.tar" -C "$STAGING_SOURCE_DIR"
archive=$(sha256sum "$STAGING_SOURCE_DIR/.source.tar" | cut -d' ' -f1)
PYTHONPATH=src python3.13 -B - "$BOOTSTRAP_CACHE" "$rev" "$archive" "$BOOTSTRAP_EMBEDDING_MANIFEST" \
  > "$BOOTSTRAP_RECORD/source.json" <<'PY'
import json
from pathlib import Path
import sys

from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.embedding import CATALOG_MANIFEST
from depositarai.operations.catalog.chunks import embedding_identity, split
from depositarai.operations.metadata_sync.storage import CatalogTarget
from depositarai.operations.metadata_sync.sync import sync

cache, revision, archive, model_digest = sys.argv[1:]
target = CatalogTarget(
    Path(cache), RECIPE_VERSION, embedding_identity({CATALOG_MANIFEST: model_digest})
)
report = sync(target, force=True, retry_source=True)
bundle = CatalogBundle.load(
    Path(report["bundle_path"]), expected_manifest_sha256=report["manifest_sha256"]
)
print(json.dumps({
    "bundle_path": report["bundle_path"],
    "values": {
        "identity": {"bundle": bundle.bundle_id, "manifest": bundle.manifest_sha256},
        "catalogStaging": {
            "sourceRevision": revision, "sourceArchiveSHA256": archive,
            "documentCount": len(bundle.documents),
            "vectorChunkCount": sum(len(split(row["content"])) for row in bundle.documents),
            "knownID": bundle.documents[0]["dataset_id"],
        },
    },
}))
PY
jq '.values' "$BOOTSTRAP_RECORD/source.json" > "$BOOTSTRAP_RECORD/catalog-values.json"
```

`catalog-values.json` has the values for the next steps. The Job can read neither the code
nor the catalog yet, because only you can. So copy the catalog to the volume of
`inputs.catalogBundle`, whose folder is `BUNDLE_DIR`, and give both to the account of the
site:

```sh
sudo cp -a -- "$(jq -r .bundle_path "$BOOTSTRAP_RECORD/source.json")/." "$BUNDLE_DIR/"
sudo chown -R "$site_account:" "$STAGING_SOURCE_DIR" "$BUNDLE_DIR"
```

### Fill in the settings of OpenSearch

1. Make a password for the administrator, like the others above. Write its BCrypt
   hash, with cost 12, in place of `__ADMIN_HASH__` in `internal_users.yml.in`. The
   result is `internal_users.yml` in the Secret `inputs.catalogTLS`.
2. Copy everything in `deploy/config/opensearch/dictionary` to the volume
   `inputs.catalogDictionary`.
3. Set `DICTIONARY_DIR` to the folder of that volume, `STAGING_NAMESPACE` to the
   namespace, and `SETTINGS_CONFIGMAP` and `TLS_SECRET` to the names in
   `inputs.catalogSettings` and `inputs.catalogTLS`. Then compare everything with
   the checkout:

   ```bash
   (
     set -euo pipefail
     templates=$PWD/deploy/config/opensearch
     (cd "$DICTIONARY_DIR" &&
       sha256sum --strict --check "$templates/dictionary/SHA256SUMS")
     for file in opensearch.yml roles.yml roles_mapping.yml; do
       kubectl -n "$STAGING_NAMESPACE" get configmap "$SETTINGS_CONFIGMAP" -o json |
         jq -j --arg file "$file" '.data[$file]' | cmp - "$templates/$file"
     done
     kubectl -n "$STAGING_NAMESPACE" get secret "$TLS_SECRET" -o json |
       jq -j '.data["internal_users.yml"] | @base64d' |
       sed -E -e 's|__ADMIN_HASH__|not set|' \
         -e 's|^  hash: "\$2[aby]\$12\$[./A-Za-z0-9]{53}"$|  hash: "__ADMIN_HASH__"|' |
       cmp - "$templates/internal_users.yml.in"
     echo "All files match."
   )
   ```

Go on only if the last line is `All files match.` The one line that may differ is
`hash` in `internal_users.yml`. A wrong word list may cause no error later, but it
changes how text is split into words.

### Install the Job

Look up the images of your commit. The command checks that `main` signed them:

```sh
PYTHONPATH=src python3 -B -m depositarai.operations.image_registry > "$BOOTSTRAP_RECORD/images.json"
```

This installs only OpenSearch and the Job, and the Job doesn't start yet. The settings at
the end come last, so that your values can't change them:

```sh
staging() {
  helm "$1" "$HELM_RELEASE" deploy/k3s/chart --namespace "$SITE_NAMESPACE" \
    -f deploy/k3s/values-shadow-cpu.yaml -f "$SITE_VALUES" \
    -f "$BOOTSTRAP_RECORD/catalog-values.json" -f "$BOOTSTRAP_RECORD/images.json" \
    --set catalogStaging.enabled=true,route.enabled=false,storage.index=32Gi \
    --set catalogStaging.wallSeconds=36000,catalogStaging.suspend="$2"
}
staging install true
```

`wallSeconds` is how long one run may take. Ten hours is the most. With three CPU cores
the build does about 1,700 vectors in an hour, so a full catalog needs more than one run.
`allowRoutedBootstrap` and `useLiveEmbedding` stay `false`. They are for
[practising next to a live site](recovery.md#practise-a-rebuild).

Save the settings of the Job. You need them to accept its result, and later for the
[nightly refresh](nightly-refresh.md#turn-it-on-for-the-first-time):

```sh
settings=$(kubectl -n "$STAGING_NAMESPACE" get job/catalog-staging -o json |
  jq -er '.spec.template.spec.volumes[] | select(.name=="settings").configMap.name')
kubectl -n "$STAGING_NAMESPACE" get "configmap/$settings" -o json |
  jq -er '.data["inputs.json"]' > "$BOOTSTRAP_RECORD/inputs.json"
```

### Check the certificate and the administrator

In one terminal, open a way to OpenSearch:

```sh
kubectl -n "$STAGING_NAMESPACE" port-forward --address 127.0.0.1 service/opensearch-search 19200:9200
```

In another one, set `STAGING_SECRET` to the name in `catalogStaging.credentials`
and `SHADOW_CA_FILE` to the `root-ca.pem` that the Job uses:

```bash
(
  set +x
  set -euo pipefail
  password=$(kubectl -n "$STAGING_NAMESPACE" get secret "$STAGING_SECRET" \
    -o go-template='{{index .data "opensearch_admin_password"}}' | base64 --decode)
  [[ "$password" =~ ^[a-f0-9]{64}$ ]]
  auth_host=opensearch-search
  auth_address="$auth_host:9200:127.0.0.1:19200"
  auth_url="https://$auth_host:9200/_plugins/_security/authinfo"
  printf 'machine %s login admin password %s\n' "$auth_host" "$password" | \
    curl --disable --fail --silent --show-error --max-time 10 --max-filesize 1048576 \
    --noproxy '*' --proto '=https' --cacert "$SHADOW_CA_FILE" --netrc-file /dev/stdin \
    --connect-to "$auth_address" --url "$auth_url" \
    | jq -e '.user_name == "admin" and (.roles | index("all_access") != null)' >/dev/null
) && echo "The administrator can log in."
```

### Start the Job

**Stop if** one of these is true:

- The Pod `opensearch-search-0` isn't ready.
- `kubectl -n "$STAGING_NAMESPACE" get pvc` shows a claim that isn't `Bound`, or one that is
  bound to a volume that isn't meant for it.
- The last check didn't print `The administrator can log in.` It is silent when it fails.

Otherwise end the first command, and start the Job:

```sh
staging upgrade false
```

When the Job has ended, save its result, and compare it with the settings:

```sh
kubectl -n "$STAGING_NAMESPACE" logs job/catalog-staging -c catalog-staging \
  > "$BOOTSTRAP_RECORD/stage.json"
jq -e --slurpfile expected "$BOOTSTRAP_RECORD/inputs.json" '
  .status == "vectors-complete" and .known_id_hit and .write_block and
  .manifest_sha256 == $expected[0].manifest_sha256 and
  .document_count == $expected[0].document_count and
  .computed_documents == .document_count and .reused_documents == 0 and
  .vector_chunk_count == $expected[0].vector_chunk_count
' "$BOOTSTRAP_RECORD/stage.json"
```

**Go on only if this prints `true`.** Then every dataset is in the index, all vectors were
computed, and nobody can write to the index any more.

If it prints `false`, or if the Job stopped earlier, keep the volumes. The finished vectors
are on them. Delete the Job, wait until its Pod is gone, and run
`staging upgrade true`. Check the certificate and the administrator again, and start the
Job. It goes on where it stopped.

### Create the read-only user

The search API may only read this one index. This step creates its user and
password, and checks that the user can search the index but can't write, can't
read another index and can't use the administrator's functions.

| Name | Value |
| --- | --- |
| `STAGE_RESULT` | The file with the result of the Job, `stage.json` |
| `STAGE_OS_UID` | The UID of the Pod `opensearch-search-0` |
| `KNOWN_ID` | `knownID` from `catalog-values.json` |
| `SEALED_BUNDLE` | The folder `bundle_path` |
| `SHADOW_CA_FILE` | `root-ca.pem` of the index |
| `SHADOW_ADMIN_FILE` | A file with the administrator's password |
| `API_KEY_FILE` | The [API key](#create-the-api-key) |
| `QUERY_ROOT` | The absolute path of a folder for the results. Use the same one if you run the step again. |
| `QUERY_BINDING_CM`, `QUERY_CREDENTIALS_SECRET` | New names for the two objects |

Run it on the node, while no Job and nobody else writes to the index:

```bash
set +x
set -euo pipefail
umask 077
ns=depositarai-shadow
peer=$(kubectl -n "$ns" get pod opensearch-search-0 -o json |
  jq -er --arg uid "$STAGE_OS_UID" '
    select(.metadata.uid == $uid and .metadata.deletionTimestamp == null
           and .status.phase == "Running") | .status.podIP')
mkdir -p -m 0700 "$QUERY_ROOT"
PYTHONPATH=src flock -n "$QUERY_ROOT/provision.lock" python3 -B - "$peer" "$STAGE_RESULT" \
  "$SEALED_BUNDLE" "$SHADOW_CA_FILE" "$SHADOW_ADMIN_FILE" "$QUERY_ROOT" \
  "$KNOWN_ID" "$API_KEY_FILE" <<'PY' | tee "$QUERY_ROOT/access-proof.json"
import json
from pathlib import Path
import sys

from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.operations.catalog import access, projection
from depositarai.operations.catalog.transport import OpenSearchClient
from depositarai.secrets import read_secret

peer, receipt, directory, ca, admin, root, known_id, api_key = sys.argv[1:]
read_secret(Path(api_key))
stage = json.loads(Path(receipt).read_text())
bundle = CatalogBundle.load(
    Path(directory), expected_manifest_sha256=stage["manifest_sha256"]
)
index = catalog_index(bundle.bundle_id)
if not (
    stage["status"] == "vectors-complete"
    and stage["index"] == index
    and stage["bundle_id"] == bundle.bundle_id
    and stage["document_count"] == len(bundle.documents)
    and stage["write_block"] is True
    and stage["known_id_hit"] is True
):
    raise SystemExit("staging receipt mismatch")

client = OpenSearchClient(peer, Path(ca).read_bytes(), read_secret(Path(admin)))
proof = access.provision_access(client, bundle, index, Path(root))
status, result = client.request(
    "POST", f"/{index}/_search",
    {"size": 1, "_source": False, "query": {"ids": {"values": [known_id]}}},
    username=access.USER,
    password=read_secret(Path(root) / access.SECRET_NAME),
)
if status != 200:
    raise SystemExit("known-ID query failed")
projection.require_complete_shards(result)
[hit] = result["hits"]["hits"]
if result["timed_out"] or (hit["_index"], hit["_id"]) != (index, known_id):
    raise SystemExit("known-ID query mismatch")
print(json.dumps(dict(proof, known_id_hit=True)))
PY

kubectl -n "$ns" create configmap "$QUERY_BINDING_CM" \
  --from-file=binding.json="$QUERY_ROOT/binding.json"
kubectl -n "$ns" create secret generic "$QUERY_CREDENTIALS_SECRET" \
  --from-file=api_key="$API_KEY_FILE" \
  --from-file=index_query_password="$QUERY_ROOT/index-query-password"
```

Write the two names into `inputs.queryBinding` and `inputs.queryCredentials`. If
the step was cut off, keep `QUERY_ROOT` and run the step again before you create
the two objects.

## Start the site

1. In your values file, set `catalogStaging.enabled` to `false`. Only the build needed
   it. Copy `identity.bundle` and `identity.manifest` from `catalog-values.json`. Turn on
   `cutover.enabled`, `cutover.gpuEnabled` and `cutover.redisEnabled`, and set
   `cutover.refreshSlot=seed`, `cutover.publicOrigin` and `cutover.nodeName`. Keep
   the claim of the index.
2. [Prepare the office entry](office-entry.md), up to the values of the listener. Then
   [start the site without visitors](office-entry.md#check-the-listener-without-visitors).
   This is the first release. It
   checks the images, the certificates, the disk and the free CPU and memory
   before it changes anything. See
   [why a release refuses to start](release.md#why-a-release-refuses-to-start).
3. Look at the site from the host. Open a way to it, and keep the command
   running:

   ```sh
   kubectl --namespace "$SITE_NAMESPACE" port-forward --address 127.0.0.1 \
     deployment/web-nginx 18083:8080
   ```

   In another terminal, check the health and the home page:

   ```sh
   (
     set -e
     status=$(curl --disable --fail --silent --show-error --max-time 5 --noproxy '*' \
       --output /dev/null --write-out '%{http_code}' http://127.0.0.1:18083/healthz)
     test "$status" = 200

     python3 - <<'PYTHON'
   from contextlib import closing
   from http.client import HTTPConnection

   with closing(HTTPConnection("127.0.0.1", 18083, timeout=5)) as conn:
       conn.request("GET", "/")
       with conn.getresponse() as response:
           if response.status != 200:
               raise SystemExit("loopback home page request failed")
           if b'<div id="root"></div>' not in response.read(1024**2):
               raise SystemExit("loopback home page check failed")
   PYTHON
   ) && echo "The site answers."
   ```

4. [Check the models on the GPUs](#check-the-models-on-the-gpus).
5. **Make sure that old data is deleted.** Do [Set up the deletion](visitor-data.md#set-up-the-deletion)
   now, for everything except the log of the VM, which doesn't exist yet. The test of the
   monitoring takes two days. Until it has passed, nobody may come in, and nothing may
   collect logs except for the test.
6. **Stop if** one of these steps doesn't end as it should. Otherwise open the listener for
   the office VM: set `cutover.office.enabled` to `true` in your values, and release again.
   There is no refresh yet, so its place in the command is empty:

   ```sh
   bash scripts/operations/k3s-release.sh "$HELM_RELEASE" "$SITE_NAMESPACE" "" -f "$SITE_VALUES"
   ```

7. [Set up the VM](office-entry.md#set-up-the-vm). This lets visitors in, but only after your
   script `office_retention_steps` has checked step 5 again, and the log of the VM too. Then
   [search through the entry](office-entry.md#search-through-the-entry).

To see the site in the browser of your own computer, set `product_ssh` to the SSH
name of the host and `loopback_ipv4` to the loopback address in numbers. Then open
`http://127.0.0.1:18083` there:

```sh
ssh -N -L "$loopback_ipv4:18083:$loopback_ipv4:18083" "$product_ssh"
```

### Check the models on the GPUs

Do this after the first release, and after work on the GPUs or on k3s. First compare the
cards. The scope model has one, the answer model two and the reranker one. No other
program may use them. Then run this. It makes both language models answer, asks the search
API for its version and state, and lets the reranker sort one text. After the first night,
the searches may go to a slot. Then write `deployment/conversation-api-<slot>` instead:

```bash
timeout -k 2s "$((GPU_GATE_SECONDS + 2))s" \
  kubectl -n depositarai-shadow exec -i deployment/conversation-api -- \
  timeout -k 2s "${GPU_GATE_SECONDS}s" python -B - "$GPU_WARMUP_SECONDS" \
  "$EXPECTED_API_SHA" "$EXPECTED_MANIFEST" "$EXPECTED_DOCUMENTS" <<'PY'
import json
from pathlib import Path
import sys
import time
from urllib.request import build_opener, ProxyHandler, Request

from depositarai.api.shared.peers import service_address
from depositarai.model_policy import OLLAMA_BASE_URL
from depositarai.operations.shared.runtime_probe import ProbeTransport, probe_models
from depositarai.reranker.contract import validate_order
from depositarai.secrets import read_secret
from depositarai.transport.http import HTTPRequest

budget, revision, manifest, documents = sys.argv[1:]
deadline = time.monotonic() + 45
pending = {"scope", "planner"}
tags = HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ())
while pending:
    for role in tuple(pending):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit("Ollama /api/tags readiness timed out")
        try:
            reply = ProbeTransport(role).send(
                tags, timeout=min(2, remaining), max_bytes=128 * 1024
            )
        except OSError:
            continue
        if reply.status == 200:
            pending.remove(role)
    if pending:
        time.sleep(1)

warm = probe_models(budget_seconds=int(budget), parallel=True)
print(json.dumps(warm, sort_keys=True))
if warm["status"] != "ready":
    raise SystemExit("scope or answer warmup failed")

opener = build_opener(ProxyHandler({}))
headers = {"Authorization": "Bearer " + read_secret(Path("/run/secrets/api_key"))}

def request(url, timeout, *, headers=None, body=None):
    with opener.open(Request(url, data=body, headers=headers or {}), timeout=timeout) as reply:
        return json.loads(reply.read(16384))

api = "http://127.0.0.1:8000"
version = request(api + "/v1/version", 5, headers=headers)
if (version["revision"], version["catalog_manifest_sha256"]) != (revision, manifest):
    raise SystemExit("API commit or catalog identity mismatch")
ready = request(api + "/readyz", 30, headers=headers)
if ready != {"ready": True, "documents": int(documents), "reranker_ready": True}:
    raise SystemExit("catalog, embedding or reranker readiness failed")
reranker = service_address("reranker", 8001)
body = json.dumps({"query": "Taipei", "passages": ["Taipei is in Taiwan."]}).encode()
validate_order(request(reranker + "/rerank", 10, body=body,
                       headers={"Content-Type": "application/json"}), 1)
print("private API and reranker ready")
PY
```

| Name | What it is |
| --- | --- |
| `GPU_GATE_SECONDS` | The time for everything together |
| `GPU_WARMUP_SECONDS` | The time in which both models must load, at most 300 |
| `EXPECTED_API_SHA` | The commit of the running release |
| `EXPECTED_MANIFEST`, `EXPECTED_DOCUMENTS` | The catalog and its number of datasets |

**Go on only if** the last line is `private API and reranker ready`. If not, look at the
Pods of the models, or [go back](release.md#go-back).

## Turn on what runs by itself

1. [The nightly refresh](nightly-refresh.md#turn-it-on-for-the-first-time)
2. [The hourly check for datasets that are no longer public](nightly-refresh.md#withdraw-a-dataset)
3. [The monitoring](https://github.com/ThreeMonth03/depositarAI/blob/main/deploy/charts/observability/README.md)
   with its [alarms](alarms.md). It may collect the logs of visitors only if the test in
   [Set up the deletion](visitor-data.md#set-up-the-deletion) has passed.
4. [The two checks from outside](#set-up-the-checks-from-outside)

Then [search through the entry](office-entry.md#search-through-the-entry) in a real
browser. The installation is done when the search shows results, both checks from
outside say `ok`, and the first two nights of the refresh worked.

### Set up the checks from outside

Two checks at Healthchecks.io watch the site from outside the cluster. If one
fails, [Alarms](alarms.md#checks-from-outside) says what to do.

| Check | Runs on | What it reports |
| --- | --- | --- |
| `depositar-office-vm` | Office VM | Whether the website works through the office entry: `/healthz`, the home page, and the scripts and styles on it |
| `depositar-k3s-refresh` | Site host | Whether the nightly refresh did its work |

Both machines run the same script, `scripts/operations/heartbeat.py`, from a
systemd timer of an ordinary account, every five minutes.

1. In Healthchecks, create the two checks. Set the period to **5 minutes** and the
   grace time to **10 minutes**, and check who gets the messages.
2. On both machines, log in as the account that will own the timer. Name the
   check, create the folders, and let the timer run while nobody is logged in.
   On the VM, set `check` to `website`:

   ```sh
   check=refresh
   umask 077
   mkdir -p ~/.config/depositarai ~/.config/systemd/user
   loginctl enable-linger
   ```

3. In the same shell, write the Ping URL to its own file. Type the command, paste
   the URL, press Enter and then Ctrl+D. The URL is a secret, because anyone who
   has it can send false reports. Keep it out of the settings file, which systemd
   can copy into its log.

   ```sh
   cat > ~/.config/depositarai/heartbeat-$check.url
   ```

   Both forms of Ping URL work: `https://hc-ping.com/<uuid>` and
   `https://hc-ping.com/<ping-key>/<name>`.
4. Write the settings file. On the host, `heartbeat-refresh.env` in the same
   folder needs one line:

   ```sh
   HEARTBEAT_SCRIPT=/absolute/path/to/checkout/scripts/operations/heartbeat.py
   ```

   On the VM, copy `scripts/operations/heartbeat.py` from the same source version
   to a private folder. The website check needs no other file from the checkout.
   Then write `heartbeat-website.env`. Leave out `HEARTBEAT_CA` if the system
   already trusts the website's certificate.

   ```sh
   HEARTBEAT_SCRIPT=/absolute/path/to/heartbeat.py
   HEARTBEAT_SITE=<public_origin of the site, starting with https://>
   HEARTBEAT_CA=/absolute/path/to/office-ca.crt
   ```

5. Copy `depositarai-heartbeat@.service` and `depositarai-heartbeat@.timer` from
   `deploy/systemd` to `~/.config/systemd/user/`. Then turn on the timer:

   ```sh
   systemctl --user daemon-reload
   systemctl --user enable --now "depositarai-heartbeat@$check.timer"
   ```

6. [Read both checks](alarms.md#read-both-checks), and confirm in Healthchecks that
   both signals arrived. Until the first night is over, the refresh check fails with
   `refresh_unavailable`. That shows you that the message reaches you, and the
   message that it works again follows after that night.

To use another Ping URL, write the file again. The next run uses it. To update
the script on the VM, copy the new file over the old one.

## Check a shared host

If other people use the same machine, a copy of the models can fill their disk, or
a Pod can take a card that they use. Before you copy models, move a GPU or stop
something, write down who uses what, and let this command compare it with what you
need. It only reads. If it doesn't exit with 0, don't start.

```sh
PYTHONPATH=src python3 -B -m depositarai.operations.deployment.k3s_preflight \
  "$K3S_EVIDENCE" --private-refusal "$K3S_REFUSAL"
```

`K3S_EVIDENCE` is a JSON file with mode 0600, in a folder with mode 0700. Fill it
in at most two minutes before. The refusal goes to a new file, `K3S_REFUSAL`, and
names the program, the team, the card and the folder that are in the way.

| Field | What to write |
| --- | --- |
| `version` | 1 |
| `gpus` | The UUIDs of all cards that the plug-in may hand out |
| `roots` | The real paths of the folders to protect: the model files, the catalogs and everything that the site writes. Resolve claims, Docker volumes and links to the real folder first. |
| `inventory` | One list each for `kubernetes`, `docker` and `host`, with the time (`observed_at`, in seconds since 1970), `complete` and `workloads`. A workload has `id`, `workload` (its name), `team`, `gpu_uuids` and `mounts`. Include Pods that wait and folders that are mounted read-only. Set `complete` to true only if you could see everything. |
| `cache` | The target folder `root` with its `device` and `inode`, the account that writes (`writer_uid`, `writer_gid`), what is stored elsewhere (`other_bytes`), and each new copy in `copies` with `bytes`, `inodes` and `count`. Count copies that exist at the same time. |
| `quota` | `observed_at`, and for `user`, `group` and `project` the used amount and both limits of `bytes` and `inodes`. Write null for a limit only if you know that there is none. |

It refuses if somebody uses one of the cards or folders, if a list is not complete
or too old, if the models would take more than 95 % of 64 GiB, or if less than
1 GiB would stay free. Above 80 % it warns.

## Commands of this repository

`scripts/depositarai.py` has the commands for operators: the notice to visitors,
certificates, summaries of files, and copying the metadata without a site.
`python3 scripts/depositarai.py --help` lists them.

`sync` copies the metadata and doesn't touch the site. It needs a private folder
outside the repository, which you name with `--state-root`. See
[its options](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/PRODUCT_LIFECYCLE.md#sync-的選項與狀態目錄).
With `--snapshot`, it reads a copy that you checked before, without the network.
Use a local disk for the folder. On network storage, locks and writes can fail.
