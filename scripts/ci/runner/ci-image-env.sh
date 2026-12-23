#!/usr/bin/env bash
# Populate the lock environment in a local staging mount or hosted container.
set -euo pipefail
prefix=/opt/ci-env
source_root=${1:?Expected a source checkout}
schema_dir="$prefix/fixtures/k3s-staging-schemas"
fixture_bin="$prefix/fixtures/observability"
export PIP_CACHE_DIR=/opt/ci-downloads/pip UV_CACHE_DIR=/opt/ci-downloads/uv
export npm_config_cache=/opt/ci-downloads/npm

if [[ "$source_root" == "${GITHUB_WORKSPACE:-}" ]]; then
  git config --global --add safe.directory "$source_root"
  # Transfer only the ephemeral checkout directory. The runner still owns
  # its shared mounts, and Git may have separate ownership for its metadata.
  if [[ ! -O "$source_root" ]]; then
    [[ -d "$source_root" && ! -L "$source_root" ]]
    owner=$(id -u)
    chown --no-dereference -- "$owner" "$source_root"
  fi
fi

register_fixtures() {
  if [[ -n ${GITHUB_PATH:-} ]]; then
    printf '%s\n' "$fixture_bin" >> "$GITHUB_PATH"
  fi
  if [[ -n ${GITHUB_ENV:-} ]]; then
    printf 'K3S_STAGING_SCHEMAS=%s\nOBSERVABILITY_FIXTURE_MMDB=%s/country.mmdb\n' \
      "$schema_dir" "$fixture_bin" >> "$GITHUB_ENV"
  fi
}

mkdir -p /opt/ci-runtime
ln -sT "$source_root" /opt/ci-runtime/source
if [[ ${2:-} == true ]]; then
  test -s "$prefix/inventory.json"
  register_fixtures
  exit
fi
# A failed restore can leave a partial archive. Preserve the staging mount.
mkdir -p "$prefix"
find "$prefix" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
mkdir -p "$prefix/project/src"
cp "$source_root"/{pyproject.toml,README.md} "$prefix/project/"
# The editable install stores the real path of src/. If src/ were the link, that
# path would be the checkout of this run, which later runs don't have.
ln -s /opt/ci-runtime/source/src/depositarai "$prefix/project/src/depositarai"

install_python() {
  local name=$1 interpreter=$2 profile=$3
  local bin="$prefix/$name/bin"
  bash "$source_root/scripts/ci/install/install-python-profile.sh" \
    --profile "$profile" --python "$interpreter" --prefix "$prefix/$name" \
    --export "$prefix/$name/requirements.txt"
  case "$name" in
    lint | checkout | typecheck | coverage-report)
      bash "$source_root/scripts/ci/install/install-checkout-tests.sh" \
        --editable "$bin/python" "$prefix/project"
      ;;
    *) ;;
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

for entry in scripts/ci/source/jscpd web; do
  destination="$prefix/npm/${entry##*/}"
  mkdir -p "$destination"
  cp "$source_root/$entry/"package*.json "$destination/"
  bash "$source_root/scripts/ci/install/install-npm.sh" "$destination"
  npm ls --prefix "$destination" --all --json > "$destination/packages.json"
done

bash "$source_root/scripts/ci/install/install-tool.sh" chromium "$prefix/browsers" > /dev/null
bash "$source_root/scripts/ci/install/install-tool.sh" k3s-schemas "$schema_dir" > /dev/null
bash "$source_root/scripts/ci/install/install-tool.sh" observability-fixtures "$fixture_bin" > /dev/null
cd "$prefix"
python3 -I -B "$source_root/scripts/ci/runner/ci_image_inventory.py"
register_fixtures
