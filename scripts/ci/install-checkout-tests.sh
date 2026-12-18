#!/usr/bin/env bash
set -euo pipefail

install_editable() {
  "$1" -I -B -m pip install --no-build-isolation --no-index --no-deps -e "$2"
}
if [[ ${1:-} == --editable && $# == 3 ]]; then
  install_editable "$2" "$3"
  exit
fi
if (( $# )); then
  echo 'Usage: install-checkout-tests.sh [--editable INTERPRETER PROJECT]' >&2
  exit 2
fi

case "${EXTRA_GROUP:-}" in
  "") profile=checkout ;;
  lint-ci) profile=checkout-lint ;;
  typecheck) profile=checkout-typecheck ;;
  coverage-report) profile=checkout-coverage ;;
  *) echo "Unsupported checkout extra group: $EXTRA_GROUP" >&2; exit 2 ;;
esac
prefix="$RUNNER_TEMP/depositar-tests"
test_bin="$prefix/bin"
python3 -m venv "$prefix"
bash scripts/ci/install-uv.sh "$test_bin"
PATH="$test_bin:$PATH" bash scripts/ci/install-python-profile.sh \
  --profile "$profile" --python "$test_bin/python" --prefix "$prefix" \
  --export "$RUNNER_TEMP/test-requirements.txt"
install_editable "$test_bin/python" .
