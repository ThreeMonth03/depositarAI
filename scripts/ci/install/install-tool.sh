#!/usr/bin/env bash
# Install a pinned tool or test data in DIRECTORY.
# tools.env holds the versions, URLs and digests.
set -euo pipefail
# shellcheck source=scripts/ci/install/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

usage='Usage: install-tool.sh TOOL DIRECTORY'
tool=${1:?$usage}
directory=${2:?$usage}
tools='actionlint|buildx|chromium|compose|gh|hadolint|helm|k3s-schemas|kubeconform|lychee|node|observability-fixtures|python|trivy'
if [[ ! "$tool" =~ ^($tools)$ ]]; then
  printf 'Unknown tool: %s. Use one of %s.\n' "$tool" "$tools" >&2
  exit 2
fi
prepare_download "$directory"
case "$tool" in
  actionlint | kubeconform | trivy) install_archive_binary "$tool" "$tool" ;;
  helm) install_archive_binary helm linux-amd64/helm ;;
  lychee) install_archive_binary lychee lychee-x86_64-unknown-linux-musl/lychee ;;
  gh) install_archive_binary gh "gh_${gh_version}_linux_amd64/bin/gh" ;;
  hadolint)
    download_verified "$hadolint_url" "$hadolint_sha256" "$scratch/hadolint"
    install -m 0755 -- "$scratch/hadolint" "$destination/"
    ;;
  buildx | compose)
    url=${tool}_url digest=${tool}_sha256
    download_verified "${!url}" "${!digest}" "$scratch/docker-$tool"
    install -m 0755 -- "$scratch/docker-$tool" "$destination/"
    ;;
  chromium)
    download_verified "$chromium_url" "$chromium_sha256" "$scratch/chromium.zip"
    browser="$destination/chromium_headless_shell-$chromium_revision"
    rm -rf -- "$browser"
    unzip -q "$scratch/chromium.zip" -d "$browser"
    ;;
  node)
    download_verified "$node_url" "$node_sha256" "$scratch/archive"
    extract_archive --strip-components=1
    reported=$("$scratch/bin/node" --version)
    [[ "$reported" == "v$node_version" ]]
    install_tree
    ;;
  python)
    download_verified "$python_url" "$python_sha256" "$scratch/archive"
    extract_archive
    ln -sfn "python${python_version%.*}" "$scratch/bin/python"
    # The toolcache build records a loader search path for GitHub's fixed prefix.
    reported=$(LD_LIBRARY_PATH="$scratch/lib" "$scratch/bin/python" --version)
    [[ "$reported" == "Python $python_version" ]]
    install_tree
    ;;
  k3s-schemas)
    download_verified "$k3s_schema_url/job-batch-v1.json" "$k3s_job_sha256" "$scratch/job-batch-v1.json"
    download_verified "$k3s_schema_url/configmap-v1.json" "$k3s_configmap_sha256" "$scratch/configmap-v1.json"
    install -m 0644 -- "$scratch"/*.json "$destination/"
    ;;
  observability-fixtures)
    download_verified "$alloy_url" "$alloy_sha256" "$scratch/alloy.zip"
    download_verified "$loki_url" "$loki_sha256" "$scratch/loki.zip"
    download_verified "$prometheus_url" "$prometheus_sha256" "$scratch/archive"
    download_verified "$country_db_url" "$country_db_sha256" "$scratch/country.mmdb"
    unzip -qp "$scratch/alloy.zip" alloy-linux-amd64 > "$scratch/alloy"
    unzip -qp "$scratch/loki.zip" loki-linux-amd64 > "$scratch/loki"
    extract_archive --strip-components=1 "prometheus-${prometheus_version}.linux-amd64/promtool"
    install -m 0755 -- "$scratch"/{alloy,loki,promtool} "$destination/"
    install -m 0644 -- "$scratch/country.mmdb" "$destination/"
    ;;
  *)
    printf 'No steps for the tool %s\n' "$tool" >&2; exit 2
    ;;
esac
