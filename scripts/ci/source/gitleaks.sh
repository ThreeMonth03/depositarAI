#!/usr/bin/env bash
# The calls of Gitleaks that public-text.sh and secret-scan.sh share.
# shellcheck disable=SC2034 # Those two read found and rounds.
found=0
# The first round shows what a merge of two commits changed by hand. Git can't
# do this for a merge of three or more, so the second round shows those whole.
rounds=('--max-parents=2 --diff-merges=remerge' '--min-parents=3 --diff-merges=first-parent')

# scan RULES ARGUMENT... sets found=1 for a finding. It ends the script if
# Gitleaks didn't run.
scan() {
  local rules=.github/security/$1.toml status=0
  shift
  gitleaks "$@" --config "$rules" --ignore-gitleaks-allow --redact --verbose \
    --no-banner --log-level warn --exit-code 3 || status=$?
  case $status in
    0) ;;
    3) found=1 ;;
    *)
      echo 'Gitleaks did not run. Install the version of CI, and put its folder into PATH:' >&2
      echo '  bash scripts/ci/install/install-tool.sh gitleaks DIRECTORY' >&2
      exit 2
      ;;
  esac
}
