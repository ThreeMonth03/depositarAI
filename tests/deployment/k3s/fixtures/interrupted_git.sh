#!/usr/bin/env bash
# Run Git, and after the step STOP_AFTER kill the calling script, as a stopped
# unit does. Git can leave a lock behind then.
"${REAL_GIT:?}" "$@"
if [[ " $* " == *" ${STOP_AFTER:?} "* ]]; then
  touch checkout.new/.git/index.lock
  kill -9 "$PPID"
fi
