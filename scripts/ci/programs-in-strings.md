# Embedded-program debt baseline

`programs-in-strings.json` tracks Issue #913. CI runs
`make check-embedded-programs` after installing the locked Python lint tools.
To run it locally, activate a Python 3.13 virtual environment with the
repository's pinned uv and run `bash scripts/ci/python-lint.sh install-ci`
before running the make target. The check compares with the merge base of
`origin/main` by default. Set `PROGRAMS_BASE` to use another base ref.

The check examines tracked Python files, shell scripts and all YAML in
`.github/`. A `run` key in unrecognised GitHub YAML fails the check.
Python literals and f-string templates are checked by their decoded
content. Python and shell programs and shell heredocs are reported after
five nonblank lines. YAML `run` blocks are reported after 15 lines in
workflows and five lines in composite actions, including physical lines
in folded blocks. A heredoc can also contain data. The
shell detector looks for common shell markers and heredoc syntax. Short
declarative jq, PromQL and parameterized SQL queries can stay inline.

The baseline uses a repository path, snippet kind and content fingerprint
with an occurrence count. Moving a surrounding line keeps the fingerprint
stable. A second copy within an already-listed file still fails. Remove
the matching entry when extracting a snippet, or lower its count when a
duplicate is removed. If a tool finding disappears, remove its recorded
code and position. CI compares both the occurrences and recorded findings
with the base to enforce shrink-only changes.

Retained Python and shell programs are materialized in a temporary
directory for Python compilation, Ruff and the locked ShellCheck.
They are never executed. Ruff applies the E4, E7, E9, F and B families to the
extracted Python. Some existing fragments rely on names supplied by the
caller. Their existing diagnostics are recorded against the fingerprint.
