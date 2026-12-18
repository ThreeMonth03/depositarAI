# shellcheck shell=bash
export SHADOW_QUERY_CURL_CONFIG=query.conf
export SHADOW_ADMIN_CURL_CONFIG=admin.conf
export SHADOW_VALUES=fixture-values
mode=$1
mutate() { shift 3; "$@"; }
helm() { printf '%s\n' upgraded; }
# id and index are assigned by the runbook snippet.
curl() {
  case ${!#} in
    */_search)
      [[ "$*" == *"${id:?}"* ]] || return 1
      hit=${id:?}
      [[ $mode != wrong-hit ]] || hit=wrong-id
      printf '{"timed_out":false,"_shards":{"failed":0},
        "hits":{"hits":[{"_index":"%s","_id":"%s"}]}}' "${index:?}" "$hit"
      ;;
    */_settings*)
      blocked=true
      [[ $mode != no-block ]] || blocked=false
      printf '{"%s":{"settings":{"index.blocks.write":"%s"}}}' \
        "${index:?}" "$blocked"
      ;;
    *) return 1 ;;
  esac
}
