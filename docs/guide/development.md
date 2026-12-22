# Development

Run these commands from the repository root unless a command changes the
working directory. Find the component that owns the behavior, run targeted
checks first, and then run the affected CI gates. Documentation and structural
cleanup can usually be checked without starting a model.

## Set up the Python checkout

With Python 3.12 or newer, create and activate a virtual environment outside
the repository. From the repository root, install the current checkout.

```sh
python3 -m venv /absolute/private/depositarai-dev
. /absolute/private/depositarai-dev/bin/activate
bash scripts/ci/install-uv.sh "$VIRTUAL_ENV/bin"
bash scripts/ci/install-python-profile.sh --profile build-backend \
  --python "$VIRTUAL_ENV/bin/python" --prefix "$VIRTUAL_ENV"
bash scripts/ci/install-checkout-tests.sh --editable "$VIRTUAL_ENV/bin/python" .
```

Install runtime and test dependencies from the existing service locks for
the checks you run. Use the editable environment for console commands such
as `depositarai --help` and `check-search-quality --help`. Pinned operator
and image launchers continue to use their own source trees.

## Find the relevant source and tests

Follow the [code map](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/CODE_MAP.md)
to follow a query from the browser to ranked results and an AI overview,
then trace how the serving catalog is built and refreshed.

