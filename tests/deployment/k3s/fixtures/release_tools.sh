#!/usr/bin/env bash
# Stand in for the programs that k3s-release.sh runs, and log each command.
command="${0##*/} $*"
printf '%s\n' "$command" >>"${COMMAND_LOG:?}"
case $command in
  'git status --porcelain --untracked-files=normal')
    printf '%s' "${LOCAL_CHANGES-}"
    ;;
  'git merge-base --is-ancestor HEAD origin/main') exit "${NOT_ON_MAIN:-0}" ;;
  'git rev-parse HEAD') echo "${REVISION:?}" ;;
  *image_registry)
    echo '{"images": {"web": "web@sha256:new", "reranker": "reranker@sha256:same"}}'
    exit "${NOT_PUBLISHED:-0}"
    ;;
  'helm get values '*)
    [[ -z ${NOT_INSTALLED-} ]] || exit 1
    printf '{"images": {%s, %s, %s}}\n' '"web": "web@sha256:old"' \
      '"reranker": "reranker@sha256:same"' '"office-origin": "own@sha256:pin"'
    ;;
  *--check-refresh-units*) exit "${REFRESH_RUNS:-0}" ;;
  *--active-refresh-slot*)
    echo '{"slot": "0123456789abcdef"}'
    exit "${PENDING:-0}"
    ;;
  *--release-tls*) exit "${EXPIRED:-0}" ;;
  *'image-filesystem.py guard '*)
    [[ $5 == /images ]] || exit 2
    # The first guard starts the pull, and the second one starts the release.
    count=$(grep -c 'image-filesystem.py guard' "$COMMAND_LOG")
    (( count != ${FULL_AT:-0} )) || exit 1
    shift 5
    exec "$@"
    ;;
  'kubectl create '*) cat "${!#}" >"$COMMAND_LOG.pod" ;;
  'kubectl delete '*)
    [[ ! -e $COMMAND_LOG.pod ]] || exit "${CLEANUP_FAILS:-0}"
    ;;
  'kubectl wait '*) exit "${PULL_FAILS:-0}" ;;
  *k3s_release\ shadow*) printf '%s\n' "${K3S_RELEASE_REVISION:-not exported}" ;;
  *) ;; # The other commands only have to be logged.
esac
