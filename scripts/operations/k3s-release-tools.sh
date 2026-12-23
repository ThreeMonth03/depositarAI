#!/usr/bin/env bash
# Install the pinned programs of a release, unless the folder has them already.
#   k3s-release-tools.sh DIRECTORY
# DIRECTORY/tools/bin then contains Python with PyYAML, Helm and gh. The link
# DIRECTORY/tools changes only when a new installation is complete.
set -euo pipefail
directory=${1:?directory}
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
pins=$(cat dependencies/{pyproject.toml,uv.lock} \
  scripts/ci/install/{tools.env,python-profiles.json} scripts/operations/k3s-release-tools.sh |
  sha256sum | cut -c 1-16)
name=tools-$pins
installed=$(readlink -- "$directory/tools" || true)
[[ $installed != "$name/tools" ]] || exit 0

new=$directory/$name
rm -rf -- "$new"
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
export UV_CACHE_DIR=$scratch/cache UV_PYTHON_INSTALL_DIR=$new/python
bash scripts/ci/install/install-uv.sh "$scratch/uv"
export PATH="$scratch/uv:$PATH"
uv python install --quiet --no-bin 3.13
python=$(uv python find --managed-python 3.13)
bash scripts/ci/install/install-python-profile.sh \
  --profile release --python "$python" --prefix "$new/tools"
for tool in helm gh; do
  bash scripts/ci/install/install-tool.sh "$tool" "$new/tools/bin"
done
ln -sfn -- "$name/tools" "$directory/tools.new"
mv -fT -- "$directory/tools.new" "$directory/tools"
for old in "$directory"/tools-*; do
  [[ $old == "$new" ]] || rm -rf -- "$old"
done
