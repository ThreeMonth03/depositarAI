#!/usr/bin/env bash
python3() { [[ "$1 $2 $3" == 'scripts/depositarai.py edge-tls render-front-machine' ]]; }
docker() {
  case "$*" in
    "${FIXTURE_COMPOSE:?} pull") return 0 ;;
    "${FIXTURE_COMPOSE:?} config --format json")
      printf '%s\n' "${FIXTURE_RENDERED:?}"; return 0
      ;;
    "${FIXTURE_COMPOSE:?} ps -q edge")
      printf '%s\n' edge-id; return 0
      ;;
    "inspect --format {{json .HostConfig.LogConfig}} edge-id")
      printf '%s\n' "${FIXTURE_INSPECTED:?}"; return 0
      ;;
    *) ;;
  esac
  [[ "$*" == "${FIXTURE_COMPOSE:?} up -d --pull never" &&
    "${EDGE_TLS_VM_DIR:?}" == "${FIXTURE_VM_DIR:?}" &&
    $(< "${EDGE_TLS_VM_DIR:?}/maintenance") == unknown ]] || return 98
  printf '%s\n' up
  return "${FIXTURE_STARTUP_RC:?}"
}
