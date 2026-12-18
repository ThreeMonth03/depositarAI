#!/usr/bin/env bash
set -euo pipefail
[[ "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ && "$EXPECTED_SHA" == "$GITHUB_SHA" ]]
[[ "$EXPECTED_TREE" =~ ^[0-9a-f]{40}$ ]]
[[ "$OSS_POLICY_SHARD_ID" == anubis && "$OSS_POLICY_NATIVE_SHARD_ID" == native && "$OSS_POLICY_RUNTIME_SHARD_ID" == runtime ]]
[[ "$OSS_GATEWAY_SHARD_ID" == a && "$OSS_GATEWAY_B_SHARD_ID" == b ]]
case "$OSS_POLICY_SCOPE_RUN" in
  true) expected_outcome=success ;;
  false)
    [[ "$GITHUB_EVENT_NAME" == pull_request ]]
    expected_outcome=skipped
    ;;
  *)
    echo 'Website scope evidence is missing or inconsistent.' >&2
    exit 1
    ;;
esac
for gate in FIXTURE OSS_POLICY_COMMON OSS_POLICY OSS_POLICY_NATIVE OSS_POLICY_RUNTIME OSS_GATEWAY OSS_GATEWAY_B BROWSER; do
  result="${gate}_RESULT"
  scope="${gate}_SCOPE_RUN"
  outcome="${gate}_GATE_OUTCOME"
  sha="${gate}_SOURCE_SHA"
  tree="${gate}_SOURCE_TREE"
  if [[ "${!result}" != success || "${!scope}" != "$OSS_POLICY_SCOPE_RUN" ||
        "${!outcome}" != "$expected_outcome" || "${!sha}" != "$GITHUB_SHA" ||
        "${!tree}" != "$EXPECTED_TREE" ]]; then
    echo "Website evidence is unsuccessful, missing or inconsistent for $gate." >&2
    exit 1
  fi
done
if [[ "$expected_outcome" == success ]]; then
  echo 'All website suites passed on the exact workflow source.'
else
  echo 'Confirmed unaffected website suites; the full validate gate still runs.'
fi
