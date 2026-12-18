# Deployment assets

Deploy the reviewed release with the [k3s Helm chart](k3s/chart/) and pinned
image and model digests. Follow the [Helm prerequisites](../docs/guide/operations.md#k3s-offline-prep)
and keep the [site recovery record](../docs/guide/operations.md#k3s-recovery)
with the release. The legacy Compose assets below describe the earlier site
and the isolated development and catalog tooling.

For office HTTPS, follow the
[VM edge setup](../docs/guide/operations.md#office-edge-tls) to forward traffic
to the product host. For CPU-only website development, follow the
[website configuration](../docs/SEARCH_WEBSITE.md) for `scripts/search-web.sh`.

## Deployment components

[`web/`](../web/) contains the React app. `web-nginx` serves the built static
assets and proxies website API calls. [`search/web/`](../search/web/) contains
the Django BFF. It runs as the `web` Compose service and manages the website
API and search sessions.

Start with the [product.json example](env/product.example.json).
[composition.py](../search/operations/deployment/composition.py) generates the
product Compose definitions by component. The CPU development site uses
[search-web.sh](../scripts/search-web.sh), the
[base Compose file](compose/compose.search-web.yaml), and the
[environment example](env/.env.search-web.example). Choose overlays from
the same Compose directory as needed.

| Component | Image recipe | Compose and configuration | Operator code |
|---|---|---|---|
| Conversation API | [API Dockerfile](docker/api/Dockerfile), targets `production` by default and `tests` in CI | Generated release Compose, with API settings in [config.py](../search/api/shared/config.py) | [composition.py](../search/operations/deployment/composition.py) generates configuration, [release/controller.py](../search/operations/deployment/release/controller.py) controls releases |
| `web` (Django BFF) | [BFF Dockerfile](docker/web/Dockerfile) | Generated release Compose or [CPU website Compose](compose/compose.search-web.yaml), each with its own settings | [composition.py](../search/operations/deployment/composition.py) generates product configuration, [validate_search_web.py](../scripts/validate_search_web.py) validates development Compose |
| `web-nginx` (static assets and proxy) | [Nginx Dockerfile](docker/web-nginx/Dockerfile) builds the React app | Generated gateway Compose or [CPU website Compose](compose/compose.search-web.yaml), using the [Nginx configuration](config/web-nginx/) | [composition.py](../search/operations/deployment/composition.py) generates configuration, [gateway/activation.py](../search/operations/deployment/gateway/activation.py) activates it |
| Reranker | [Reranker Dockerfile](docker/reranker/Dockerfile) | Generated inference Compose, with the model specified in the product configuration | [composition.py](../search/operations/deployment/composition.py) generates configuration, [inference.py](../search/operations/deployment/inference.py) controls inference services |
| Ollama model service | Pinned upstream image | Generated inference and release Compose and [catalog Compose](compose/compose.catalog.yaml), with [model manifests](models/ollama/) | [composition.py](../search/operations/deployment/composition.py), [catalog/backend.py](../search/operations/catalog/backend.py) |
| OpenSearch and CPU Ollama | [OpenSearch Dockerfile](docker/opensearch/Dockerfile) | [Catalog Compose](compose/compose.catalog.yaml), [OpenSearch configuration](config/opensearch/) | [Catalog bootstrap](../scripts/bootstrap-catalog.sh) |
| Document extractor | [Extractor Dockerfile](docker/extractor/Dockerfile) | One-off container job with job arguments and [logging configuration](docker/extractor/log4j2.xml) | [documents/extractor.py](../search/operations/documents/extractor.py) builds and runs extraction |
| Website session Redis | Pinned upstream Redis image | Generated Compose and Redis configuration | [session_store.py](../search/operations/deployment/session_store.py) generates configuration and controls the service |
| Public edge (APISIX, Anubis, quota Redis) | Pinned upstream images | Generated edge Compose, [example profile](env/public-entry.example.json), and [edge configuration](config/public-entry/) | [public_entry/profile.py](../search/operations/deployment/public_entry/profile.py) and [antibot.py](../search/operations/deployment/public_entry/antibot.py) generate configuration, [host.py](../search/operations/deployment/public_entry/host.py) controls the services |
| Office HTTPS proxy | Pinned upstream image | [VM Compose](edge-tls/vm.compose.json) and [edge configuration](edge-tls/) | [office_edge_config.py](../search/operations/deployment/office_edge_config.py) renders the VM listener and [k3s_assets.py](../search/operations/deployment/k3s_assets.py) renders the k3s origin |
| Legacy native HTTPS and Docker origin | Pinned upstream image | [Native HTTPS Compose](edge-tls/native.compose.json) and [edge configuration](edge-tls/) | [edge_tls_config.py](../search/operations/deployment/edge_tls_config.py) renders native HTTPS and [edge_tls.py](../search/operations/deployment/edge_tls.py) manages the sealed Docker origin |

The API, website, databases, and model services have separate resources and
credentials. All searches go through the Conversation API, which handles
filtered retrieval internally.

## File locations

- `docker/` contains project-built image recipes and their build-context allowlists.
- `compose/compose.catalog.yaml` defines index services for catalog preparation.
- `compose/compose.search-web.yaml` defines the CPU development site.
- `env/` contains non-secret product, public edge, catalog, and development examples.
- `config/` contains Nginx and OpenSearch configuration.

Keep private Helm values, credentials, model weights, indexes, and runtime
state outside the source tree.

## Container image vulnerability scanning

[Container image security](../.github/workflows/container-images.yml) scans
Linux amd64 product images. CI uses the built runtime image IDs and the
upstream digests pinned in deployment configuration. Each scan job uploads
the full Trivy JSON and sends results to GitHub Code Scanning as SARIF.

Findings rated HIGH or CRITICAL block CI when a fix is available. The
[exception list](../scripts/ci/container-allowlist.json) identifies the
image, package type, installed version, and advisory ID. Each group shares
a rationale and expires at the end of its listed UTC date. After upgrading,
remove resolved exceptions and verify the new pinned digest.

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
`python3 scripts/generate_social_preview.py` and commit the regenerated
`web/public/social-preview.png`.
