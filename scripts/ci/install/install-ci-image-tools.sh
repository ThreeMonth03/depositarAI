#!/usr/bin/env bash
# Install only the client tools needed inside the CI image.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
bash install-tool.sh python /opt/python
bash install-tool.sh node /opt/node
bash install-test-engine.sh /usr/local/bin --cli-only
bash install-tool.sh buildx /usr/local/lib/docker/cli-plugins
bash install-compose.sh /usr/local/lib/docker/cli-plugins --plugin-dir
for tool in actionlint hadolint helm kubeconform lychee trivy; do
  bash install-tool.sh "$tool" /usr/local/bin
done
bash install-gitleaks.sh /usr/local/bin
bash install-luacheck.sh /usr/local/bin
bash install-uv.sh /usr/local/bin
