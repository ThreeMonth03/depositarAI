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

cpu=deploy/k3s/values-shadow-cpu.yaml
k3s k3s-full
k3s k3s-cpu -f "$cpu"
k3s k3s-index -f "$cpu" --set indexOnly=true
k3s k3s-staging -f "$cpu" -f tests/deployment/k3s/values-staging.yaml
cutover_args=(
  --set-string storage.className=
  --set "route.enabled=false,cutover.enabled=true,cutover.nodeName=fixture"
  --set-string "cutover.publicOrigin=https://office.example.test,placement.gpuNodeLabel="
  --set cutover.redisEnabled=true
)
k3s k3s-cutover "${cutover_args[@]}"
k3s k3s-eligibility --set \
  eligibility.writer=fixture-writer,eligibility.metricsNamespace=fixture-observability,eligibility.metricsRelease=fixture \
  --set notice.writer=fixture-writer
k3s k3s-refresh-capacity --show-only templates/refresh-capacity.yaml \
  --set-string refresh.capacityReader=fixture-reader

observability obs-default depositarai-shadow 1.34.0
observability obs-metrics depositarai-metrics "$k3s_schema_version" -f deploy/k3s/values-metrics.yaml
observability obs-product fixture-observability "$k3s_schema_version" -f deploy/k3s/values-observability.yaml \
  --set-string productNamespace=fixture-product
observability obs-country fixture-observability 1.34.0 \
  --set productNamespace=fixture-product,collectCountry=true
observability obs-eligibility fixture-observability 1.34.0 \
  --set productNamespace=fixture-product,scrapeEligibility=true

if [[ ${3:-} == --yaml ]]; then
  k3s k3s-trace "${cutover_args[@]}" \
    --set trace.enabled=true,trace.expiryReady=true --set-string trace.hostPath=/example/trace
  observability obs-product-health fixture-observability "$k3s_schema_version" \
    --set 'productNamespace=fixture-product,productHealth.secretNames={fixture-tls}'
fi
