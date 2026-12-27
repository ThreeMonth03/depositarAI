# shellcheck shell=bash
# $1 is the question that gets no answer. The cluster says no to the others.
missing=$1
shift
denied=("$@")
as_refresh() {
  [[ $1 == kubectl && $2 == --kubeconfig && $3 == fixture &&
    $4 == --namespace && $5 == 2027 && $6 == auth && $7 == can-i ]] ||
    return 2
  shift 7
  echo "$*" >&2
  [[ $* != "$missing" ]] || return 2
  local question
  for question in "${denied[@]}"; do
    if [[ $* == "$question" ]]; then
      echo no
      return 1
    fi
  done
  echo yes
}
