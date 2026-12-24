# Deployment assets

The site is one Helm release. [Install the site](../docs/guide/operations/install.md)
has the steps, and [Recovery](../docs/guide/operations/recovery.md#the-site-record)
says what to write down.

For office HTTPS, follow the
[VM edge setup](../docs/guide/operations/office-entry.md) to forward traffic
to the product host. To work on the pages, open the website
[with example data](../README.md#look-at-it-in-five-minutes).

## Deployment components

[`web/`](../web/) contains the React app. `web-nginx` serves the built static
assets and proxies website API calls. [`src/depositarai/website_backend/`](../src/depositarai/website_backend/) contains
the Django BFF. Its `web` workload manages the website API and search
sessions.

The [k3s chart](k3s/chart/) runs the site.

| Component | Image recipe | Workload and configuration | Operator code |
|---|---|---|---|
| Conversation API | [API Dockerfile](docker/api/Dockerfile) | [k3s chart](k3s/chart/) | [API configuration](../src/depositarai/api/shared/config.py) |
| `web` (Django BFF) | [BFF Dockerfile](docker/web/Dockerfile) | [k3s chart](k3s/chart/) | [WebSettings](../src/depositarai/website_backend/upstream.py) |
| `web-nginx` (static assets and proxy) | [Nginx Dockerfile](docker/web-nginx/Dockerfile) | [k3s chart](k3s/chart/) | [Nginx configuration](config/web-nginx/) |
| Reranker | [Reranker Dockerfile](docker/reranker/Dockerfile) | [k3s workload](k3s/chart/workloads.yaml) | [Obtain the model files](../docs/MODEL_STORAGE_AND_RECOVERY.md#obtain-the-nvidia-reranker) |
| Ollama model services | [Ollama Dockerfile](docker/ollama/Dockerfile): `scope-model` for the scope and the answer model, `filtered-embedding` for the vectors | [k3s workloads](k3s/chart/workloads.yaml), with [model manifests](models/ollama/) | [models/preparation.py](../src/depositarai/operations/models/preparation.py) downloads, copies and checks the model files |
| OpenSearch | [OpenSearch Dockerfile](docker/opensearch/Dockerfile) | [k3s workloads](k3s/chart/workloads.yaml) and [OpenSearch configuration](config/opensearch/) | [Build the catalog](../docs/guide/operations/install.md#build-the-catalog) |
| Document extractor | [Extractor Dockerfile](docker/extractor/Dockerfile) | One-off container job with job arguments and [logging configuration](docker/extractor/log4j2.xml) | [documents/extractor.py](../src/depositarai/operations/documents/extractor.py) builds and runs extraction |
| Website session Redis | [Redis Dockerfile](docker/redis/Dockerfile) | [k3s workloads](k3s/chart/workloads.yaml) | [Redis settings](config/session-redis/) |
| Public edge (APISIX, Anubis, quota Redis) | [k3s workloads](k3s/chart/workloads.yaml) | [Edge configuration](config/public-entry/) and [limits of the quotas](../src/depositarai/operations/deployment/public_entry/profile.py) | [chart_assets.py](../src/depositarai/operations/deployment/chart_assets.py) |
| Office HTTPS proxy | Pinned upstream image | [VM Compose](edge-tls/vm.compose.json) and [edge configuration](edge-tls/) | [office_edge_config.py](../src/depositarai/operations/deployment/office_edge_config.py) renders the VM listener and [chart_assets.py](../src/depositarai/operations/deployment/chart_assets.py) renders the k3s origin |

To see how one of our images is built, with its Dockerfile, folder, build target and
platform, give its name to this command:

```sh
PYTHONPATH=src python3 -B -m depositarai.operations.image_recipes scope-model
```

The API, website, databases, and model services have separate resources and
credentials. All searches go through the Conversation API, which handles
filtered retrieval internally.

## File locations

- `docker/` contains project-built image recipes and their build-context allowlists.
- `k3s/` contains the Helm chart of the site and the settings of its node and GPUs.
  `k3s/values-trial.yaml` has the settings for trying the site on one machine. The command and
  the page for such a trial don't exist yet. They are part of
  [#1239](https://github.com/ThreeMonth03/depositarAI/issues/1239).
- `charts/` contains the Helm chart of the monitoring.
- `systemd/` contains the timers of the host.
- `models/` contains the sources, licences and digests of the models.
- `config/` contains the configuration of Nginx, OpenSearch, Redis and the public entry.

Keep private Helm values, credentials, model weights, indexes, and runtime
state outside the source tree.

## Container image vulnerability scanning

[Container image security](../.github/workflows/container-images.yml) scans
Linux amd64 product images. CI uses the built runtime image IDs and the
upstream digests pinned in deployment configuration. Each scan job uploads
the full Trivy JSON and sends results to GitHub Code Scanning as SARIF.

Findings rated HIGH or CRITICAL block CI when a fix is available. The
[exception list](../scripts/ci/images/container-allowlist.json) identifies the
image, package type, installed version, and advisory ID. Each group shares
a rationale and expires at the end of its listed UTC date, at most 30 days
after its review. After upgrading, remove resolved exceptions and verify the
new pinned digest.

Before you renew a group, look up the newest release of the image and its
other builds. The Ubuntu, Debian or distroless build of the same version often
has fewer findings. Write in the reason which version you looked at.

A finding in a program or a library needs `files`, the paths that the scan
prints. The exception then covers only these files. System packages have none.

Each group names an owner, the day of the review and an end within 30 days of
it. CI fails when one of them is missing or when the group has ended. Every
Monday, the exception review reports the groups that end within 14 days.

## Public website metadata

The public edge passes the configured HTTPS authority to Nginx. When Nginx
serves the home page or `/.well-known/security.txt`, it substitutes that
authority for the source placeholder. This aligns the Open Graph image URL
and the security.txt Canonical URL with the public URL. Check the `Expires`
field when updating security contact information.

The public edge routes `/robots.txt`, `/.well-known/security.txt`, and
`/social-preview.png` directly to the website gateway. The routes bypass
Anubis verification. The `SERVE_ROBOTS_TXT` setting defaults to off in Anubis
v1.28.1 and v1.29.0. Regenerate public routes when updating the website image.

If the brand icon or name changes, install librsvg's `rsvg-convert` and
DejaVu Sans. From the repository root, run
`python3 scripts/data/generate_social_preview.py` and commit the regenerated
`web/public/social-preview.png`.
