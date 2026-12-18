#!/usr/bin/env bash
# Populate a writable staging mount. The host publishes it only on success.
set -euo pipefail
prefix=/opt/ci-env
source_root=/opt/ci-source
export PIP_CACHE_DIR=/opt/ci-downloads/pip UV_CACHE_DIR=/opt/ci-downloads/uv
export npm_config_cache=/opt/ci-downloads/npm
ln -s "$source_root" /opt/ci-runtime/source
mkdir "$prefix/project"
cp "$source_root"/{pyproject.toml,README.md} "$prefix/project/"
for package in search scripts; do
  ln -s "/opt/ci-runtime/source/$package" "$prefix/project/$package"
done

install_python() {
  local name=$1 interpreter=$2
  shift 2
  local bin="$prefix/$name/bin"
  "$interpreter" -m venv "$prefix/$name"
  uv export --project dependencies --frozen --no-python-downloads --quiet \
    "$@" -o "$prefix/$name/requirements.txt"
  local options=(--only-binary=:all:)
  if [[ "$name" == docs ]]; then
    # The locked backend must be installed before pip builds jieba.
    local backend="$prefix/$name/build-requirements.txt"
    uv export --project dependencies --frozen --no-python-downloads --quiet \
      --only-group build-backend -o "$backend"
    "$bin/python" -I -m pip install --require-hashes --only-binary=:all: \
      -r "$backend"
    options+=(--no-binary=jieba --no-build-isolation)
  fi
  "$bin/python" -I -m pip install --require-hashes "${options[@]}" \
    -r "$prefix/$name/requirements.txt"
  case "$name" in
    lint|checkout|typecheck|coverage-report)
      # The lint-ci and checkout groups already include the locked backend.
      "$bin/python" -I -m pip install --no-deps --no-build-isolation --no-index \
        -e "$prefix/project"
      ;;
  esac
  "$bin/python" -I -m pip check
  "$bin/python" -I -m pip list --format json > "$prefix/$name/packages.json"
}

install_python lint /usr/bin/python3 --only-group lint --only-group lint-ci
install_python typecheck python3 --only-group checkout --only-group typecheck
install_python checkout python3 --only-group checkout
install_python coverage-report python3 --only-group checkout --only-group coverage-report
install_python docs python3 --only-group docs
install_python audit python3 --only-group audit

for entry in scripts/ci/jscpd web; do
  destination="$prefix/npm/${entry##*/}"
  mkdir -p "$destination"
  cp "$source_root/$entry/"package*.json "$destination/"
  npm ci --prefix "$destination" --ignore-scripts --no-audit --no-fund
  npm ls --prefix "$destination" --all --json > "$destination/packages.json"
done

bash "$source_root/scripts/ci/fetch-k3s-schemas.sh" "$prefix/fixtures/k3s-staging-schemas"
bash "$source_root/scripts/ci/fetch-observability-fixtures.sh" "$prefix/fixtures/observability"
cd "$prefix"
python3 -I -B "$(dirname -- "${BASH_SOURCE[0]}")/ci_image_inventory.py"
