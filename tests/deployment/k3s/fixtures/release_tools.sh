#!/usr/bin/env bash
# Stand in for the programs that k3s-release.sh runs, and log each command.
command="${0##*/} $*"
case $command in
  *release.helm_errors*) exec "${REAL_PYTHON:?}" "$@" ;;
  *release.commands\ *) PYTHONPATH=$PWD/src exec "${REAL_PYTHON:?}" "$@" ;;
  'k3s --version') version=${K3S_VERSION-} ;;
  'helm version --short') version=${HELM_VERSION-} ;;
  'nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits') version=${CARDS-} ;;
  *) ;;
esac
if [[ -v version ]]; then
  printf '%s\n' "$version"
  exit
fi
printf '%s\n' "$command" >> "${COMMAND_LOG:?}"
case $command in
  'git status --porcelain --untracked-files=normal') printf '%s' "${LOCAL_CHANGES-}" ;;
  'git merge-base --is-ancestor '*' refs/remotes/origin/main') exit "${NOT_ON_MAIN:-0}" ;;
  'git rev-parse HEAD') echo "${REVISION:?}" ;;
  'git archive '*) tar -c -T /dev/null ;;
  *image_registry)
    echo '{"images": {"web": "web@sha256:new", "reranker": "reranker@sha256:same"}}'
    exit "${NOT_PUBLISHED:-0}"
    ;;
  'helm get values '*)
    if [[ -n ${NO_VALUES-} ]]; then
      echo "Error: $NO_VALUES" >&2
      exit 1
    fi
    printf '{"inputs": {"antibotStore": "old", "notice": "own"}, '
    printf '"refresh": {"capacityReader": "old"}, "notice": {"writer": "old"}, '
    printf '"eligibility": {"writer": "old", "metricsRelease": "own"}, '
    printf '"sourceRevision": "%s", "images": {%s, %s, %s, %s}}\n' \
      "${INSTALLED:?}" '"web": "web@sha256:old"' '"antibot": "old@sha256:pin"' \
      '"reranker": "reranker@sha256:same"' '"office-origin": "own@sha256:pin"'
    ;;
  'helm --namespace '*' template '* | 'helm template '*)
    if [[ -n ${REAL_CHECK-} ]]; then
      exec "${REAL_HELM:?}" "$@"
    fi
    if [[ -n ${VALUE_REFUSED-} ]]; then
      # Let Helm name the current line of the chart's fail call.
      exec "${REAL_HELM:?}" "$@" -f tests/deployment/k3s/values.yaml \
        --set publicEntry.enabled=true,entry.origin=bad
    fi
    printf '%s\n' web@sha256:new "${RERANKER_OFF-reranker@sha256:same}"
    exit 0
    ;;
  *release.settings\ --check-site\ *)
    if [[ -n ${REAL_CHECK-} ]]; then
      exec "${REAL_PYTHON:?}" "$@"
    fi
    exit "${SITE_REFUSED:-0}"
    ;;
  *release.settings\ *)
    [[ $4 != --pull-only ]] || shift
    cp -- "$5/values.json" "$COMMAND_LOG.values"
    echo '{}' > "$5/normalized.json"
    echo '{}' > "$5/settings.json"
    exit "${NO_POLICY:-0}"
    ;;
  *--check-refresh-units*) exit "${REFRESH_RUNS:-0}" ;;
  *--active-refresh-slot*)
    echo '{"slot": "0123456789abcdef"}'; exit "${PENDING:-0}"
    ;;
  *--release-tls*) exit "${EXPIRED:-0}" ;;
  *'image-filesystem.py reserve '*) exit "${NO_SPACE:-0}" ;;
  *'image-filesystem.py guard '*)
    [[ $5 == /images ]] || exit 2
    # The first guard starts the pull, and the second one starts the release.
    count=$(grep -c 'image-filesystem.py guard' "$COMMAND_LOG")
    ((count != ${FULL_AT:-0})) || exit 1
    shift 5
    exec "$@"
    ;;
  'kubectl get nodes '*)
    if [[ -n ${CACHED-} ]]; then
      echo '{"items":[{"status":{"images":[{"names":["web@sha256:new","reranker@sha256:same"]}]}}]}'
    else
      echo '{"items":[{"status":{"images":[{"names":["reranker@sha256:same"]}]}}]}'
    fi
    ;;
  'kubectl create '*) cat "${!#}" > "$COMMAND_LOG.pod" ;;
  'kubectl delete '*) [[ ! -e $COMMAND_LOG.pod ]] || exit "${CLEANUP_FAILS:-0}" ;;
  'kubectl wait '*) exit "${PULL_FAILS:-0}" ;;
  *release.run\ shadow*)
    printf '%s\n' "${K3S_RELEASE_REVISION-} after ${K3S_INCUMBENT_REVISION-}" \
      "${KUBECONFIG-}"
    ;;
  'id -u')
    echo "${CALLER_UID:-1000}"; exit "${ID_FAILS:-0}"
    ;;
  *release.start\ *) PYTHONPATH=$PWD/src exec "${REAL_PYTHON:?}" "$@" ;;
  'sudo '*) exec "$@" ;;
  'git clone '*)
    checkout=${!#}
    mkdir -p "$checkout/scripts/operations"
    ln -s "${REPOSITORY_ROOT:?}"/{src,deploy} "$checkout"
    ln -s "$REPOSITORY_ROOT/scripts/ci" "$checkout/scripts"
    ln -s "$REPOSITORY_ROOT"/scripts/operations/k3s-{pull-images,release,release-exit}.sh \
      "$checkout/scripts/operations"
    printf 'echo "install tools in %s" >>"%s"\n' "${LAUNCHED_IN:?}" "$COMMAND_LOG" \
      > "$checkout/scripts/operations/k3s-release-tools.sh"
    ;;
  'systemd-run '*' journalctl '*)
    if [[ -n ${JOURNAL_LINE-} ]]; then
      printf '%s\n' "$JOURNAL_LINE"
    fi
    ;;
  'systemd-run '*' --uid='*)
    while [[ $1 != /bin/bash ]]; do
      [[ $1 != --setenv=KUBECONFIG=* ]] || export "${1#--setenv=}"
      shift
    done
    export STATE_DIRECTORY=${LAUNCHED_IN:?}
    exec "${@//\$\$/\$}"
    ;;
  *) ;; # The other commands only have to be logged.
esac
