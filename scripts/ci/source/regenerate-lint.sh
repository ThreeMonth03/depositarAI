#!/usr/bin/env bash
# Apply a changed rule of Ruff, ESLint or Prettier to the whole repository.
set -euo pipefail

status=$(git status --porcelain)
if [[ -n "$status" ]]; then
  echo 'Start regeneration from a clean checkout of the policy commit.' >&2
  exit 2
fi

npm --prefix web ls --depth=0 eslint eslint-plugin-simple-import-sort prettier > /dev/null
ruff check --fix-only --no-unsafe-fixes
bash scripts/ci/source/format.sh
ruff check

cd web
npm run lint:eslint -- --fix --fix-type layout
git diff --relative --name-only -z -- '*.js' '*.mjs' '*.ts' '*.tsx' |
  xargs -0 -r ./node_modules/.bin/prettier --write --
