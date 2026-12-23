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
# A function that only tests call counts as used above. Look again without the
# tests, for functions, classes and methods. Each name here has a caller that
# Vulture can't see, or a reason to stay.
called_by_name=(
  "create_app"                                                                    # uvicorn --factory in the chart
  "ApplicationMiddleware,handle_exception,post,process_exception,select_renderer" # Django and its REST framework
  "AuditLogHandler,handleError"                                                   # logging
  "do_GET,do_POST,handle_error,log_message,send_error"                            # http.server
  "handle_data,handle_endtag,handle_startendtag,handle_starttag"                  # html.parser
  "http_open,redirect_request"                                                    # urllib.request
  "__getattr__"                                                                   # Python, for a missing name of a module
  "publisher_shape"                                                               # where tests of the shape rules start
  "load_public_entry_config,to_dict"                                              # the old entry profile, which #838 removes next
)
# Vulture ends with 3 if it finds anything, also what the filter drops.
unused=$(
  IFS=,
  python3 -I -B -m vulture src scripts deploy/docker --min-confidence 60 \
    --ignore-decorators "@*_validator" --ignore-names "${called_by_name[*]}" |
    sed -nE '/: unused (class|function|method) /p'
) || [[ $? == 3 ]]
if [[ -n $unused ]]; then
  printf '%s\n' "$unused"
  exit 3
fi
echo "Python unused-code checks passed."
