#!/usr/bin/env bash
# Scan the Kubernetes manifests produced by the offline chart fixtures.
set -euo pipefail

helm=$1
trivy=$2
output=$3
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
mkdir -p "$output" "$scratch/rendered"

k3s() {
  local profile=$1
  shift
  "$helm" template shadow deploy/k3s/chart --namespace depositarai-shadow \
    --kube-version 1.36.0 -f tests/unit/deployment/k3s/values.yaml \
    "$@" > "$scratch/rendered/$profile.yaml"
}

observability() {
  local profile=$1 namespace=$2 version=$3
  shift 3
  "$helm" template fixture deploy/charts/observability --namespace "$namespace" \
    --kube-version "$version" \
    --values tests/unit/deployment/observability/values.yaml \
    "$@" > "$scratch/rendered/$profile.yaml"
}

cpu=deploy/k3s/values-shadow-cpu.yaml
k3s k3s-full
k3s k3s-cpu -f "$cpu"
k3s k3s-index -f "$cpu" --set indexOnly=true
k3s k3s-staging -f "$cpu" -f tests/unit/deployment/k3s/values-staging.yaml
k3s k3s-cutover --set-string storage.className= \
  --set route.enabled=false,cutover.enabled=true,cutover.nodeName=fixture \
  --set-string cutover.publicOrigin=https://office.example.test,placement.gpuNodeLabel= \
  --set cutover.redisEnabled=true
k3s k3s-eligibility --set \
  eligibility.writer=fixture-writer,eligibility.metricsNamespace=fixture-observability,eligibility.metricsRelease=fixture \
  --set notice.writer=fixture-writer

observability obs-default depositarai-shadow 1.34.0
observability obs-metrics depositarai-metrics 1.36.0 -f deploy/k3s/values-metrics.yaml
observability obs-product fixture-observability 1.36.0 -f deploy/k3s/values-observability.yaml \
  --set-string productNamespace=fixture-product
observability obs-country fixture-observability 1.34.0 \
  --set productNamespace=fixture-product,collectCountry=true
observability obs-eligibility fixture-observability 1.34.0 \
  --set productNamespace=fixture-product,scrapeEligibility=true

# Use the Kubernetes checks embedded in the verified Trivy release.
"$trivy" config --cache-dir "$scratch/cache" --skip-check-update --skip-version-check \
  --misconfig-scanners kubernetes --ignorefile '' --format json \
  --output "$output/chart-config.json" "$scratch/rendered"
