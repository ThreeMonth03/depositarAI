#!/usr/bin/env bash
# Functions for the hosted installer test, for what Helm itself does.
set -euo pipefail
# The hosted test sets these before calling the functions.
declare SITE_NAMESPACE HELM_RELEASE checkout checks
helm_by_hand() { # Helm goes back to what the version before stored, and forward again.
  local good now
  names
  good=$(< "$HOME/revision")
  now=$(revision)
  helm rollback "$HELM_RELEASE" "$good" --namespace "$SITE_NAMESPACE" \
    --server-side=false --wait --timeout 10m
  helm history "$HELM_RELEASE" --namespace "$SITE_NAMESPACE" | tee "$HOME/history"
  tail -n 1 "$HOME/history" | grep "^$((now + 1)) .*deployed .*Rollback to $good *\$"
  runs main
  search 路燈 before
  follow 'Start the installation'
  runs origin/main
  search
}

crash() { # A StatefulSet keeps crashing. Our text names the cause, also if Helm waits to the end.
  # Without the probe, the program counts as ready until it ends, and Helm may stop waiting then.
  local chart=$HOME/crash image
  names
  image=$(kubectl --namespace "$SITE_NAMESPACE" get statefulset session-redis \
    --output 'jsonpath={.spec.template.spec.containers[0].image}')
  mkdir -p "$chart/templates"
  echo '{"apiVersion": "v2", "name": "crash", "version": "0.0.1"}' > "$chart/Chart.yaml"
  jq --null-input --arg image "$image" '{app: "crash"} as $labels |
    {name: "crash", image: $image, command: ["sh", "-c", "exit 1"],
      readinessProbe: {exec: {command: ["false"]}}} as $program |
    {apiVersion: "apps/v1", kind: "StatefulSet", metadata: {name: "crash"},
      spec: {serviceName: "crash", selector: {matchLabels: $labels},
        template: {metadata: {labels: $labels}, spec: {containers: [$program]}}}}' \
    > "$chart/templates/crash.yaml"
  never helm upgrade --install crash "$chart" --namespace crash --create-namespace \
    --wait --timeout 5m 2> "$HOME/error"
  cat "$HOME/error"
  (cd "$checkout" && PYTHONPATH=src "$checks" -B -m \
    depositarai.operations.deployment.release.helm_errors < "$HOME/error" 2>&1) |
    grep --line-regexp --regexp='not ready. status: Failed' --regexp='context deadline exceeded'
  kubectl delete namespace crash
}
