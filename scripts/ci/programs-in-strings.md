# Embedded-program check

The `embedded-programs` lane fails on any program embedded in another file.
Move the program to its own file and call it. To run the check, commit your
work and run `make ci-dev LANES=embedded-programs`.

The check examines tracked Python files, shell scripts and all YAML in
`.github/`. A `run` key in unrecognised GitHub YAML fails the check.
Python literals and f-string templates are checked by their decoded
content. Python and shell programs and shell heredocs are reported after
five nonblank lines. YAML `run` blocks are reported after 15 lines in
workflows and five lines in composite actions, including physical lines
in folded blocks. A heredoc can also contain data. The
shell detector looks for common shell markers and heredoc syntax. Short
declarative jq, PromQL and parameterized SQL queries can stay inline.
