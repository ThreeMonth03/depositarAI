# shellcheck shell=bash
set -euo pipefail
CPU_BACKUP=$1
export CPU_CHECKPOINT=$CPU_BACKUP/cpu_manager_state
K3S_CONFIG=$CPU_BACKUP/original.yaml
PHASE2_CONFIG=$CPU_BACKUP/phase2.yaml
HOST_ASSETS=$CPU_BACKUP
SYSTEM_UNIT_DIR=$CPU_BACKUP/units
export K3S_DROPIN_DIR=$CPU_BACKUP/dropin
export K3S_NODE=fixture
export DRAIN_TIMEOUT=1s
mkdir "$SYSTEM_UNIT_DIR"
touch "$K3S_CONFIG" "$PHASE2_CONFIG" \
  "$HOST_ASSETS/depositaraipods.slice" "$HOST_ASSETS/phase2-slice.conf"
kubectl() {
  if [[ $1 == get ]]; then
    printf '%s\n' '{"spec":{"unschedulable":false}}'
  else
    printf 'kubectl %s\n' "$1"
  fi
}
systemctl() { printf 'systemctl %s\n' "$1"; }
read_value=$2
read_status=$3
cat() {
  if [[ $1 == "${CPU_STATE:?}/unschedulable" ]]; then
    printf '%s\n' 'injected schedulability read' >&2
    printf '%s\n' "$read_value"
    return "$read_status"
  fi
  command cat "$@"
}
