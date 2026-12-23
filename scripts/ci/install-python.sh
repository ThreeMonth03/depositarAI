#!/usr/bin/env bash
set -euo pipefail
# shellcheck source=scripts/ci/install-common.sh
source "$(dirname -- "${BASH_SOURCE[0]}")/install-common.sh"

prepare_download "$1"
download_verified "$python_url" "$python_sha256" "$scratch/archive"
extract_archive
ln -sfn "python${python_version%.*}" "$scratch/bin/python"
# The toolcache build records a loader search path for GitHub's fixed prefix.
reported=$(LD_LIBRARY_PATH="$scratch/lib" "$scratch/bin/python" --version)
[[ "$reported" == "Python $python_version" ]]
rm -- "$scratch/archive"
cp -a -- "$scratch"/. "$destination/"
printf 'PATH=%s/bin\nLD_LIBRARY_PATH=%s/lib\n' "$destination" "$destination"
