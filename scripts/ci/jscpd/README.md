# Copy-paste ratchet

The Duplication workflow runs pinned jscpd on committed Python, shell and
web sources under `search/`, `scripts/`, and `web/src/`, plus shell scripts in
`deploy/`. It skips tests, fixtures, generated assets and vendored schemas.
The detector checks exact token matches at 50 tokens and eight lines. It
reports repository-relative file names and line ranges for new occurrences
that overlap added lines in `git diff --unified=0 BASE...HEAD`.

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
CI rejects new entries and count increases. After removing a clone, run the
same Python command with `--prune` and commit the baseline diff. Pruning drops
stale occurrences and leaves the clone check active.
