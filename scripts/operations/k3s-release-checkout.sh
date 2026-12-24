#!/usr/bin/env bash
# Run a release as root from a checkout that only root can change.
#   k3s-release-checkout.sh COMMIT REPOSITORY ARGUMENT...
# The unit of the release gets this text from release/start.py. Nothing
# from the commit runs before the check that main contains it.
set -euo pipefail

stop() {
  printf '%s\n' "$1" >&2
  exit 1
}

commit=$1 repository=$2
shift 2
if [[ $1 != --pull-only ]]; then
  root=$3
  [[ $1 != --only-given ]] || root=$4
  # The refresh takes the same lock. The dot accepts nothing but a folder.
  exec {lock}< "$root/."
  flock --timeout=20 "$lock" ||
    stop "The refresh probably runs: $root stays locked."
fi
cd -- "${STATE_DIRECTORY:?}"
not_on_main='Check out a commit of origin/main first.'
if [[ ! -d $commit ]]; then
  # Only a complete checkout gets its name, so the next start can use it.
  rm -rf -- checkout.new
  git clone --quiet --no-tags --single-branch --branch main "$repository" checkout.new
  git -C checkout.new checkout --quiet --detach "$commit" || stop "$not_on_main"
  mv -- checkout.new "$commit"
fi
cd -- "$commit"
git fetch --quiet --no-tags "$repository" +refs/heads/main:refs/remotes/origin/main
git merge-base --is-ancestor "$commit" refs/remotes/origin/main || stop "$not_on_main"
bash scripts/operations/k3s-release-tools.sh "$STATE_DIRECTORY"
export PATH="$STATE_DIRECTORY/tools/bin:/usr/local/bin:/usr/bin"
exec bash scripts/operations/k3s-release.sh "$@"
