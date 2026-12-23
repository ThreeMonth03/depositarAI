#!/usr/bin/env bash
# Verify the scanner and its controls before publishing the binary.
set -euo pipefail
# shellcheck source=scripts/ci/install/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

fail() {
  echo "Gitleaks CI setup: $*" >&2; exit 1
}

prepare_download "$1"
scanner_directory=$scratch
scanner_binary="$scratch/gitleaks"
scanner_config="$scratch/default.toml"
scanner_ignore="$scratch/empty.gitleaksignore"
download_verified "$gitleaks_url" "$gitleaks_sha256" "$scratch/archive"
extract_archive gitleaks
[[ -f "$scanner_binary" && ! -L "$scanner_binary" ]] || fail 'release has no regular scanner binary'
chmod 700 "$scanner_binary"
reported=$(timeout --signal=TERM --kill-after=5 20 "$scanner_binary" version) || fail 'downloaded CLI does not report its version'
[[ "$reported" == "$gitleaks_version" ]] || fail 'downloaded CLI reports an unexpected version'

# Do not inherit a caller's permissive scanner configuration or ignore file.
unset GITLEAKS_CONFIG GITLEAKS_CONFIG_TOML
printf '[extend]\nuseDefault = true\n' > "$scanner_config"
: > "$scanner_ignore"
canary_suffix="$(python3 -I -S -c 'import secrets,string; print("".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36)))')"
printf 'token = "ghp_%s"\n' "$canary_suffix" > "$scanner_directory/positive.txt"
printf 'This is a clean public source fixture.\n' > "$scanner_directory/negative.txt"
scanner_options=(--config "$scanner_config" --gitleaks-ignore-path "$scanner_ignore"
  --ignore-gitleaks-allow --redact=100 --no-banner --log-level error --timeout 20)
positive_status=0
timeout --signal=TERM --kill-after=5 30 "$scanner_binary" dir "${scanner_options[@]}" \
  "$scanner_directory/positive.txt" > /dev/null 2>&1 || positive_status=$?
[[ "$positive_status" == 1 ]] || fail 'synthetic positive control was not detected'
if ! timeout --signal=TERM --kill-after=5 30 "$scanner_binary" dir "${scanner_options[@]}" \
  "$scanner_directory/negative.txt" > /dev/null 2>&1; then
  fail 'clean negative control was rejected'
fi

install -m 0755 -- "$scanner_binary" "$destination/gitleaks"
printf 'GITLEAKS_BINARY=%s/gitleaks\n' "$destination"
echo 'Gitleaks synthetic positive and negative controls passed.' >&2
