# Copy-paste ratchet

The Duplication workflow runs pinned jscpd on committed files:

| Scope | Formats | Minimum tokens and lines |
| --- | --- | --- |
| `src/depositarai/`, `scripts/`, `web/src/` | Python, TypeScript, JavaScript, shell and web CSS | 50 tokens, 8 lines |
| `.github/`, `deploy/` | YAML, including workflows, composite actions, Compose and Helm YAML templates | 50 tokens, 8 lines |
| `deploy/` | Shell | 50 tokens, 8 lines |
| Repository | `Dockerfile`, `*.Dockerfile`, `Dockerfile.*` (excluding ignore files) | 50 tokens, 8 lines |
| `tests/`, `web/tests/`, `web/acceptance/`, and tests in `web/src/` | Python in `tests/`, TypeScript and TSX in the web scopes | 100 tokens, 16 lines |

The test pass compares tests with one another and uses the higher minimums to
filter short fixture setup. Fixture directories, generated assets, vendored
files, schemas, Helm `.tpl` helpers and Markdown are outside the scan. jscpd
reads Helm YAML as source text before rendering.

The detector checks exact token matches. It reports repository-relative file
names and line ranges for new occurrences that overlap added lines in
`git diff --unified=0 BASE...HEAD`.

To run the check, commit your work and run `make ci-dev LANES=duplication`.

jscpd can't find two functions that do the same job in other words. For
those, the lane prints a separate list, which never fails. The
[development guide](../../../../docs/guide/development.md) explains it.

The check scans the merge base too and compares the number of occurrences for
each path and SHA-256 of the matched text, after trimming line edges and
dropping blank lines. An occurrence that the merge base already has can move
down or up as unrelated lines change, and it follows its file through a Git
rename. A pasted occurrence fails even when it matches an inherited block in
the same file, and removing one clone makes no room for another. A missing
merge base fails. On a clean checkout of `main` compared with itself, no line
is added and nothing can fail.