| Change | Source | Tests |
|---|---|---|
| Search page, presentation, and copy | `web/src/main.tsx` and result and progress components | Playwright specs in `web/tests/` |
| Browser access, search sessions, and error recovery | `web/src/search/session.ts` | Playwright specs in `web/tests/` |
| BFF sessions, identity, and the private API client | `search/web/` | BFF tests in `tests/website_backend/` |
| Django and DRF settings, async HTTP, and service lifecycle | `search/http/` | `tests/http/test_http_application.py` |
| Multi-turn search, time, and calendars | `search/api/conversation/`, `search/planning/` | Conversation tests in `tests/api/conversation/` |
| OpenSearch filtering, reciprocal rank fusion, and reranking | `search/api/retrieval/` | Retrieval tests in `tests/api/retrieval/` |
| Offline quality plan contracts and reply validation | `search/quality/` | `tests/quality/` |
| Shared API settings, admission, and worker boundaries | `search/api/shared/` | API and worker tests in `tests/api/shared/` |
| Offline metadata normalization and bundle building | `search/catalog/build/` | Bundle tests in `tests/catalog/` |
| Archived data and shared embedding contracts | `search/catalog/` | Catalog tests in `tests/catalog/` |
| Product CLI, arguments, and exit codes | `search/operations/cli.py` | CLI tests in `tests/operations/` |
| Metadata, catalog, and deployment operations | `search/operations/` | `tests/{operations,catalog,deployment}/` |
| Compose, images, and versioned configuration examples | `deploy/` | `tests/deployment/`, `tests/integration/` |
| Handbook | `docs/guide/` | [MkDocs strict build](#preview-handbook) |

`scripts/depositarai.py` is the product CLI entry point.
`search.operations.cli` owns argument parsing, dispatch, diagnostics, and
exit codes. CLI tests import that module directly. Command-specific domains
load after dispatch. `--help` can run without loading product configuration
or deployment controllers. Keep configuration, data preparation, and
deployment policy in their respective operations domains.

Run the metadata builder with `python3 -m search.catalog.build` to create
archived data from an existing snapshot. Separate modules own normalization,
snapshot I/O, output publication, and source identity. Keep downloads, TTL
caching, and diff reports in `search/operations/metadata/`, and the archive
reader in `search/catalog/bundle.py`.

In the frontend, `useSearchSession` owns access checks, session versions,
search messages, expiry, and reset. `main.tsx` renders the search interface
and messages. `web/src/api.ts` owns HTTP types, transport, and error
classification. Use the shared session state when changing interactions.

Keep operational controllers out of request handling. Shared HTTP and JSON
modules should be independent of the application, models, and deployment
controllers. Use `__init__.py` for documentation and keep service startup and
secret access out of imports. When moving modules, update callers and remove
the old entry points.

HTTP views use Django REST Framework and call async services through ADRF.
Keep shared HTTP settings in `search/http/` and use the existing Pydantic
contracts for input validation. The edge authenticates public visitors and the
BFF owns search sessions. The service currently needs no Django account
tables, ORM, or migrations.

## Check your changes

From a clean checkout, use `make ci-dev` to run the offline checks selected
by `scripts/ci/jobs.toml`. These include the unit suite, the host contracts
and test-tier guard, the host runtime tests that can run without a Docker
daemon, and the API image selection used by `make test-api`.

```sh
make ci-dev
make ci-dev CI_DEV_BASE=origin/main
```

The default comparison uses the merge base with `origin/main`. Check runs
use an offline container and a read-only lock environment. Before starting
the checks, `make ci-dev` pulls the published Linux amd64 CI image for the
checkout's image key and pins it by its registry manifest digest. If the
registry reports that the recipe tag is absent, prepare the local fallback
with `bash scripts/ci/ci-image.sh build`.

The first run for a new environment key downloads the locked dependencies
and fixture assets into a private cache under `/var/tmp` before running
checks. Set `CI_IMAGE_CACHE` to use a different location on local disk. The
receipt under `/var/tmp` records the source and environment identities, lane
results, and checks deferred to hosted CI.
The receipt is advisory because workers share the same host account.

`make ci-dev` admits two concurrent runs per account on the host by default,
shared across worktrees. Set `CI_DEV_SLOTS` to an integer from 1 to 4, for
example `make ci-dev CI_DEV_SLOTS=4`, and use the same value for concurrent runs.
A waiting run reports the slot holders' process IDs and worktrees, plus its
elapsed wait. The kernel releases a slot when the run exits, including after
a crash. The Dec 18 load test passed at both two and four concurrent runs.
From two to four, passing throughput rose from 69 to 96 runs per hour and
median run time rose from 104 to 149 seconds. [Load test results](https://github.com/ThreeMonth03/depositarAI/issues/975#issuecomment-7836630542)

The single hosted run when the coordinator marks the draft ready verifies
container lanes, including image builds and scans and Compose-backed website
suites. If a live-test lease blocks container starts, run the relevant
non-container checks natively against the exact tree. The lab machine can
provide optional overflow for `make ci-dev` when it is free from training
and the development host has no available slot or a lease blocks starts.

### Compare local and hosted CI receipts

Run parity from a checkout that contains the receipt's commit. Use Python
3.11 or newer and authenticated `gh` for a GitHub Actions run ID. For a full
`main` push, check out the run's exact commit and use its `before` SHA as
`BASE_SHA`. Set `CI_FULL_MAIN=true` to select the full push graph locally.
Use the hosted event and comparison base for the local run. Set
`LOCAL_RECEIPT` to the receipt path printed by `make ci-dev`.

```sh
CI_FULL_MAIN=true make ci-dev CI_DEV_EVENT=push CI_DEV_BASE="$BASE_SHA"
python3 -B -m scripts.ci.ci_parity "$LOCAL_RECEIPT" --run-id "$RUN_ID" --attempt "$RUN_ATTEMPT"
```

To compare extracted artifacts offline, use `--hosted-dir "$ARTIFACT_DIR"`
in place of `--run-id`. Keep each artifact's `receipt.json` in its own
directory. The tool reads the manifest at the recorded commit, compares the
source and environment identities and checks that every migrated Docker-free
ID ran on both sides. The dispatcher records the shell argv, test suites,
selected environment inputs and lock environment key at execution. Declared
local command and suite variants are checked against their own manifest
entries. The table lists hosted-only IDs separately. A failure on both
sides appears as `local fail, hosted fail` and exits unsuccessfully. Keep
receipts private and record a sanitized summary.

Both sides record the published registry manifest digest. A local build of
an unpublished recipe can still produce a receipt for readiness. An
unpublished image or a receipt without recorded dispatch evidence triggers
the full post-merge run.

Before reducing post-merge CI, record two consecutive comparable `main`
pushes on which every selected non-container ID passes locally and on hosted
CI, with matching commit, tree, image key, environment key and lock digests
for each pair. Coverage must include every selected non-container ID before
the reduction. Also record a deliberately failing fixture tree that fails
the same check on both sides. Cite this evidence in a separate change that
makes each post-merge run verify the merge tree against the PR head tree
tested at ready, then run only the light and `main`-only jobs. Keep the full
graph on a nightly schedule, including image builds and vulnerability scans.
Keep the hosted container lanes at ready for PRs that change Dockerfiles or
image inputs.

### Restore reduced post-merge CI

The merge helper compares the passing local receipt for the approved tree
and base with artifacts from the exact ready workflow attempts. GitHub's
synthetic PR merge commit can have a different SHA for the same tree.
Declared local command variants, hosted-only checks, and scope skips
retain their manifest semantics.

A `main` push gets the light run only when `CI_RECEIPT_DIVERGENCE` is
absent and the merged PR head has a successful `ci/receipt-parity` status
that matches this squash commit's `CI-Receipt-Parity` trailer and base.
`scripts/ci/verify_main_tree.py` makes this choice. Every other push runs
the full CI, dependency audit, observability and image scan graph. That
includes merges from the GitHub UI, direct CLI merges, reverts, and pushes
with missing or failed parity evidence. Any value of the variable, including
an empty value, counts as present. The tree proof runs in both modes.

A PR that the helper rebased onto a newer `main` can still get the light
run by reusing the approved head's receipt. The helper carries the receipt
only when the hosted results for the rebased head agree with it. On the
push, the verifier checks the values in the trailer against its own Git
checkout:

- The approved head's tree is the receipt's tree, and the squash commit's
  tree is the rebased tree.
- The old base is the merge base of the approved head and the new base. The
  new base is the squash commit's parent.
- The PR's diff is identical before and after the rebase, including file
  modes and binary files.
- No commit between the two bases changed a PR file, even if a later commit
  restored it. The base commits also left shared CI inputs untouched. This
  covers root files, top-level dot paths, `conftest.py`, `*.config.*`,
  `tsconfig*.json`, package manifests, lock files, and anything under
  `dependencies/`, `deploy/docker/ci/` or `scripts/ci/`, including the lane
  manifest. The refusal names the matching rule and path.

The helper runs the merge base, diff and base commit checks before it
posts the status. These checks exist because the receipt tested the approved
tree, not the merged one. It stands for the merged tree only when the PR's
change is identical and the base changed neither the PR's files nor the
shared CI inputs. For a carried receipt, the trailer records a random proof
ID, the approved head, both trees and both bases. The status stores a SHA-256
hash of that value, so an edited trailer no longer matches it.

For each divergence, the helper appends the PR, head and differing checks
to tracking Issue #975, then sets `CI_RECEIPT_DIVERGENCE` to the comment ID
before squashing. The helper confirms the write and leaves the switch set
on subsequent matching comparisons. A failed write holds the merge.
Image digest, environment key and lock digest mismatches count as
divergences for carried receipts as well.
Comparisons use the exact hosted run attempt. A partial rerun can leave
receipts in an earlier attempt and trigger the full graph.

After fixing the divergence, run the clear command from a worktree of the
coordinator's shared clone. It takes the merge lock and checks the latest
nightly or full push workflow results on the supplied current main SHA.
For a push, it also checks Main push. It verifies that the required jobs
ran, rechecks the main SHA and switch, and records the clear on the tracking
Issue.

```sh
python3 scripts/ci/merge_pr.py --clear-divergence "$MAIN_SHA"
```

### Set up pre-commit

Create a lint environment outside the checkout with Python 3.11 or newer.
Set `LINT_ENV` to its absolute path and run these commands from the checkout.

```sh
python3 -m venv "$LINT_ENV"
. "$LINT_ENV/bin/activate"
bash scripts/ci/install-uv.sh "$VIRTUAL_ENV/bin"
bash scripts/ci/install-python-profile.sh --profile lint-ci \
  --python "$(command -v python3)" --prefix "$VIRTUAL_ENV"
pre-commit install
```

Keep the environment active when committing or running pre-commit. Update it
with the same installer when the lock changes. The hooks check changed Python
files using the same locked Ruff and read-only commands as CI. Before marking
a PR ready, run `pre-commit run --from-ref origin/main --to-ref HEAD` and
`make ci-dev`.

### Run individual checks

Run the pull request's source-only checks from the repository root with
`make static`. CI calls the same `static-*` targets in separate jobs. Use
`make -k static` to continue independent checks after a failure.

Prepare the same tools and inputs as CI before running the target:

- Activate the Python 3.13 checkout and type-check environment from the
  commands below. Use the pinned uv release and run
  `bash scripts/ci/install-static-linters.sh "$VIRTUAL_ENV/bin"` for Hadolint,
  actionlint and reviewdog. The Python lock includes ShellCheck, yamllint
  and zizmor.
- With Node 24.24.0 on `PATH`, run `bash scripts/ci/install-npm.sh web` and
  `bash scripts/ci/install-npm.sh scripts/ci/jscpd` from the repository root.
- Set `DOCS_PYTHON` to the interpreter for the separate locked handbook
  environment described under [Preview the handbook](#preview-handbook).
- Put the verified Helm, kubeconform and Trivy versions on `PATH`. Set
  `K3S_STAGING_SCHEMAS` to the directory containing the two verified staging
  schemas. Use the pins in the `k3s-offline` and `image-policy` jobs in
  `.github/workflows/ci.yml`. Set `GITLEAKS_BINARY` to the verified scanner
  from the pin in `scripts/ci/install-gitleaks.sh`, or put it on `PATH`.

Commit the changes before scanning the diff and packaging source. By default
the diff checks compare `HEAD` with the merge base of `origin/main`. To
reproduce CI, use the same checkout and set `BASE_SHA` to the event's base
commit. The duplication workflow checks the PR head. The other workflows
check GitHub's PR merge commit. Set `PR_EVENT` to a local JSON file containing
`pull_request.body` and the PR metadata to run the work-description validator.
Without an event, the target runs the validator's fixture tests and the
added-lines scan.

Run `make static-duplication` to check new copies of code on added lines.
The pinned detector covers production Python, JavaScript, TypeScript and shell,
CSS under `web/src/`, YAML under `.github/` and `deploy/` (including Helm YAML
templates), and Dockerfiles. Production code uses a minimum of 50 tokens and
8 lines. Python and web TypeScript tests run in a separate pass at 100 tokens
and 16 lines to filter out short fixture setup. See the
[copy-paste ratchet guide](https://github.com/ThreeMonth03/depositarAI/blob/main/scripts/ci/jscpd/README.md)
for the exact scopes and how to prune the baseline after removing clones.

Run the tests that directly cover your change. For example, test import
boundaries without starting services.

```sh
python3 -B -m unittest tests.deployment.test_product_module_boundaries -v
```

Use four spaces, double quotes, and Ruff's 79-character line limit for Python.
Format only files affected by your change. The `lint` group pins Ruff and
Vulture. With the pinned tools installed, run
`make lint` and `make format` as needed. These commands load
`ruff.toml` explicitly to keep Ruff’s existing target defaults. Run
`bash scripts/ci/python-lint.sh install-ci` in a virtual environment to
install the additional tools from the `lint-ci` group.
Then run `lint-imports --no-cache` to check the dependency contracts in
`pyproject.toml`.

Ruff sorts Python imports. For files covered by the legacy Compose source
pin, CI checks changed import lines without requiring unrelated reordering.

Ruff checks unused imports and locals. Vulture checks high-confidence unused
parameters and unreachable code. With the test lock installed, you can run
`bash scripts/ci/python-unused.sh` as CI does. Before deleting a module,
check cross-module entry points, dynamic registrations, test references,
product callers, CLI commands, Docker inputs, and operations guides. Static
analysis sees only some of these uses.

Run Python type checking in a Python 3.13 virtual environment with the
checkout test and type-check groups installed. Install pinned uv in the
activated environment as shown below.

```sh
bash scripts/ci/install-python-profile.sh --profile checkout-typecheck \
  --python "$(command -v python)" --prefix "$VIRTUAL_ENV"
make typecheck
```

Basedpyright checks `search/` and `scripts/`, excluding tests. The offline
evaluation package and the strict modules in `pyproject.toml` start without
baseline entries. When you fix a recorded error, prune the baseline and
commit the resulting deletions. CI checks for new diagnostics, stale
entries, and growth relative to the base commit.

```sh
basedpyright --threads 1 --baselinemode=auto \
  --pythonpath "$(command -v python3)"
```

Use Node 24 for local website format, lint, and build checks. ESLint checks
the ordering of imports and exports. Apply its fixes to changed files with
`npx eslint --fix` before running the formatter.

To regenerate the mechanical lint changes from a clean policy commit, activate
the locked Python lint environment and use the CI version of Node. Run
`bash scripts/ci/install-npm.sh web` followed by `make regenerate-lint`.
Review the resulting diff before committing it.

```sh
bash scripts/ci/install-npm.sh web
cd web
npm run format:check
npm run lint
npm run build
cd ..
```

Install the locked test dependencies in the editable checkout’s virtual
environment. Use Python 3.13 on Linux x86-64 to match the locked wheels.

```sh
bash scripts/ci/install-uv.sh "$VIRTUAL_ENV/bin"
bash scripts/ci/install-python-profile.sh --profile checkout \
  --python "$(command -v python)" --prefix "$VIRTUAL_ENV"
bash scripts/ci/install-checkout-tests.sh --editable "$(command -v python)" .
make test
```

| Command | Checks |
| --- | --- |
| `make test` | Fast Python unit tests, with no Docker. |
| `make test-integration` | Checkout contracts, catalog Compose validation and runtime fixtures. |
| `make test-image` | Verify the API images, then run the API code tests using those images. |
| `make test-web` | Website contracts, lint, build, OSS gateway, Redis and browser fixtures. |
| `make lint` | Pinned Python lint, formatter and unused-code checks. |
| `make ci` | All five local targets. |

The integration, image and website targets require Docker and Compose.
CI invokes the same targets and passes `SUITE` for its existing shards.
To run the API stages separately on the same Docker engine, capture the two
image IDs from verification and pass them to the code tests:

```sh
image_ids=$(make -s verify-api-images) &&
  API_IMAGE_IDS="$image_ids" make test-api
```

`make test-integration SUITE=core-offline` and `SUITE=contracts` use
pytest-xdist with up to four available CPUs. In `make ci-dev`, each suite
defaults to half the available CPUs, rounded up, within the same cap.
Set `PYTEST_WORKERS` when invoking a suite directly to choose a worker
count within that cap or use `0` for a serial run.

Put Python tests in the subject folders under `tests/` and shared helpers
in `tests/support/`. Catalog, metadata sync, and deployment use top-level
subject folders. Browser tests live with their npm package under `web/`.

In each pytest module, import `pytest` and set `pytestmark = pytest.mark.unit`
at module scope for fast checkout tests. Choose `integration`, `image`, or
`web` for the other tiers. Use a `pytestmark` list when the module also needs
fixture or shard markers. Declare exactly one tier in the module and keep
tier markers off individual tests. Update newly added test modules when you
rebase a PR onto a `main` that enforces explicit tiers. CI also checks that
every module collects and each test belongs to a profile.

The unit lane also checks that the API image's pytest selections collect
with web-only Python packages blocked.

To verify the test-tree migration, use the same pinned Python environment
in both worktrees. From the new checkout root, set `base_checkout` to the
absolute path of the base worktree and run:

```sh
collector="$PWD/scripts/ci/collect_test_tree.py"
proof_dir=$(mktemp -d)
run_id=${proof_dir##*/}
(cd "$base_checkout" &&
  python "$collector" "$proof_dir/before.tsv" --run-id "$run_id") &&
  python "$collector" "$proof_dir/after.tsv" --run-id "$run_id" &&
  python -m scripts.ci.compare_test_tree \
    "$proof_dir/before.tsv" "$proof_dir/after.tsv" --run-id "$run_id"
```

The collector records Python selections and skips declared at collection.
Use a fresh run ID for each comparison. The comparator requires both manifests
to start with a `run_id` row carrying that ID, followed by the columns
`tier`, `job`, `profile`, `status`, and `test_id`. It counts repeated
executions per profile and normalizes relocated Python paths through the
[test path map](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/test-tree-paths.tsv).
The inventory covers selection parity. Execution parity requires outcomes
from both matching CI runs, including runtime skips.

For candidate search evaluation, use the release on the k3s test site.
Replay saved captures with the
[offline quality tools](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/SEARCH_QUALITY.md#合併多批擷取).

When adding or moving runtime modules, check source inputs, Docker `COPY`,
per-image ignore files, and imports inside the target images. Keep host
operator and test helpers out of serving images. If you change catalog data
formats, projections, or vector recipes, check existing catalog
compatibility. The retiring Compose bootstrap uses the legacy source pin.
The k3s refresh encodes `RECIPE_VERSION` in the existing manifest producer
identity and requires that version when loading a candidate for staging. A
version change stages a new slot even when the dataset diff is empty. Legacy
bundles count as version 0.

Refresh reuses a document's stored vectors only when the embedding model reference, the model digest and the hash of the document template and chunk settings all match, and the document's title and content are unchanged. A bundle written before this check has no recorded identity, so the first refresh treats it as the current identity and records it in the bundle it writes. Refresh stops before it retires any slot when the model or template differs from the active bundle, and it stops when more than 5% of documents need new vectors. An intended model or template change has no in-place path yet: it needs the [full rebuild from empty storage](operations.md#k3s-catalog-bootstrap), which also resets sessions.

The previous release's API can read these bundles after a Helm rollback.
Keep the sealed file and manifest shapes and the reader's source-derived
validation compatible when changing the writer.

The PR gate compares the offline sample's output with the digest recorded in
`search/catalog/build/identity.py`. The sample covers CSV and PDF profiles,
extension evidence, date ranges, inferred labels, geometry limits and
fallback, and text near the aggregate projection limit. It runs the builder
and reader, OpenSearch projection and schema, chunking, embedding request
encoding, and the writer with fixture vectors. The gate also requires a version
bump for changes to the OpenSearch dictionaries, `opensearch.yml`, or base
image reference. Query-only behavior and editorial Python and Dockerfile
edits can keep the current version.

For an intentional recipe change, increment `RECIPE_VERSION` and run
`python3 -B -m scripts.ci.catalog_recipe_output` to compute the new digest.
Review the output change before replacing `SAMPLE_SHA256`. Verify full-bundle
parity or describe intended differences in the PR.

### Python coverage

Full PR runs combine line coverage from the checkout unit and integration jobs.
Open the CI run summary for total coverage and the percentage of executable
changed lines covered. The run also provides a Cobertura XML artifact. The
report has no minimum coverage threshold.

To collect coverage locally, set `COVERAGE_FILE` to a path outside the
checkout, then use the same Make targets. Combine the data from the tests
you ran before reporting it.

```sh
export COVERAGE_FILE=/absolute/private/coverage
make test
python -m coverage combine
python -m coverage report
```

## CI scope

Repository workflow jobs are skipped while a PR is in draft. Use
[Check your changes](#check-your-changes) to run `make static` and the
affected tests locally. Once those pass, marking the PR ready for review
emits the `ready_for_review` event and starts the applicable hosted checks
on the same commit.

Later pushes to ready PRs, pushes to `main`, and manual CI runs also
trigger CI. A newer run cancels an in-progress run for the same ref.

On ready PRs, `scripts/ci/changed-scope.py`
can skip specialized website steps when the entire diff is limited to
documentation under `docs/`, `README.md`, or content edits to these tests.

- `tests/ci/test_python_lint_gate.py`
- `tests/deployment/test_product_module_boundaries.py`

The lint and core host gates cover these tests.
Before adding a path, check that the website runner, Dockerfiles, and
production code do not reference it. Use the exact path. The website and
aggregate jobs still report their status when steps are skipped.

Eligible test edits preserve an existing regular file with mode `100644`.
Additions, deletions, moves, mode or type changes, symlinks, empty diffs,
non-PR events, missing or mismatched SHAs, invalid diffs, and unknown paths
all keep the full workflow. A change to the classifier itself runs the full
workflow. Measure the time savings on a later fixture-only PR.

### Coordinator merge helper

```sh
python3 -B scripts/ci/merge_pr.py NUMBER@HEADSHA [NUMBER@HEADSHA ...]
```

Use this command from a trusted clone with Python 3.11 or newer and
authenticated GitHub CLI. Pass one approved PR or a batch in merge order.
Use the full 40-character hexadecimal SHA you reviewed for each PR. If a PR's
live head differs when its turn comes, the helper stops processing that PR
before rebasing, marking it ready, or merging it.
Share one clone for the queue lock and coordinate edits and reruns.
The helper checks that the repository owner wrote the PR, then its labels,
contribution body and GitHub's closing references against standalone
`Closes #123` lines in the Issue section. It refuses third-party PRs,
Dependabot included; the maintainer handles those.

Before rebasing and again before squashing, the helper looks for the latest
success, failure, or timeout from a push or scheduled run on `main` for each
workflow in `scripts/ci/main-workflows.json`. For the newest 100 runs per event
type, it checks runs from newest to oldest and walks back through earlier
attempts when the latest attempt is inconclusive. If that page yields no
decisive result, it looks for older runs whose latest attempt is decisive.
A failure or timeout holds the PR with `main_red` and the failing run URLs
in the JSON `runs` list. The PR that restores `main` may carry
`status:fixes-main` to bypass this gate.
Keep that list and the alert workflow's trigger in sync with required jobs
when branch protection changes.

Use the helper to mark a draft ready. It requires a passing `make ci-dev`
receipt for the exact head tree and current comparison base. If the helper
publishes a rebased draft and reports a missing receipt, fetch that draft
head from the JSON `head` field and run `make ci-dev` in the worker checkout.
Review the new head and pass its SHA when you repeat the merge command. The
receipt is advisory because workers and the coordinator share the same account.

A ready PR can rebase onto current `main` using its readiness approval.
The helper compares the stable Git patch ID and the set of changed paths
between each head and its merge base. When both match, the helper pushes
the rebased head with a lease and waits for its hosted checks. A difference
returns code 2 with `receipt_stale_after_rebase` before publishing the
rebase. Return the PR to draft before preparing and checking a changed patch.
If the helper pushes a rebase and you need to retry a ready PR, pass the
SHA from its JSON `head` field. The patch ID and changed paths have already
been checked, so you can reuse the review. For any other head change, review
the new head and run local CI before retrying with its SHA.

After the required hosted checks on the verified head pass, the helper
looks for parity evidence, pins the squash merge to that head SHA, and
confirms the merge tree. It uses a fresh receipt for the new tree and base
when one exists. For a `base_only_rebase` without one, it tries to carry the
approved head's receipt as described in
[Restore reduced post-merge CI](#restore-reduced-post-merge-ci). A ready PR
merges without a fresh receipt, so the `make ci-dev` command that the helper
prints after a rebase is optional. Run it when the base changed a PR file or
a shared CI input, because the helper then refuses the carry. The evidence
decides how the push to `main` runs:

- Evidence that agrees with the hosted results adds the `CI-Receipt-Parity`
  trailer, so the push can get the light run.
- A missing receipt, a refused carry, or a carried receipt that disagrees
  with the hosted results gets a failed `ci/receipt-parity` status and no
  trailer. The helper prints the reason, and that push runs the full graph.
  No divergence is recorded, because only a receipt for the merged tree can
  show one.
- A receipt for the merged tree that disagrees with the hosted results
  records a divergence before the squash.

The JSON line for each PR records `patch_id_before` and `patch_id_after` as
they become available. `receipt_divergence` lists what differed when the
helper records a divergence and is empty otherwise. `receipt_basis` is
`head` when the helper checks a draft receipt or the ready head is already
current. A ready PR rebased with the same change reports `base_only_rebase`.

After merging, verify the closing references and the merge commit's workflow
results. Check the results for that exact commit SHA and confirm the required
workflows that run on `main` have passed.

The batch continues after a refusal or failure, then exits with the first
nonzero result or 0 when all PRs merge.

| Code | Result |
| --- | --- |
| 0 | Merged and tree verified |
| 1 | A required hosted check failed |
| 2 | Invalid usage, gate refusal, or merge verification failure |
| 3 | Rebase conflict, with the branch untouched |
| 5 | `main_red`. Hold the PR until the required workflows recover |

### Dependency security updates

Dependabot opens security PRs when supported advisories have a patched
version. Scheduled version updates run monthly and open up to one grouped
PR per ecosystem for npm, GitHub Actions, Docker base images, and Python.
Security PRs run independently of that schedule. See the configured
directories and job logs in [Dependency graph → Dependabot](https://github.com/ThreeMonth03/depositarAI/network/updates).

| Dependency files | Pins | Update route |
| --- | --- | --- |
| `web/package.json`, `web/package-lock.json` | Direct versions, resolved transitive versions and npm integrity hashes | Dependabot (`npm`) |
| `.github/workflows/`, `.github/actions/` | External `uses:` entries pinned to full commit SHAs | Dependabot (`github-actions`) |
| `deploy/docker/*/Dockerfile` | Base tags and digests in literal `FROM` lines | Dependabot (`docker`) covers every Dockerfile directory. |
| `deploy/k3s/chart/workloads.yaml`, `deploy/k3s/gpu/device-plugin.yaml`, `deploy/charts/observability/values.yaml`, catalog env defaults and edge Compose JSON | Upstream image tags and SHA-256 digests. Built product image digests are supplied with the release. | Update matching pins together in the monthly review. |
| `dependencies/pyproject.toml`, `dependencies/uv.lock` | Exact Python package versions and SHA-256 artifact hashes. Groups bind each consumer to its interpreter and platform, including the reranker base and the handbook's hashed jieba source exception. | Dependabot (`uv`). Keep hash-checked installs. |
| `scripts/ci/install-*.sh` and inline CI downloads | Compose, Gitleaks, Hadolint, actionlint, reviewdog, Docker Engine/CLI, containerd, Trivy, Helm and uv versions with SHA-256 checksums. CI also pins runner images by digest. | Review monthly. Change the version and matching upstream checksum or digest together. |

Use one literal base declaration per Dockerfile, such as
`FROM example.test/image:1.0@sha256:<digest> AS example-base`, and refer to
`example-base` in later stages. Python uses
`search.operations.dockerfile.base(path, alias)` to resolve the pin. Keep the
pinned frontend directive and `# check=error=true` at the top. The release
planner validates the declared base aliases and the sources of `COPY` and
`ADD` against the committed context inventory before sealing it.

Review the extractor's Maven URL/checksum pairs and the API image's exact apt
package versions when refreshing those images. Keep deployed model and data
digests tied to their release inputs. Trivy scans Python and OS packages in
container images. Use its findings to prioritize fixes between monthly runs.

The coordinator reviews dependency PRs, adds the Issue, Motivation, Method
and Results sections, and verifies the normal PR checks. npm development
tooling, Actions and docs, test or lint dependency updates can merge after
review and green CI. Image or model runtime changes, including reranker
dependencies, also require test-site acceptance before merge. Follow
[AGENTS.md](https://github.com/ThreeMonth03/depositarAI/blob/main/AGENTS.md)
for handling and link [#811](https://github.com/ThreeMonth03/depositarAI/issues/811)
for security updates or [#894](https://github.com/ThreeMonth03/depositarAI/issues/894)
for scheduled updates.

### Container image scanning

Container image scanning starts when a PR is marked ready for review or
when a ready PR is opened, reopened, or updated. Trivy compares the GitHub
merge preview with the PR base. CI builds
or scans images when their inputs change, including the Dockerfile, effective
build context, dependency locks, or image digests in deployment charts.
Frontend assets packaged into the website image can trigger a `web-nginx`
build. Website tests and handbook edits alone do not rebuild the image.
Changes to the scan workflow, scanner tools, scope rules, or exceptions
trigger a full scan, as does an unavailable or untrusted diff.

Pushes to `main`, the nightly run at 05:31 UTC, and manual runs scan all 14
images. Same-repository PRs upload empty SARIF entries for skipped categories
using their existing category IDs, including the reranker shards. A full
scan publishes its actual findings. See the
[GitHub SARIF category documentation](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file#uploading-more-than-one-sarif-file-for-a-commit).

The extractor build retries Maven connection errors and checksum failures
during download. Each JAR must match its pinned Dockerfile SHA-256 before it
enters the classpath. Build steps for compilation and runtime remain offline.

### Python dependency lock

`dependencies/pyproject.toml` holds separate groups for the API, website,
reranker, handbook, lint, checkout tests, type checking, coverage reporting
and dependency auditing. The handbook group requires Python 3.10 or newer.
Standalone lint also supports Python 3.9. Install the pinned uv release with
`scripts/ci/install-uv.sh` and run `uv lock --project dependencies` after
editing the group pins. CI runs `uv lock --check --project dependencies`.

Use `scripts/ci/install-python-profile.sh` to install a named Python profile
with the pinned uv. The installer checks the interpreter, exports the locked
groups, requires hashes and verifies the installed versions. The handbook
profile installs the locked build backend and builds only jieba from source. Reranker installs only its supplemental packages. The other
reranker packages are inherited from its pinned CUDA/PyTorch base. Review
updates to Transformers, Tokenizers and Hugging Face Hub together.

Use the shared npm installer for both Node lock scopes, and
`scripts/ci/install-common.sh` for verified standalone tool downloads.
`make static-lint` checks for direct install and download commands in tracked
source and shell examples. Each entry in
`scripts/ci/remaining-install-sites.json` records the file, command,
fingerprint, occurrence count and #1019 removal phase. Delete its entry or
decrease its count when you remove a retained command.

Run the Python vulnerability gate locally with Python 3.13 on Linux x86-64:

```sh
bash scripts/ci/python-audit.sh
```

The script installs only the audit tools from the lock. It exports the
handbook and other groups offline and passes both exports to pip-audit
without installing the packages under audit. Installation on a cold cache
and advisory lookups need network access. The gate reports every finding
and blocks findings without an active acceptance in
`scripts/ci/python-audit-allowlist.json`. Bind temporary acceptances to the
exact package version and advisory. Record the owner, tracking Issue,
reason, UTC review date and UTC expiry date within 30 days of review. CI
fails on the expiry date. Renew only after recording a fresh review on the
tracking Issue. Remove acceptances as soon as their findings clear.

For a container base bump, review the release recipe and update its
reviewed source hashes before test-site acceptance.

<a id="preview-handbook"></a>

## Preview the handbook

MkDocs builds the handbook from `docs/guide/`. Create an isolated environment
with Python 3.10 or newer on `PATH` as `python3` and install the locked dependencies.

```sh
bash scripts/ci/docs-env.sh "$PWD/.venv-docs"
.venv-docs/bin/python -m mkdocs serve
```

Open the local preview URL printed by MkDocs. The site reloads after Markdown
edits. If developing over SSH, forward the port printed by MkDocs and keep
the preview server bound to loopback.

Run a strict build to catch warnings about pages, settings, and links.

```sh
.venv-docs/bin/python -m mkdocs build --strict
```

The build writes to `site/`. Keep both `site/` and `.venv-docs/` out of
commits. These commands run locally. Update the `mkdocs.yml` navigation
when adding a page, and use relative links between pages inside the guide.

## Capture README screenshots

Install the locked web dependencies and the Playwright Chromium browser.
From the repository root, pass the site URL, output directory, one approved
demo query and, optionally, the interface language (`zh-TW`, the default, or
`en`).

```sh
bash scripts/ci/install-npm.sh web
(cd web && npx playwright install chromium)
node web/acceptance/readme-screenshots.mjs "$BASE_URL" docs/assets/readme "$DEMO_QUERY" zh-TW
```

Use a local dev or fixture server when testing the script. For the README,
use the coordinator's approved product instance and a query checked against
the evaluation sets. Pick a query with visible dataset cards and an AI
summary with citations. The script waits for both before taking the results
shot. It captures the chosen interface language in light mode at
1280 × 800. The README uses the default Traditional Chinese interface.

The script writes `home.png` and `results.png`, prints their sizes, and exits
with an error if either reaches 300 KB (300,000 bytes). The web dependencies
do not include a PNG optimizer. For an oversized shot, choose a simpler demo
result or optimize the saved PNG with available tooling, then verify that it
is under the limit. Before committing, inspect both images for private
infrastructure identifiers, private data, and evaluation content.

## Write for the reader

Give readers their task, prerequisites, and next step. Document commands and
recovery in operations guides, and responsibilities and trade-offs in
architecture pages. Keep progress, test statistics, and release acceptance in
PRs and CI. Use `docs/REFERENCE.md` to index technical contracts and runbooks,
and Git history to find retired procedures.

Store raw measurements, model experiments, and operations receipts outside
Git in private storage. Use shareable synthetic test fixtures. Keep real
configuration, keys, models, and indexes out of Git and documentation output.

See [deployment and operations](operations.md) for deployment,
[architecture](architecture.md) for component boundaries, and
[search datasets](using-search.md) for product use.
