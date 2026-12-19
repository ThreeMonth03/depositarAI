#!/usr/bin/env bash
# Install only the client tools needed inside the CI image.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
bash install-python.sh /opt/python
bash install-node.sh /opt/node
bash install-test-engine.sh /usr/local/bin --cli-only
bash install-buildx.sh /usr/local/lib/docker/cli-plugins
bash install-compose.sh /usr/local/lib/docker/cli-plugins --plugin-dir
for installer in gitleaks static-linters helm trivy uv kubeconform luacheck; do
  bash "install-$installer.sh" /usr/local/bin
done
