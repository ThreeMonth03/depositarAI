# Copy-paste ratchet

The Duplication workflow runs pinned jscpd on committed files:

| Scope | Formats | Minimum tokens and lines |
| --- | --- | --- |
| `search/`, `scripts/`, `web/src/` | Python, TypeScript, JavaScript, shell and web CSS | 50 tokens, 8 lines |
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

To reproduce CI from the repository root, use Node 24 and Python 3.12 or
later. Commit the source changes first so the check can compare Git trees.

```sh
npm ci --prefix scripts/ci/jscpd --ignore-scripts --no-audit --no-fund
python3 -I -S -B scripts/ci/duplication.py --base origin/main
```

`baseline.json` records the reviewed count of occurrences for each path and
SHA-256 of the matched text after trimming line edges and dropping blank lines.
Existing occurrences can move down or up as unrelated lines change. A pasted
occurrence matching a listed block still fails, including within the same file.
The scope expansion seeds entries for clones already present in the merge base
under the legacy scanner. Once the expanded scanner is on the base branch, CI
rejects new entries and count increases in every scope. After removing a clone,
run the same Python command with `--prune` and commit the baseline diff. Pruning
drops stale occurrences and leaves the clone check active.
