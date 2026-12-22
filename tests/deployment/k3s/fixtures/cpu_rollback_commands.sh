# shellcheck shell=bash
set -euo pipefail
CPU_STATE=$1
CPU_SLICE_CGROUP=$CPU_STATE/slice
SYSTEM_UNIT_DIR=$CPU_STATE
export K3S_NODE=fixture
export K3S_CONFIG=$CPU_STATE/config.yaml
export K3S_DROPIN_DIR=$CPU_STATE/dropin
fault=$2
cpu_has() { test -f "$CPU_STATE/$1.done"; }
fail_on() {
  if [[ $1 == "$fault" ]]; then
    printf 'injected failure: %s\n' "$1" >&2
    return 1
  fi
}
undo_file() {
  local target=${!#}
  fail_on "$1:${target##*/}" && command "$@"
}
cp() { undo_file cp "$@"; }
mv() { undo_file mv "$@"; }
rmdir() { undo_file rmdir "$@"; }
rm() {
  local arg status=0
  local -a options=()
  for arg; do
    case "$arg" in
      -*) options+=("$arg") ;;
      *) undo_file rm "${options[@]}" "$arg" || status=1 ;;
    esac
  done
  return "$status"
}
systemctl() {
  local action="$*"
  case "$1" in
    show)
      if test -f "$CPU_STATE/$2.state"; then
        cat "$CPU_STATE/$2.state"
      else
        printf '%s\n' active
      fi
      return ;;
    daemon-reload)
      if cpu_has stop; then action=reload-k3s; else action=reload-slice; fi ;;
    *) ;;
  esac
  fail_on "$action" || return
  case "$action" in
    'stop depositaraipods.slice')
      test -f "$SYSTEM_UNIT_DIR/$2" || return
      command rm -- "$CPU_SLICE_CGROUP/cgroup.events"
      command rmdir -- "$CPU_SLICE_CGROUP"
      printf '%s\n' inactive > "$CPU_STATE/$2.state" ;;
    'stop k3s') printf '%s\n' inactive > "$CPU_STATE/$2.state" ;;
    'start k3s')
      printf '%s\n' active > "$CPU_STATE/$2.state"
      local checkpoint
      checkpoint=$(cat "$CPU_STATE/checkpoint-path")
      if test ! -e "$checkpoint"; then
        printf '%s' original > "$checkpoint"
      fi ;;
    *) ;;
  esac
  printf '%s\n' "$*"
}
kubectl() {
  fail_on "$*" || return
  case "$1" in
    cordon) printf '%s\n' true > "$CPU_STATE/current-unschedulable" ;;
    uncordon) printf '%s\n' false > "$CPU_STATE/current-unschedulable" ;;
    *) ;;
  esac
  printf '%s\n' "$*"
}
stat() { printf '%s\n' cgroup2fs; }
