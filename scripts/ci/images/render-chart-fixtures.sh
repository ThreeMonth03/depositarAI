#!/usr/bin/env bash
# Render the chart profiles shared by the YAML and configuration checks.
set -euo pipefail
# shellcheck source=scripts/ci/install/tools.env
source "$(dirname -- "${BASH_SOURCE[0]}")/../install/tools.env"

helm=$1
output=$2
mkdir -p -- "$output"

k3s() {
  local profile=$1
  shift
  "$helm" template shadow deploy/k3s/chart --namespace depositarai-shadow \
    --kube-version "$k3s_schema_version" -f tests/deployment/k3s/values.yaml \
    "$@" > "$output/$profile.yaml"
}

observability() {
  local profile=$1 namespace=$2 version=$3
  shift 3
  "$helm" template fixture deploy/charts/observability --namespace "$namespace" \
    --kube-version "$version" \
    --values tests/deployment/observability/values.yaml \
    "$@" > "$output/$profile.yaml"
}

k3s k3s-full -f tests/deployment/k3s/values-listener.yaml
k3s k3s-my-site -f deploy/k3s/my-site/site.yaml
k3s k3s-eligibility --set \
  withdrawals.metricsNamespace=fixture-observability,withdrawals.metricsRelease=fixture,refresh.user=fixture-refresh

observability obs-default depositarai-shadow 1.34.0
observability obs-metrics depositarai-metrics "$k3s_schema_version" -f deploy/k3s/values-metrics.yaml
observability obs-product fixture-observability "$k3s_schema_version" -f deploy/k3s/values-observability.yaml \
  --set-string productNamespace=fixture-product
observability obs-country fixture-observability 1.34.0 \
  --set productNamespace=fixture-product,collectCountry=true
observability obs-eligibility fixture-observability 1.34.0 \
  --set productNamespace=fixture-product,scrapeWithdrawals=true,scrapeK3sCertificates=true

if [[ ${3:-} == --yaml ]]; then
  k3s k3s-trace \
    --set sharedSearches.enabled=true,sharedSearches.deletionTimerVerified=true --set-string sharedSearches.hostPath=/example/trace
  observability obs-product-health fixture-observability "$k3s_schema_version" \
    --set 'productNamespace=fixture-product,productHealth.secretNames={fixture-tls}' \
    --set-string grafana.healthchecks.secret=fixture-healthchecks
fi
