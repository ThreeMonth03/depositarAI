# Development

Run these commands from the repository root unless a command changes the
working directory. Find the component that owns the behavior, run targeted
checks first, and then run the affected CI gates. Documentation and structural
cleanup can usually be checked without starting a model.

## Set up your machine

To run tests and checks and to format code, you need:

- Linux x86-64, and an account other than root that can use Docker.
- Git, GNU Make, and Python 3.9 or newer as `python3`.

These are enough for `make test`, `make format` and `make ci-dev`. They run in the
container image that CI uses, with the Python and npm packages from
the lock files. The first call takes a few minutes, because it downloads the
image and the packages. They go into a private cache under `/var/tmp`. After a
lock file changes, the next call prepares a new environment by itself.

Two things need more on your machine: [the page in your browser](#look-at-a-page)
needs Node.js 24 and uv, and [fixing website files](#format-code) needs Node.js 24.

### Look at a page

[Try it on your machine](try-it.md) opens the website with example data. The browser tests
start the same server.
It serves the last build, so after a change stop it, run
`npm --prefix web run build`, and start it again.

### Set up the Python checkout

Create a Python environment only if you want one of these:

- code completion and a debugger in your editor
- console commands such as `depositarai --help`
- the optional [Git hook](#format-code)
- the [commands for operators](operations/install.md#commands-of-this-repository)

You need Python 3.13. Choose a folder outside the repository, and run these
commands from the repository root.

```sh
bash scripts/ci/install/packages.sh /absolute/private/depositarai dev
. /absolute/private/depositarai/dev/bin/activate
```

This environment does not update itself. Repeat the first command when
`dependencies/uv.lock` changes.
Pinned operator and image launchers continue to use their own source trees.

## Find the relevant source and tests

[Follow one search](reading-the-code.md) shows which file does what, from the browser to
the results and the AI overview. [The catalog](reference/catalog.md) explains how the
catalog is built and refreshed.

| Change | Source | Tests |
|---|---|---|
| Search page, presentation, and copy | [`web/src/main.tsx`](https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/main.tsx) and result and progress components | Playwright specs in [`web/tests/`](https://github.com/ThreeMonth03/depositarAI/tree/main/web/tests) |
| Browser access, search sessions, and error recovery | [`web/src/search/session.ts`](https://github.com/ThreeMonth03/depositarAI/blob/main/web/src/search/session.ts) | Playwright specs in [`web/tests/`](https://github.com/ThreeMonth03/depositarAI/tree/main/web/tests) |
| BFF sessions, identity, and the private API client | [`src/depositarai/website_backend/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/website_backend) | BFF tests in [`tests/website_backend/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/website_backend) |
| Django and DRF settings, async HTTP, and service lifecycle | [`src/depositarai/http_server/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/http_server) | [`tests/http_server/test_http_application.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/tests/http_server/test_http_application.py) |
| Multi-turn search, time, and calendars | [`src/depositarai/api/conversation/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/api/conversation), [`src/depositarai/conditions/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/conditions) | Conversation tests in [`tests/api/conversation/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/api/conversation) |
| OpenSearch filtering, reciprocal rank fusion, and reranking | [`src/depositarai/api/retrieval/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/api/retrieval) | Retrieval tests in [`tests/api/retrieval/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/api/retrieval) |
| Offline quality plan contracts and reply validation | [`src/depositarai/quality/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/quality) | [`tests/quality/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/quality) |
| Shared API settings, admission, and worker boundaries | [`src/depositarai/api/shared/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/api/shared) | API and worker tests in [`tests/api/shared/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/api/shared) |
| Offline metadata normalization and bundle building | [`src/depositarai/catalog/build/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/catalog/build) | Bundle tests in [`tests/catalog/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/catalog) |
| Archived data and shared embedding contracts | [`src/depositarai/catalog/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/catalog) | Catalog tests in [`tests/catalog/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/catalog) |
| Product CLI, arguments, and exit codes | [`src/depositarai/operations/cli.py`](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/cli.py) | CLI tests in [`tests/operations/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/operations) |
| Metadata, catalog, and deployment operations | [`src/depositarai/operations/`](https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/operations) | `tests/{operations,catalog,deployment}/` |
| Images, the Helm chart, and configuration | [`deploy/`](https://github.com/ThreeMonth03/depositarAI/tree/main/deploy) | [`tests/deployment/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/deployment), [`tests/integration/`](https://github.com/ThreeMonth03/depositarAI/tree/main/tests/integration) |
| Handbook | [`docs/guide/`](https://github.com/ThreeMonth03/depositarAI/tree/main/docs/guide) | [MkDocs strict build](#preview-handbook) |

`scripts/depositarai.py` is the product CLI entry point.
`depositarai.operations.cli` owns argument parsing, dispatch, diagnostics, and
exit codes. CLI tests import that module directly. Command-specific domains
load after dispatch. `--help` can run without loading deployment controllers.
Keep data preparation and deployment policy in their respective operations
domains.

Run the metadata builder with `PYTHONPATH=src python3 -m depositarai.catalog.build` to create
archived data from an existing snapshot. Separate modules own normalization,
snapshot I/O, output publication, and source identity. Keep downloads, TTL
caching, and diff reports in `src/depositarai/operations/metadata_sync/`, and the archive
reader in `src/depositarai/catalog/bundle.py`.

In the frontend, `useSearchSession` owns access checks, session versions,
search messages, expiry, and reset. `main.tsx` renders the search interface
and messages. `web/src/api/` owns HTTP types, transport, and error
classification. Use the shared session state when changing interactions.

Keep operational controllers out of request handling. Shared HTTP and JSON
modules should be independent of the application, models, and deployment
controllers. Use `__init__.py` for documentation and keep service startup and
secret access out of imports. When moving modules, update callers and remove
the old entry points.

HTTP views use Django REST Framework and call async services through ADRF.
Keep shared HTTP settings in `src/depositarai/http_server/` and use the existing Pydantic
contracts for input validation. The edge authenticates public visitors and the
BFF owns search sessions. The service currently needs no Django account
tables, ORM, or migrations.

## Check your changes

`make ci-dev` runs your pull request's checks on your machine, in the
container image that CI uses. Use it for every check that must agree with CI.
You do not need to install linters or other check tools.

It checks your last commit, so commit your work first and leave no untracked
files. While you work, name the checks you want:

```sh
make ci-dev LANES="lint public-diff"
```

Before you mark a PR ready, run every check that your changes need:

```sh
make ci-dev
```

A run with `LANES` is only a partial check. The merge helper does not accept
it in place of the full run.

Each check is called a lane. These are the ones you will use most.

| Lane | What it checks |
| --- | --- |
| `lint` | Python, shell, Dockerfile, YAML, Lua and workflow lint, import rules, size limits, links in all Markdown files, and the hooks in `.pre-commit-config.yaml` |
| `python-types` | Python types |
| `web-static` | Website format, lint, types and build |
| `private-website-browser` | Browser specs of the website, when your changes can affect it |
| `docs` | Handbook build, navigation and links |
| `public-diff` | Private addresses and email addresses in the lines you added |
| `duplication` | Copied code in the lines you added. It also lists similar functions |
| `core-host` | Python tests of the product, except the search API |
| `core-host-api` | Python tests of the search API |
| `core-host-contracts` | Python tests of the CI scripts |
| `k3s-offline` | Python tests of the Kubernetes chart and tools |

`scripts/ci/jobs.toml` defines all of them. If a name is wrong, the command
prints every lane it can run and stops before it starts Docker. It also runs
the lanes that a named lane needs.

When a lane fails, open its log. The command prints the path of a
`receipt.json` file when it starts, and `<lane>.log` is in the same directory.

Besides the [basic setup](#set-up-your-machine), you need:

- A current `origin/main`. The checks compare your commit with the point
  where your branch left it. Add `CI_DEV_BASE=<commit>` to compare with
  another commit.
- Python 3.11 or newer to use `LANES`. A full run also works with Python 3.9.

`make ci-dev`, `make test` and `make format` need the CI image for your checkout.
If your machine doesn't have it, they pull the one that `main` signed. They build
it instead, and print the reason, if `main` has signed none or if the signature
can't be checked. This happens when you change a file that defines the image,
such as `scripts/ci/install/tools.env`, and for some minutes after such a change
reaches `main`. The build takes a few minutes, and once per version of the image
is enough. The GitHub CLI that checks the signature installs itself in the CI
cache.

The first run also installs the packages of the lock files, about 1 GB, in the CI
cache. Later runs share them until a lock file changes. A run removes packages
that no run has used for three days.

Set `CI_IMAGE_CACHE` to keep the cache in another directory on a local disk.
The folder must belong to you, and nobody else may write to it. A missing folder
is created that way. If the run refuses your folder, rename it: the next run
creates a new one and fills it again.
Checks that do not need Docker run without network access.

The receipt records the commit, the CI image, the result of each lane, and
the checks left to hosted CI. It is advisory because workers share the same
host account.

Your account can have two runs at once, counted across all worktrees. Later
runs wait and print which runs they are waiting for. Set `CI_DEV_SLOTS` to a
number from 1 to 4 to change the limit, and use the same value for every run.

A host can limit CI with a systemd slice named `depositarai-ci.slice`. All
runs use the CPUs that the slice allows. Each run keeps at most one check or
test worker busy per CPU.

To give one run fewer CPUs, start it on them. Its containers then stay there
too. This works for `make test` and `make format` as well:

```sh
taskset -c 0-1 make ci-dev
```

If the slice allows none of these CPUs, the command stops and names the ones
that you can choose. The build of the CI image follows only the slice. The
containers that a check starts itself when you set
[`CI_DEV_DOCKER`](#checks-that-need-docker) follow neither: they use Docker's
default and can run on every CPU.

Hosted CI runs every check when the coordinator marks the draft ready. That
includes the checks that a local run leaves out: vulnerability scans, checks
that need GitHub, and checks that need Docker.

### Checks that need Docker

Some checks build images or start containers, such as the API and website
tests. By default `make ci-dev` leaves them to hosted CI and lists their
names. To run them too, set `CI_DEV_DOCKER`:

```sh
CI_DEV_DOCKER=1 make ci-dev
CI_DEV_DOCKER=1 make ci-dev LANES=core-api
```

Set it only for commits that you trust, because these checks can control the
whole machine through Docker. Never set it on the machine that runs the site.

A second run waits, because the checks share image names. They remove the
containers that they test, and leave the images and a BuildKit container with
the build cache, so that the next run is faster. If you stop a run early, other
containers can stay too. `docker ps --all` lists them.

### What runs after a merge

A push to `main` starts either a light run or a full run. A light run scans the
product images whose inputs changed. It skips the checks that already passed on
the PR. In both cases, CodeQL runs, and the `Main push` workflow publishes the
CI image. Every other run on `main` that needs a new CI image waits up to 29
minutes for that workflow.

`scripts/ci/github/tested-before-merge.sh` makes the choice from GitHub's records.
It selects a light run when all of these are true:

- The commit is the squash merge of one PR for `main`.
- The commit and the last commit of the PR contain exactly the same files, and
  the PR already contained everything from `main`.
- Every check that a light run skips has passed on the last commit of the PR.
- That commit belongs to no other PR, and the PR always had the same base
  branch. A stacked PR gets a full run, because GitHub moves it to `main` when
  the PR below it merges.

If a record is missing or unclear, everything runs. A full run after a merge is
therefore not a failure.

The nightly run always checks everything, including image builds and
vulnerability scans, because new vulnerabilities can appear without a code
change. To run the full CI workflow sooner, start it by hand on `main`. To run
the local part of a full push, check out that commit, set `BASE_SHA` to the
previous `main` commit, and run this command.

```sh
CI_FULL_MAIN=true make ci-dev CI_DEV_EVENT=push CI_DEV_BASE="$BASE_SHA"
```

A light run trusts the hosted checks. It cannot tell whether a PR weakened
those checks, so review changes to workflows and CI scripts closely.

### Format code

`make ci-dev` does not change your files. The commands in this section do.

`make format` rewrites Python files with Ruff and shell scripts with shfmt, in
the pinned versions. It also renews the files in `web/src/generated` from the
Python models and the site file. Review the diff before you commit.

For website files, install the web packages with Node 24. Then fix the files
you changed, for example:

```sh
bash scripts/ci/install/install-npm.sh web
cd web
npx eslint --fix src/main.tsx
npx prettier --write src/main.tsx
cd ..
```

Two more commands use the
[Python environment](#set-up-the-python-checkout) that is active in your shell:

- `bash scripts/ci/source/regenerate-lint.sh` applies the safe Ruff, ESLint and
  Prettier fixes to the whole tree. Start it from a clean commit, with the web
  packages installed.
- `pre-commit install` adds an optional Git hook. It runs Ruff and the pattern
  checks in `.pre-commit-config.yaml` on the files in each commit. It finds
  simple mistakes early and does not replace the `lint` lane.

The `python-types` lane checks `src/depositarai/`, `scripts/` and `deploy/` with
Basedpyright. Any error fails, and so does a stored baseline, because it would
hide errors. Tests aren't checked, because nearly all of their findings come from
test doubles.

The `duplication` lane fails when your branch adds copied code: at least 8 lines
and 50 tokens, or 16 lines and 100 tokens in tests.
`scripts/ci/source/duplication.sh` names the folders, and `source.json` and
`tests.json` in `scripts/ci/source/jscpd/` say which files count. If you edit
the start or the end of an old copy, the lane counts it as a new one. Then share
the code instead.

If the lane finds no copied code, it lists functions that resemble a Python
function that you added or changed. The list is in `duplication.log`, and on
GitHub in the log of **Copy-paste ratchet**. It never fails the lane. This is
an example, without the line numbers:

```text
src/depositarai/catalog/bundle.py _validate_dataset_url
  0.57  src/depositarai/api/retrieval/results.py _canonical_dataset_url
```

Both functions checked that a link leads to the catalog, each in its own way.
They share the code since
[#1211](https://github.com/ThreeMonth03/depositarAI/pull/1211). For each pair,
ask whether both must change together. If so, share the code, even if there are
only two copies. Otherwise leave them apart.

The score goes from 0 to 1, and the list starts at 0.5. It shows at most three
functions for each of yours. It leaves out functions under five lines, test
cases, shell scripts, and pairs in the same file. An empty list doesn't prove
that your rule is new.

### Run tests while you edit

Run the tests that cover your change. Name files or folders, or leave `TESTS`
out to run every test that starts no containers itself:

```sh
make test TESTS=tests/deployment/test_product_module_boundaries.py
make test TESTS="tests/ci/runner/test_ci_scope.py tests/http_server"
make test
```

Put single quotes around a test ID that contains spaces, for example
`TESTS="'tests/http_server/test_example.py::test_name[two words]'"`.

The tests see your files as they are, so you need no commit. They use the same
packages and tools as CI, and have no network access. `make test` does not wait
for a free `make ci-dev` slot, and it uses at most four processes.

If you start pytest yourself, a test can still reach your machine and private
networks, but not the internet. It fails with `A test tried to reach`, followed
by the name or the address. Give it a stand-in then. This also holds for Python
programs that the test starts, unless they run with `-I`, `-E` or `-S`. It
doesn't hold for other programs, such as `curl` or a browser.

Put a Python test in the subject folder under `tests/`, and helpers that
several tests share in `tests/support/`. CI runs a new test file without any
registration, because the folder decides which job runs it:

| Folder | CI job |
| --- | --- |
| `tests/api/` | `core-host-api` |
| `tests/ci/` | `core-host-contracts` |
| `tests/deployment/k3s/` | `k3s-offline` |
| `tests/deployment/observability/` | `observability-offline` |
| `tests/integration/observability/` | `observability-producers` |
| Every other folder in `tests/` | `core-host` |

Browser specs live in `web/tests/`. `make test` builds the website and runs the
specs that you name in Chromium, or all of them with `TESTS=web/tests`. `SHOTS`
names a folder for the pictures that they take:

```sh
make test TESTS=web/tests/privacy.spec.ts SHOTS="$(mktemp -d)"
```

The specs use a small built-in server with the response headers of the nginx
configuration. Only `gateway.spec.ts` and one complete search test nginx
itself. They run with the built images in the `private-website-nginx` job.

A test that starts containers also names its CI job with the `docker` marker.
The folder no longer matters then, and only that job runs the test:

```python
pytestmark = pytest.mark.docker(job="private-website-oss-policy-runtime")
```

To run such a test, select the marker in the
[Python environment](#set-up-the-python-checkout):

```sh
python3 -B -m pytest tests/integration/public_entry/test_runtime.py -m docker
```

A few tests check the image itself, so they run inside it with `unittest`,
because the image has no pytest. The `unittest/` entries in
`scripts/ci/jobs.toml` name them, and the other jobs leave them out.

Each job counts the tests that it selected. It fails if one of them did not
run, and a skip counts as not run. It also fails if a test file in its folder
supplies no test. Give the test what it needs, or delete it.

Pytest runs in up to four processes. Set `PYTEST_WORKERS` to use fewer in
`scripts/ci/runner/run-pytest.sh`, or to `0` to run the tests one by one.

For candidate search evaluation, use the release on the k3s test site.
Replay saved captures with the
[offline quality tools](reference/quality.md).

When adding or moving runtime modules, check source inputs, Docker `COPY`,
per-image ignore files, and imports inside the target images. Keep host
operator and test helpers out of serving images. If you change catalog data
formats, projections, or vector recipes, check existing catalog
compatibility.
The k3s refresh encodes `RECIPE_VERSION` in the existing manifest producer
identity and requires that version when loading a candidate for staging. A
version change stages a new slot even when the dataset diff is empty. Legacy
bundles count as version 0.

Refresh reuses a document's stored vectors only when the embedding model reference, the model digest and the hash of the document template and chunk settings all match, and the document's title and content are unchanged. A bundle written before this check has no recorded identity, so the first refresh treats it as the current identity and records it in the bundle it writes. Refresh stops before it retires any slot when the model or template differs from the active bundle, and it stops when more than 5% of documents need new vectors. The stored vectors stay in memory during the build, up to 4 GiB. Datasets whose title and text are unchanged but don't fit get new vectors, and `over_reuse_limit` in the refresh result counts them. An intended model or template change has no in-place path yet: it needs the [full rebuild from empty storage](operations/install.md#build-the-catalog), which also resets sessions.

The previous release's API can read these bundles after a Helm rollback.
Keep the sealed file and manifest shapes and the reader's source-derived
validation compatible when changing the writer.

The PR gate compares the offline sample's output with the digest recorded in
`src/depositarai/catalog/build/identity.py`. The sample covers CSV and PDF profiles,
extension evidence, date ranges, inferred labels, geometry limits and
fallback, and text near the aggregate projection limit. It runs the builder
and reader, OpenSearch projection and schema, chunking, embedding request
encoding, and the writer with fixture vectors. Changes to OpenSearch build
instructions, build context inputs, or analysis files require a version bump.
So does a change to a data file of the build, such as the table of places,
because the sample can't contain every row.
Query-only behavior and editorial Python and Dockerfile edits can keep the
current version.

For an intentional recipe change, increment `RECIPE_VERSION` and run
`PYTHONPATH=src python3 -B -m scripts.ci.source.catalog_recipe_output` to compute the new digest.
Review the output change before replacing `SAMPLE_SHA256`. Verify full-bundle
parity or describe intended differences in the PR.

### Python coverage

Full PR runs combine line coverage from `core-host`, `core-host-api`,
`core-host-contracts` and `k3s-offline`. Open the CI run summary for total coverage and the percentage of executable
changed lines covered. The run also provides a Cobertura XML artifact.

The job fails if tests run less than 80% of these changed lines. Only Python lines that
can run count, without tests, fixtures and generated files. So a change of Markdown alone
passes. The total has no minimum.

To collect coverage locally, activate the
[Python environment](#set-up-the-python-checkout), set `COVERAGE_FILE` to a
path outside the checkout, and run pytest through `coverage`. Combine the data before you
report it.

```sh
export COVERAGE_FILE=/absolute/private/coverage
python -m coverage run --parallel-mode -m pytest -n 4 --dist loadgroup
python -m coverage combine
python -m coverage report
```

## CI scope

Repository workflow jobs are skipped while a PR is in draft. Run
[`make ci-dev`](#check-your-changes) first. Once it passes, marking the PR
ready for review emits the `ready_for_review` event and starts the applicable
hosted checks on the same commit.

Later pushes to ready PRs, pushes to `main`, and manual CI runs also
trigger CI. A new push to a PR cancels the run of the push before it. On `main`,
every commit keeps its run.

| Workflow file | When it runs | What it does |
| --- | --- | --- |
| `ci.yml` | Ready PRs, `main`, every night | Lint, types, tests, website, handbook, dependency checks |
| `container-images.yml` | Ready PRs, `main`, every six hours | Builds and scans the images, and publishes them from `main` |
| `contribution.yml` | Ready PRs | Checks the PR description |
| `main-push.yml` | `main` | Publishes the CI image |
| `handbook.yml` | `main`, when the handbook changed, and by hand on `main` | [Publishes the handbook](#publish-the-handbook) |
| `issue-reports.yml` | After each run on `main` | Updates the Issue about failing checks |
| `old-images.yml` | Every Monday, and by hand on `main` | Lists or deletes [image versions that nobody needs](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md#old-images-in-the-registry) |

The other two files, `ci-image.yml` and `verify-main-tree.yml`, are steps that
these workflows share.

On ready PRs, `scripts/ci/runner/changed-scope.py`
can skip the website tests when the entire diff is limited to
documentation under `docs/`, `README.md`, or content edits to
`tests/deployment/test_product_module_boundaries.py`. The core host gate covers
that test.
Before adding a path, check that the website runner, Dockerfiles, and
production code do not reference it. Use the exact path. The required
`private-website` check still reports a result when the website tests are
skipped.

Eligible test edits preserve an existing regular file with mode `100644`.
Additions, deletions, moves, mode or type changes, symlinks, empty diffs,
non-PR events, missing or mismatched SHAs, invalid diffs, and unknown paths
all keep the full workflow. A change to the classifier itself runs the full
workflow. Measure the time savings on a later fixture-only PR.

### Merge a pull request

```sh
python3 scripts/ci/github/merge_pr.py NUMBER@COMMIT [NUMBER@COMMIT ...]
```

The maintainer merges with this script instead of the button on the website. It
needs Python 3.11 or newer and the GitHub CLI, and works in any clone. `COMMIT`
is the full SHA that you reviewed. For each PR, the script does this:

1. It refuses a PR that has another head, that someone else or Dependabot
   wrote, that has no type, area or priority, or that would close other Issues
   than its lines `Closes #123` say.
2. It holds the PR while a workflow fails on `main`. Only a PR with the label
   `status:fixes-main` may pass.
3. If `main` has moved on, it rebases the branch. The patch must stay the same.
   A conflict leaves the branch as it was.
4. It marks a draft as ready, if a full `make ci-dev` has passed on exactly
   these files and this `main`. The script finds that result only on the same
   machine.
5. It waits until every check that `main` requires has passed on this commit.
6. It makes sure that neither the PR nor `main` has changed in the meantime.
   Then it squashes, and compares the files of the new commit with the PR.

For each PR it prints one line of JSON. After a rebase, `head` in that line is
the new commit. Use it if you have to start the script again. The next PR in
the list gets its turn even if one fails.

| Code | Result |
| --- | --- |
| 0 | Merged, with the files that were checked |
| 1 | A required check failed |
| 2 | Refused, or something unexpected happened. `error` says what |
| 3 | The rebase has a conflict |
| 5 | `main_red`: a workflow fails on `main`. `runs` has the links |

### Dependency security updates

Dependabot opens security PRs when supported advisories have a patched
version. Scheduled version updates run monthly and open up to one grouped
PR per ecosystem for npm, GitHub Actions, Docker base images, and Python.
Security PRs run independently of that schedule. See the configured
directories and job logs in [Dependency graph → Dependabot](https://github.com/ThreeMonth03/depositarAI/network/updates).

| Dependency files | Pins | Update route |
| --- | --- | --- |
| `web/package.json`, `web/package-lock.json` | Direct versions, resolved transitive versions and npm integrity hashes | Dependabot (`npm`) |
| `.github/workflows/` | External `uses:` entries pinned to full commit SHAs | Dependabot (`github-actions`) |
| `deploy/docker/*/Dockerfile` | Base tags and digests in literal `FROM` lines | Dependabot (`docker`) covers every Dockerfile directory. |
| `deploy/k3s/chart/workloads.yaml`, `deploy/k3s/gpu/device-plugin.yaml`, `deploy/charts/observability/values.yaml` and edge Compose JSON | Upstream image tags and SHA-256 digests. Built product image digests are supplied with the release. | Update matching pins together in the monthly review. |
| `dependencies/pyproject.toml`, `dependencies/uv.lock` | Exact Python package versions and SHA-256 artifact hashes. Groups bind each consumer to its interpreter and platform, including the reranker base and the handbook's hashed jieba source exception. | Dependabot (`uv`). Keep hash-checked installs. |
| `scripts/ci/install/install-*.sh` and inline CI downloads | Compose, Gitleaks, Hadolint, actionlint, Docker Engine/CLI, containerd, Trivy, Helm and uv versions with SHA-256 checksums. CI also pins runner images by digest. | Review monthly. Change the version and matching upstream checksum or digest together. |

Use one literal base declaration per Dockerfile, such as
`FROM example.test/image:1.0@sha256:<digest> AS example-base`, and refer to
`example-base` in later stages. Python uses
`depositarai.operations.dockerfile.base(path, alias)` to resolve the pin. Keep the
pinned frontend directive and `# check=error=true` at the top. The release
planner validates the declared base aliases and the sources of `COPY` and
`ADD` against the committed context inventory before sealing it.

Review the extractor's Maven URL/checksum pairs and the API image's exact apt
package versions when refreshing those images. Keep deployed model and data
digests tied to their release inputs. Trivy scans Python and OS packages in
container images. Use its findings to prioritize fixes between monthly runs.

The coordinator reviews dependency PRs, adds the Issue, Motivation, Method
and Results sections, and verifies the normal PR checks. Every update can merge
after review and green CI. An update of an image, or of a package inside one, is
accepted on the test site after the merge, because the site runs only images that
`main` built and signed:

| Image | Release | Accepted when |
|---|---|---|
| General: nginx, Redis, OpenSearch, API | The next one, together with other changes | The checks of the release pass |
| Model: Ollama, reranker, embedding | One of its own | The checks pass, and the model gives the same answers as before |

Until then, the PR says that it waits for acceptance, and the result is added
there. If it fails, [go back](operations/release.md#go-back) and revert the
update on `main`. Follow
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

Full runs on `main`, scheduled runs, and manual runs scan every image.
Same-repository PRs upload empty SARIF entries for skipped categories using
their existing category IDs, including the reranker shards. A full scan
publishes its actual findings. See the
[GitHub SARIF category documentation](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/integrate-with-existing-tools/upload-sarif-file#uploading-more-than-one-sarif-file-for-a-commit).

The extractor build retries Maven connection errors and checksum failures
during download. Each JAR must match its pinned Dockerfile SHA-256 before it
enters the classpath. Build steps for compilation and runtime remain offline.

### Python dependency lock

`dependencies/pyproject.toml` holds separate groups for the API, website,
reranker, handbook, lint, checkout tests, type checking, coverage reporting
and dependency auditing. The handbook group requires Python 3.10 or newer.
Standalone lint also supports Python 3.9. Install the pinned uv release with
`scripts/ci/install/install-uv.sh` and run `uv lock --project dependencies` after
editing the group pins. CI runs `uv lock --check --project dependencies`.

`scripts/ci/install/packages.sh` installs the packages of a purpose with the
pinned uv: `checks` for every check, `dev` for your editor, `docs` for the
handbook, and `release` for the release scripts. It runs `uv sync`, which
refuses a package that differs from the lock. Only jieba has no wheel. The locked
setuptools builds it.

The Dockerfiles use `scripts/ci/install/install_python_profile.py`. The reranker
installs only its supplemental packages. The others are inherited from its
pinned CUDA/PyTorch base. Review updates to Transformers, Tokenizers and Hugging
Face Hub together.

Use the shared npm installer for both Node lock scopes, and
`scripts/ci/install/install-common.sh` for verified downloads of tools and models.
The `lint` lane rejects direct install and download commands outside the shared
installers.

Run the Python vulnerability gate locally with Python 3.13 on Linux x86-64:

```sh
bash scripts/ci/source/python-audit.sh
```

The script installs only the audit tools from the lock. It exports the
handbook and other groups offline and passes both exports to pip-audit
without installing the packages under audit. Installation on a cold cache
and advisory lookups need network access. The gate reports every finding
and blocks findings without an active acceptance in
`scripts/ci/source/python-audit-allowlist.json`. Bind temporary acceptances to the
exact package version and advisory. Record the owner, the reason, the UTC
review date and a UTC expiry date within 30 days of the review. CI fails on
the expiry date. To renew an acceptance, review it again and write a new
reason. Remove acceptances as soon as their findings clear.

For a container base bump, review the release recipe and update its
reviewed source hashes before test-site acceptance.

<a id="preview-handbook"></a>

## Preview the handbook

MkDocs builds the handbook from `docs/guide/`. Install its locked packages with
Python 3.10 or newer in a folder outside the repository.

```sh
bash scripts/ci/install/packages.sh /absolute/private/depositarai docs
TMPDIR=$(mktemp -d) /absolute/private/depositarai/docs/bin/python -m mkdocs serve
```

`TMPDIR` is a new folder, because a package loads its cache from there without a check.
Open the local preview URL printed by MkDocs. It shows the English pages and reloads
after Markdown edits. If developing over SSH, forward the port printed by MkDocs and keep
the preview server bound to loopback.

To see both languages and the button between them, build the website as CI does, and open
<http://127.0.0.1:8000>:

```sh
preview=$(mktemp -d)
PATH="/absolute/private/depositarai/docs/bin:$PATH" \
  bash scripts/ci/source/build-handbook.sh "$preview/handbook"
python3 -m http.server --bind 127.0.0.1 --directory "$preview/handbook" 8000
```

A new page needs a line in the menus of `mkdocs.yml` and `mkdocs.zh-TW.yml`, also if it
is only in English. Then commit and run `make ci-dev LANES=docs`, which fails on warnings
about pages, settings, and links.

People read these pages on the website and on GitHub, and they must work in both:

- To link to another page of the handbook, write a relative link, such as
  `operations/release.md`.
- To link to any other file of the repository, write its address on GitHub, which starts
  with `https://github.com/ThreeMonth03/depositarAI/blob/main/`.
- Put four spaces before a command or a paragraph that belongs to a list item, and a blank
  line after it. Three are enough for GitHub, but on the website the numbers would start
  again at 1. The hook `guide-lists` in the `lint` lane checks this.

### Chinese pages

The button **中文** on the website leads to the same page in Chinese. If `page.md` has a
translation, it is `page.zh-TW.md` in the same folder. If it has none, the Chinese website
shows the English text, and a note says so.

- Give both pages the same headings in the same order. If a link leads to one of them, put
  the English anchor above the Chinese heading, such as
  `<a id="names-in-the-commands"></a>`.
- Write each paragraph in one line. A line break between two Chinese characters shows as a
  space, on the website and on GitHub.
- From a Chinese page, link to the Chinese file of a page if there is one.
- **The last line of a translation names the English text that it was made from.** When you
  change the English page, change the Chinese one too. The build then prints the new last
  line. If you don't write Chinese, leave the translation as it is. It then tells its readers
  that the English page is newer, and the build prints a warning but doesn't fail.

To see what has changed since a translation, take the number in its last line:

```sh
git diff NUMBER HEAD:docs/guide/architecture.md
```

### Publish the handbook

The handbook is at <https://www.threemonth03.com/depositarAI/>. After a merge that
changes it, the workflow `Handbook` publishes it with GitHub Pages. This takes a few
minutes. To publish `main` again without a change:

```sh
gh workflow run handbook.yml
```

If the workflow fails after a merge, the old pages stay, and an Issue tells you, as for
the other workflows on `main`. Open the failed run on GitHub and choose **Re-run all
jobs**. This publishes `main` as it is now, and closes the Issue. **Re-run failed jobs**
can publish older pages, because it doesn't build them again. A new run by hand publishes
the pages too, but leaves the Issue open. The [merge script](#merge-a-pull-request) goes
on with other pull requests meanwhile.

## Capture README screenshots

Install the locked web dependencies and the Playwright Chromium browser.
From the repository root, pass the site URL, output directory, one approved
demo query and, optionally, the interface language (`zh-TW`, the default, or
`en`).

```sh
bash scripts/ci/install/install-npm.sh web
(cd web && npx playwright install chromium)
node web/acceptance/readme-screenshots.mjs "$BASE_URL" docs/guide/images "$DEMO_QUERY" zh-TW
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
PRs and CI. The reference pages in `docs/guide/reference/` explain how the parts work.
Use Git history to find retired procedures.

Store raw measurements, model experiments, and operations receipts outside
Git in private storage. Use shareable synthetic test fixtures. Keep real
configuration, keys, models, and indexes out of Git and documentation output.

See [install the site](operations/install.md) for deployment,
[how it works](architecture.md) for the parts of a site, and
[search datasets](using-search.md) for product use.
