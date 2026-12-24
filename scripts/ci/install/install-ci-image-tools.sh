#!/usr/bin/env bash
# Install only the client tools needed inside the CI image.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
bash install-tool.sh python /opt/python
bash install-tool.sh node /opt/node
bash install-test-engine.sh /usr/local/bin --cli-only
for plugin in buildx compose; do
  bash install-tool.sh "$plugin" /usr/local/lib/docker/cli-plugins
done
for tool in actionlint gitleaks hadolint helm kubeconform luacheck lychee trivy uv; do
  bash install-tool.sh "$tool" /usr/local/bin
done
