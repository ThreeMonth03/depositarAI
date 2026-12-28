# shellcheck shell=bash
# $failure names the read that fails. With "late", the Pods are complete, but
# the command still fails.
kubectl() {
  echo "$4" >&2
  [[ $4 != "${failure:?}" ]] || return 1
  case $4 in
    service)
      echo '{"metadata": {"uid": "api"}, "spec": {"selector": {"slot": "one"}}}'
      ;;
    pods)
      local ready=True deletion=null
      case $failure in
        empty)
          echo '{"items": []}'
          return
          ;;
        unready) ready=False ;;
        terminating) deletion='"now"' ;;
        *) ;;
      esac
      local pod='{"metadata":{"labels":{"slot":"one"},"deletionTimestamp":'$deletion'},
        "status":{"conditions":[{"type":"Ready","status":"'$ready'"}]}}'
      if [[ $failure == two ]]; then
        echo '{"items":['"$pod,$pod"']}'
      else
        echo '{"items":['"$pod"']}'
      fi
      [[ $failure != late ]]
      ;;
    *) return 1 ;;
  esac
}
