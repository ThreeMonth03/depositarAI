#!/usr/bin/env bash
# Stand in for a cluster whose list of withdrawn datasets is a file in HOME.
# It accepts only the commands of the handbook, word by word.
helm() {
  [[ "$*" == 'get values release --namespace site --output json' ]] &&
    echo '{"inputs": {"withdrawals": "withdrawals"}}'
}
kubectl() {
  local file="--from-file=withdrawn.json=${saved:-}"
  case "$*" in
    '--namespace site get configmap withdrawals --output json') cat "$HOME/stored.json" ;;
    "--namespace site create configmap withdrawals $file --dry-run=client --output yaml")
      cat "$saved"
      ;;
    '--namespace site replace --filename -') cat > "$HOME/restored.json" ;;
    *) return 1 ;;
  esac
}
as_refresh() {
  [[ "$*" == 'python3 -I -B scripts/depositarai.py withdrawals settings list' ]] &&
    jq --compact-output '{status: "listed", datasets}' "$HOME/restored.json"
}
