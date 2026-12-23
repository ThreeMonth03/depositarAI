#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$project_dir"

# These stdlib overrides must preserve their caller's keyword signature.
# Each waiver applies to one file only; all other files see the same names.
framework_arguments=(
  "src/depositarai/catalog/metadata.py:attrs"
  "src/depositarai/operations/metadata_sync/source.py:req,fp,code,msg,newurl"
  "src/depositarai/reranker/server.py:message,explain,format,args"
  "src/depositarai/transport/http.py:req,msg,newurl"
  "tests/operations/shared/test_runtime_helpers.py:exc_type,exc,traceback"
)
excluded_files=()
for entry in "${framework_arguments[@]}"; do
  excluded_files+=("$project_dir/${entry%%:*}")
done
excluded_paths="$(
  IFS=,
  printf '%s' "${excluded_files[*]}"
)"

python3 -I -B -m vulture src scripts tests deploy/docker \
  --min-confidence 100 --exclude "$excluded_paths"
for entry in "${framework_arguments[@]}"; do
  python3 -I -B -m vulture "${entry%%:*}" \
    --min-confidence 100 --ignore-names "${entry#*:}"
done
echo "Python unused-code checks passed."
