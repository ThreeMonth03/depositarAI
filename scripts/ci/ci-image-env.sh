#!/usr/bin/env bash
# Populate the lock environment in a local staging mount or hosted container.
set -euo pipefail
prefix=/opt/ci-env
source_root=${1:-/opt/ci-source}
export PIP_CACHE_DIR=/opt/ci-downloads/pip UV_CACHE_DIR=/opt/ci-downloads/uv
export npm_config_cache=/opt/ci-downloads/npm
mkdir -p /opt/ci-runtime
ln -s "$source_root" /opt/ci-runtime/source
if [[ ${2:-} == true ]]; then
  test -s "$prefix/inventory.json"
  exit
fi
if [[ $# -ne 0 ]]; then
  # A failed hosted restore can leave a partial archive in the job container.
  rm -rf -- "$prefix"
  mkdir "$prefix"
fi
mkdir "$prefix/project"
cp "$source_root"/{pyproject.toml,README.md} "$prefix/project/"
for package in search scripts; do
  ln -s "/opt/ci-runtime/source/$package" "$prefix/project/$package"
done

install_python() {
  local name=$1 interpreter=$2 profile=$3
  local bin="$prefix/$name/bin"
  bash "$source_root/scripts/ci/install-python-profile.sh" \
    --profile "$profile" --python "$interpreter" --prefix "$prefix/$name" \
    --export "$prefix/$name/requirements.txt"
  case "$name" in
    lint|checkout|typecheck|coverage-report)
      bash "$source_root/scripts/ci/install-checkout-tests.sh" \
        --editable "$bin/python" "$prefix/project"
      ;;
  esac
  "$bin/python" -I -m pip check
  "$bin/python" -I -m pip list --format json > "$prefix/$name/packages.json"
}

install_python lint /usr/bin/python3 lint-ci
install_python typecheck python3 checkout-typecheck
install_python checkout python3 checkout
install_python coverage-report python3 checkout-coverage
install_python docs python3 docs
install_python audit python3 audit

for entry in scripts/ci/jscpd web; do
  destination="$prefix/npm/${entry##*/}"
  mkdir -p "$destination"
  cp "$source_root/$entry/"package*.json "$destination/"
  bash "$source_root/scripts/ci/install-npm.sh" "$destination"
  npm ls --prefix "$destination" --all --json > "$destination/packages.json"
done

bash "$source_root/scripts/ci/fetch-k3s-schemas.sh" "$prefix/fixtures/k3s-staging-schemas"
bash "$source_root/scripts/ci/fetch-observability-fixtures.sh" "$prefix/fixtures/observability"
cd "$prefix"
python3 -I -B "$(dirname -- "${BASH_SOURCE[0]}")/ci_image_inventory.py"
