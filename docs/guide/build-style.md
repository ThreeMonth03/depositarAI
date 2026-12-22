# Build style

When you change a dependency, image, or check, start with the file that owns
its pin or command. Follow that file through the installer, image recipe,
and CI entry point. Run commands from the repository root unless a step
says otherwise. See [Development](development.md) for environment setup.

## Pins

| Layer | Rule and example | Enforcing check |
| --- | --- | --- |
| Python packages | Declare packages in the appropriate group in `dependencies/pyproject.toml`. Commit the resolved versions and artifact hashes in `dependencies/uv.lock`. The `docs` group declares MkDocs. | The `lint` job runs `uv lock --check --project dependencies --no-python-downloads` through `make static-lint`. `scripts/ci/exception_lifecycle.py --dependency-versions` requires current reviews for Python version splits. |
| JavaScript packages | Keep two scopes, `web/package-lock.json` and `scripts/ci/jscpd/package-lock.json`, with their adjacent `package.json` files. For example, `jscpd` belongs in the detector scope. | `scripts/ci/install-npm.sh` uses `npm ci`, which checks the manifest against its lock. `tests/ci/test_dependency_versions.py` checks Dependabot coverage. The dependency-version check reports npm version splits for review. |
| Standalone tools | Put each tool's version, download URL, and checksum in `scripts/ci/tools.env`. For example, `install-hadolint.sh` reads the Hadolint URL and SHA-256 through `install-common.sh`. | `scripts/ci/tool_policy.py` checks for duplicate tool versions and checksums in its CI source scope and for Python package names owned by the dependency project. `scripts/ci/install-common.sh` verifies the downloaded bytes. |
| Base images | Put each external pin in a literal `FROM` with a tag, digest, and a name ending in `-base`. Later stages can refer to that name. For example, the browser CI runner reads `node-base` from `deploy/docker/web-nginx/Dockerfile` via `search/operations/dockerfile.py`. | `tests/deployment/images/test_dockerfile_policy.py` checks the declarations, repeated references outside Dockerfiles, and registered exceptions. |
| OS packages | Keep OS package versions in the distro lists under `scripts/ci/os-packages/`. For example, the API and web images share the Bookworm security floors. | `scripts/ci/pin_policy.py` validates the lists and rejects version literals at install sites. The hosted `scan` job checks the built images with Trivy. |
| GitHub Actions | Put the full commit SHA on each external `uses:` entry. For example, the handbook workflow pins `actions/checkout` and puts the release version in a comment. | `tests/ci/test_github_pins.py` checks that SHA-pinned uses of the same action agree. The `lint` job audits workflow and action YAML with Zizmor. |

`scripts/ci/tools.env` also owns the standard Python and Node runtime versions.
Hosted setup reads them with `scripts/ci/github-env.sh versions`.
`scripts/ci/tool_policy.py` checks that literal Python, Node and uv base
tags match those versions. The reranker inherits Python 3.12 from its PyTorch
base. The CI image uses Python 3.13 for checkout and handbook checks and its
Ubuntu Python 3.12 for lint. The supported profile ranges are in
`scripts/ci/python-profiles.json`.

### OS package updates

Use `scripts/ci/install-os-packages.sh` from each Dockerfile with a
read-only bind mount of its distro list. Keep the installer and list in
the build context inventory so both changes select the affected images
for scanning.

- The Ubuntu CI profile uses exact versions from a dated, signed Ubuntu
  snapshot. Update the timestamp and requested versions together, rebuild
  the CI image, and run `make ci-dev`. The snapshot also fixes the indexes
  used to resolve transitive dependencies.
- Runtime profiles contain only minimum fixed versions for security patches
  still missing from pinned bases. Review the matching advisory and use the
  distro's fixed version. APT upgrades the listed installed packages and
  verifies the resulting versions. APK enforces the constraints when
  resolving the Alpine packages. Exact pins on rolling indexes can disappear
  when the distro publishes a replacement. Runtime rebuilds can take newer
  package revisions, and releases promote the reviewed image digest.
- Prefer the next compatible Dependabot base-digest refresh when it contains
  the fixes. Compare the installed versions in every base using the profile
  and remove covered entries. Remove an unused profile and its installer call
  when the base digests cover the whole list. Require the hosted
  `Container image security` result before merging.

### Dependabot and coordinated base updates

`.github/dependabot.yml` schedules monthly grouped updates for Python
(`/dependencies`, using uv), both npm scopes, GitHub Actions, and Docker.
`tests/deployment/images/test_dockerfile_policy.py` checks that the Docker
entry lists every tracked Dockerfile directory. The frozen OpenSearch
catalog recipe still uses an ARG for its base. The coverage test checks the
directory list.

The Docker entry ignores version updates of `python`, `node`,
`astral-sh/uv`, `ubuntu` and `nginx`, and major updates of
`eclipse-temurin`. Dependabot cannot edit the files that own these versions,
so its bumps would fail the checks below. Each ignore has a review in
`scripts/ci/exception-registry.toml` that names the owning file, and
`tests/ci/test_dependency_versions.py` checks that Dependabot leaves
these copies alone. Move them by hand:

- **Python, Node or uv.** Update the `tools.env` pin and every affected
  `FROM` in the same change. `scripts/ci/tool_policy.py` fails when a
  Python, Node or uv base tag differs from `tools.env`. Digest refreshes of
  the same tag stay automatic.
- **Ubuntu.** Review the Python download's Ubuntu target in `tools.env`
  together with the CI base and the apt snapshot.
- **nginx.** Keep the tag and digest in the edge Compose files aligned with
  `runtime-base` in the web-nginx Dockerfile, including digest refreshes.
  `tests/ci/test_container_scan.py` checks that the full
  Compose image references appear in the scan inventory.
- **JDK.** Move it only between LTS releases.

Review frozen OpenSearch inputs under the catalog recipe rules tracked in
#910.

## Installers

| Ecosystem | Entry point and example | Enforcing check |
| --- | --- | --- |
| Python | Call `scripts/ci/install-python-profile.sh --profile NAME --python INTERPRETER --prefix PREFIX`. The CI image uses `--profile docs` for MkDocs. For the editable checkout itself, use `scripts/ci/install-checkout-tests.sh --editable` as shown in [Development](development.md#set-up-the-python-checkout). | `scripts/ci/install_python_profile.py` checks the interpreter range, exports the lock offline with the selected interpreter, installs with `--no-deps --require-hashes` and wheels by default, and verifies the installed versions. `tests/ci/test_install_python_profile.py` checks incompatible interpreters, altered hashes, and the handbook's locked build backend and jieba source build. |
| npm | Run `bash scripts/ci/install-npm.sh web` or pass `scripts/ci/jscpd` for the detector. The installer accepts `--prefer-offline` to reuse downloads and disables package lifecycle scripts. | `tests/ci/test_ci_scope.py` checks the install command and fixed flags. |
| Standalone tools | Use the tool's `scripts/ci/install-*.sh` wrapper, for example `bash scripts/ci/install-hadolint.sh "$TOOLS_BIN"` with a caller-owned destination. Wrappers use the shared downloader and artifact verification. | `tests/ci/test_install_common.py` exercises the shared helpers. `scripts/ci/install-common.sh` checks the artifact hash before installation. |
| OS packages | Use `scripts/ci/install-os-packages.sh` with a distro list and a named profile. | `scripts/ci/install_policy.py` recognizes this installer as the owner of APT and APK install commands. |

`scripts/ci/tool_policy.py` runs `scripts/ci/install_policy.py` in the
`lint` job. It rejects new direct install commands such as `pip install`,
`npm ci`, `npm install`, `apt-get install`, and `apk add`, and direct
downloads via `curl`, `wget`, or `gh release download`. It scans tracked
shell, Makefiles, workflow commands, Python strings and argument lists,
Dockerfile `RUN` instructions, Helm template actions, and shell examples in
Markdown. The policy allows reviewed installers and probes with literal
arguments and allowlisted options. A curl probe directs its transfer output
to `/dev/null`. It may print headers with `--dump-header -` or use write-out
for HTTP status, timing, and size fields. Wget requires a literal target,
response discard or spider mode, and quiet mode or a log destination of
`/dev/null`.
Python argument lists must be passed directly to a call. The reviewed gateway
and antibot probes bind their generated arguments to exact source regions.
Standalone help and version commands are allowed.

Operator JSON checks in Markdown shell examples use the restricted curl form
below. It has literal time and size limits, an HTTPS URL and a CA file.
Credentials go in a netrc file, or on standard input with
`--netrc-file /dev/stdin`, and never on the command line. For a local
port-forward, add `--connect-to "$address"` after `--netrc-file`. For a JSON
request body, add `--header 'Content-Type: application/json' --data-raw "$body"`
before `--url`. End the pipeline with `jq -e`, a quoted filter and
`>/dev/null`, and put any `--arg NAME "$value"` options before the filter.

```sh
curl --disable --fail --silent --show-error --max-time 10 --max-filesize 1048576 \
  --noproxy '*' --proto '=https' --cacert "$ca" --netrc-file "$netrc" \
  --url "$url" | jq -e '.ready == true' >/dev/null
```

The extractor verifies each JAR against its own lock. Shared tool-installer
edits leave the extractor recipe identity unchanged.

The `lint` job rejects every install or download command outside the shared
installers, and every version literal outside its owner file. There is no list
of exceptions. The document source download is not an install: the policy
classifies it as a data fetch, matching its fixed curl arguments and the
reviewed Python runner that validates the response and stores it in the
document cache.
The hosted handbook uses `scripts/ci/docs-env.sh` to install the locked
`docs` profile.

## Images

Use the repository-root build context and a per-image
`Dockerfile.dockerignore` that admits the image's inputs. Start the
Dockerfile with a version-and-digest-pinned frontend and
`# check=error=true`. Declare literal named external bases, keep the
shipped stage last, and set a numeric non-root `USER`. Put programs longer
than five lines in files. For example, `deploy/docker/api/Dockerfile`
starts with the pinned frontend and ends with the `production` stage.
Context and target come from the build recipe.

`deploy/docker/bake.json` lists the image targets. The API checks, website
fixtures, container scans and on-demand extractor build each select their
targets from this file. Run `make images` to build and load the images that
k3s runs. `scripts/ci/bake_policy.py` checks the file against the build
recipes in `search/operations/image_recipes.py`.

A push to `main` publishes the images that k3s runs and we build to GitHub's
container registry, as `depositarai-IMAGE:RECIPE`. The recipe is a hash of the
image's Dockerfile, ignore file, inputs and Bake target, computed by
`search/operations/recipe_hash.py`. CI scans each new image and pushes that
same image only if the scan gate passes. If the registry already has the
recipe, a push to `main` neither builds nor scans the image again. The images
are public, so keep private data out of build inputs.

A published image keeps its operating-system packages, even when newer ones
exist. When a scan finds a vulnerability that has a fix, raise the pin or the
minimum version, for example in `scripts/ci/os-packages/`. That changes the
recipe, so CI builds and publishes a new image. The scheduled scan checks the
published images of the current `main`, and builds only the images that aren't
in the registry. An older release that still runs isn't scanned again.

The recipe leaves out the value of `SOURCE_REVISION`. The revision label
therefore names the commit that built the image, not the latest commit.

`ci-image.sh build` reads its inputs from the `ci` target and then runs
`docker build`. Bake has no option for the parent cgroup that limits the
CPUs of this build.

Bake needs `--allow fs.read=DIR` or `--allow fs.write=DIR` for a directory
outside the checkout. Create the directory first. For a missing directory,
Bake asks for access to its parent instead and the build stops.

| Template | Current rule | 目前規則 |
| --- | --- | --- |
| Base image | Put the tag and digest in a literal `FROM … AS name-base`. Later stages refer to that alias, as the API's `runtime` stage refers to `python-base`. | 在字面 `FROM … AS name-base` 指令中指定標籤與摘要。後續階段引用該別名，例如 API 的 `runtime` 使用 `python-base`。 |
| Installer | Use the shared installer when the image already integrates it. The CI image calls `install-ci-image-tools.sh`, which invokes the verified standalone tool installers. `lint` rejects any other direct install command. | 映像已接入共用安裝程式時，請沿用該入口。CI 映像呼叫 `install-ci-image-tools.sh`，再由它呼叫會驗證下載檔的獨立工具安裝程式。`lint` 不接受其他直接安裝的指令。 |
| Runtime user | Set a numeric non-root `USER` in the shipped stage or inherit it from an earlier stage. For example, the API ends with `USER 1000:1000`. | 在交付階段設定非 root 的數字 `USER`，或從先前階段繼承。例如 API 以 `USER 1000:1000` 結尾。 |
| Labels | Keep the existing labels for the image's role. The API, web, web-nginx and reranker use `org.opencontainers.image.revision=$SOURCE_REVISION`. The CI image uses `org.opencontainers.image.source`. Preserve each role's existing `io.depositar.ai.*.version` contract labels. | 保留各映像角色現有的標籤。API、web、web-nginx 與 reranker 使用 `org.opencontainers.image.revision=$SOURCE_REVISION`。CI 映像使用 `org.opencontainers.image.source`。各角色現有的 `io.depositar.ai.*.version` 契約標籤也須保留。 |

The local and hosted `lint` lane runs the Dockerfile guard on all tracked
Dockerfiles under `deploy/docker/` and requires Dockerfiles to live there.
The guard checks the frontend, bases, runtime user and heredoc length, and
runs Hadolint with `.hadolint.yaml`. That configuration keeps the reviewed
`DL3008` apt-version waiver. The shrink-only baseline records the following
findings. Remove an entry when its finding is fixed.

`lint` 在本機與 GitHub CI 執行 Dockerfile 檢查。所有受 Git 追蹤的 Dockerfile
都須放在 `deploy/docker/` 下。檢查涵蓋 frontend、基底映像、執行使用者與
heredoc 長度，並以 `.hadolint.yaml` 執行 Hadolint。該設定保留已審核的 apt
版本豁免 `DL3008`。下列基準僅可縮減，修正一項就移除對應項目。

| Rule | Remaining findings | 仍保留的項目 |
| --- | --- | --- |
| `frontend`, `base-outside-from`, `base-stage` | Frozen OpenSearch recipe uses an ARG for its base and lacks the pinned frontend and build check directives (#910). | 受凍結的 OpenSearch 配方透過 ARG 指定基底，且缺少已固定的 frontend 與建置檢查指令（#910）。 |
| `final-user` | Redis gets its runtime user from the chart. | Redis 的執行使用者由 Helm chart 指定。 |
| `run-heredoc` | The extractor still has a 50-line `RUN` heredoc. | Extractor 仍有一段 50 行的 `RUN` heredoc。 |

Fix the remaining OpenSearch and Extractor findings with each image's next
base-image update because the edits change the catalog backend and document
extractor identities, respectively, and fix Redis when its data volume
ownership changes.

The conversation API, web, reranker and web-nginx images are sealed: a release
builds them from a private copy of their committed inputs. Each image's
`Dockerfile.dockerignore` owns its file set, and
`search/operations/image_recipes.py` applies the rules to the tracked files.
After the leading `**`, a rule admits one named file or every file of one type
in one directory, such as `!search/web/*.py`. A rule without `!` leaves a file
out again. Only the exclusion of test files, such as `**/test_*.py`, covers
every directory. The last matching rule decides, as in Docker.

- A new module in a package admitted by pattern needs no edit.
- A new package, file type or top-level file stays out until a rule admits it.
- The web image borrows modules from API, catalog and operator packages. Its
  ignore file names each one because the rest of those packages needs
  dependencies that the web image lacks. Add the module there when web code
  starts to import it. `tests/deployment/images/test_image_import_closure.py`
  fails when a shipped file imports a module that its image lacks, including
  an import inside a function.
- A rule that admits nothing fails, so remove it with its last file.

The structural check also compares the ordered external stage aliases and image
repositories with the recipe and uses `search/operations/dockerfile.py` to
check `COPY` and `ADD` sources against the image's files. For example, a
tag or digest bump for the web image's `web-python-base` keeps its stage
identity, while copying a missing file or changing the base repository
fails. `tests/deployment/payload/test_source_bundle.py` exercises those cases.
The frozen catalog recipe inputs keep their separate byte pins.

The Python image lock check compares distributions on the isolated import path
of the interpreter used by the service or probe. Trivy inventories the whole
image, including OS packages and packages outside that interpreter's path.

## Entry points

### Make

Use `make help` as the starting point. The current public list is frozen and
may only shrink. `tests/ci/test_ci_scope.py` checks every Make target
name against the explicit allowlist. For example, `make format` delegates
to `scripts/ci/python-lint.sh format`.

| Use | Current targets |
| --- | --- |
| Start and check | `help`, `ci-dev`, `ci`, `lint`, `format`, `regenerate-lint`, `typecheck`, `check-embedded-programs` |
| Tests | `test`, `test-integration`, `test-image`, `verify-api-images`, `test-api`, `test-web` |
| Static checks | `static`, `static-lint`, `static-types`, `static-public-diff`, `static-contribution`, `static-contribution-fixtures`, `static-source`, `static-duplication`, `static-web`, `static-docs` |
| Static deployment checks | `static-k3s-lint`, `static-k3s-fixtures`, `static-observability-lint`, `static-observability-fixtures`, `static-image-policy`, `static-chart-config`, `static-chart-scan`, `static-chart-policy` |
| Product status and inputs | `product-doctor`, `product-status`, `product-sync` |
| Images | `images` |

### CI runner and operator CLI

A shell check step in a workflow is one `bash scripts/ci/ci.sh <ID>` line.
Put the command in `scripts/ci/jobs.toml`. For example, the handbook step
calls `bash scripts/ci/ci.sh docs`, and the `docs` entry calls
`make static-docs`. The runner uses Python 3.11 or newer for TOML support.
It accepts `--local` for jobs with local inputs. Keep triggers,
permissions, services, and other runner setup in workflow YAML.
Use `covered_by` and a `local.command` for a local component whose hosted
parent already runs the check.
`tests/ci/test_jobs_manifest.py` checks the mapping in both directions
and holds the allowlists for setup, workflow control, and platform steps.

Use `depositarai` for product operations. The installed console command
and `python3 scripts/depositarai.py` both enter `search/operations/cli.py`.
For example, use `depositarai stage-catalog --help` to see the existing
catalog staging interface. `tests/operations/test_cli.py` checks help,
argument handling and dispatch without loading configuration for help.

### YAML checks

The shared lint job checks syntax, duplicate keys, anchors, and ambiguous
boolean values in every tracked YAML file. It also rejects unquoted octal
numbers such as `0644`, because YAML 1.1 and 1.2 parsers read them differently. The `truthy` rule checks values
only because GitHub Actions uses the literal mapping key `on`. The check
opts into those rules to keep existing formatting conventions.

These paths contain Helm Go templates. The raw YAML pass skips their source
and yamllint checks the chart fixture profiles after Helm renders them.

- `deploy/charts/observability/templates/`
- `deploy/charts/observability/files/loki.yaml`
- `deploy/k3s/chart/templates/`

The rendered pass also checks YAML stored in ConfigMap values, including
both Loki configurations. The YAML fixtures enable trace storage and product
health to cover those conditional templates. Every tracked plain YAML file
is in scope.

### Lua checks

The shared lint job uses the pinned Luacheck release from the CI image to
check every tracked Lua file against the OpenResty `ngx_lua` standard.
Functions have a cyclomatic complexity limit of 10. The main chunk of a test
has a limit of 30 because a contract test keeps its assertions there.
Its installer verifies the source rock and unpacks the checksummed Ubuntu
Lua 5.4, Argparse, and LuaFileSystem packages beside the launcher.

### Lint coverage

`tests/ci/test_lint_coverage.py` and `web/lint-gates.test.js` compare the
tracked source files with the files that each linter checks. A new source file
outside a linter's scope fails the shared lint job or `web-static`.

### Shell checks

The shared lint job checks every tracked `.sh` and `.bash` file. Two optional
checks apply to the whole tree. `add-default-case` requires a `*)` branch in
each `case`. `require-double-brackets` requires `[[ ]]` in Bash files.

The shared lint job runs these optional ShellCheck checks on changed
shell files. Reviewdog blocks diagnostics on added lines, using the same
base and diff filter as the Ruff import check.

- `check-unassigned-uppercase` catches misspelled or uninitialized environment variable references.
- `avoid-nullary-conditions` makes string tests explicit and catches missing comparisons.
- `check-set-e-suppressed` exposes function and substitution contexts where Bash suppresses errexit.
- `check-extra-masked-returns` catches failed commands whose status is hidden by an enclosing command.

### Programs belong in files

Put a program longer than five lines in a file and call it from the
entry point. For example, the `core-host-tests` manifest job calls
`make test-integration SUITE=core-offline`, which delegates to
`scripts/ci/test-integration.sh`. `scripts/ci/programs_in_strings.py` runs in
`embedded-programs`. It checks Python and shell snippets, shell heredocs,
and composite-action steps at five lines, with a separate 15-line limit
for workflow YAML. The manifest test still requires one line for shell
check steps. Dockerfile `RUN` heredocs use the separate Dockerfile test.

The check accepts no exceptions. `scripts/ci/programs-in-strings.md`
describes what it detects.

## Local and hosted CI

`make ci-dev` runs the checks from `scripts/ci/jobs.toml` in the pinned CI
image. [Check your changes](development.md#check-your-changes) explains how to
run it, choose lanes and read the result. This section explains how it works.

The `ci-image.sh` host launchers support Python 3.9. The job runner inside
the CI image uses a newer interpreter. `LANES` reads the TOML manifest on the
host, so it needs Python 3.11 or newer there.

Without `LANES`, `scripts/ci/ci_image_scope.py` selects checks using the
workflow event and changed paths. For example, a handbook page change selects
`docs`. With `LANES`, the named checks run even if the changed paths would
skip them. `scripts/ci/ci_image_dev.py` runs the selected lanes without
network access or a Docker socket and with a read-only locked environment.
The receipt also lists skipped and hosted lanes. A run with `LANES` records
`partial: true`, and `scripts/ci/ci_image_receipt.py` rejects that receipt
where a full run is required. `tests/ci/test_ci_image_dev.py` verifies scope,
lane selection, hosted deferrals and the clean-checkout requirement.

Test lanes declare required `runner/suite` entries in
`scripts/ci/jobs.toml`. The launcher prints their selected, executed, and
skipped totals by runner. Local receipts store those totals in each lane's
`test_counts` field. A missing suite, an empty selection, an incomplete run,
or a skip without a reason fails the lane. The merge helper checks the
recorded counts against the source manifest before accepting a local receipt.

After a successful bootstrap or run, the local CI cache evicts the least
recently used unlocked environments to keep `CI_IMAGE_CACHE_KEEP` entries
(default 8), always retaining the environment in use.

The local `search-tests` lane uses the same marker and subject-path selection
as `make test-api`. It runs in the pinned CI image with checkout dependencies.
Hosted `core-api` runs that selection in the API test image.

Hosted CI runs the checks that require Docker or hosted services. For
example, `api-images`, `core-api`, `private-website-browser` and `scan`
need a Docker engine for builds, container-backed tests, or scans.
`python-audit` needs the live advisory service. `dependency-review`,
`contribution` and `publish` need GitHub facilities or event data.
`scripts/ci/jobs.toml` records those dependencies with `container` and
`hosted` fields. The hosted workflow or its manifest entry remains the
check of record for those jobs.

The optional [pre-commit hooks](development.md#format-code) `ruff-check` and
`ruff-format` in `.pre-commit-config.yaml` call `scripts/ci/python-lint.sh`,
as the `lint` job does. They read only the changed Python files under
`search/`, `scripts/`, `tests/` and `deploy/`.

### CI scheduling report

Use Python 3.11 or newer and an authenticated `gh` with Actions and pull
request read access. Select an inclusive start and exclusive end in UTC
(or with explicit offsets). Use `--pr 12 34` to capture runs associated
with specific PRs during their lifetimes.

```sh
report_dir=$(mktemp -d /var/tmp/ci-schedule.XXXXXXXX)
python3 -m scripts.ci.ci_schedule_report --repo OWNER/REPO \
  --window 2026-01-01T12:00:00Z 2026-01-01T18:00:00Z \
  --snapshot "$report_dir/raw.json" --json "$report_dir/report.json" \
  > "$report_dir/report.md"
```

Keep raw snapshots private and outside the checkout. Replay one with
`--offline --snapshot FILE --json REPORT`. Capture uses paginated GETs,
waits for quota reset at 50 remaining requests, and caps a capture at
2,000 requests. Use `--max-requests` to lower the cap or split the window.
The snapshot embeds the lane manifest used for replay.

Run counts use unique IDs and their visible conclusions. Job counts
include reruns and skipped records. Runner time sums completed minus
started timestamps for jobs assigned a runner. Sum seconds before rounding
each displayed minute total half up. Calculate the cancelled share from
the unrounded seconds and round to one decimal half up. Queue samples use
started minus created timestamps for runner-assigned jobs. Round the median
half up to a second and use nearest-rank p90. Empty rates and queue samples
display no value.

Draft state uses job start time and the PR's ready and draft timeline events.
Use the Actions PR association when present, otherwise match repository,
head branch and PR lifetime. The draft metric covers repository workflows.
Ready attribution takes the first run per repository workflow within 60
seconds of a ready event and uses its first attempt. The API exposes the PR
trigger but omits its activity subtype, so nearby PR updates can affect
attribution. Match manifest workflow/job IDs and matrix suffixes, with step
names as a fallback. Show unclassified jobs separately. Failure denominators
include successful jobs, failures, timeouts and startup failures. A run fails
a lane type if any of its evaluated jobs of that type fails.

### Python coverage collection

Hosted CI-image steps that run product tests use `run-as-ci-user.sh` to
switch to the image’s `ci` user. The runner owns `RUNNER_TEMP` and creates
later step scripts there. The wrapper grants `ci` ownership of the
individual coverage directories, so later root steps can read shards
through the shared mount. It also adds the checkout and its `.git`
directory to the container's system Git `safe.directory` list, so local
clones of the checkout work even when a test sets its own `HOME`. CI-image jobs mount an anonymous volume at
`/tmp`, like the disk-backed `/tmp` of `make ci-dev`, because the product's
local-storage checks reject the container's overlay root.

In a container job, the `runner.temp` context names the host path, and
the runner maps only the leading host prefix of each input or variable.
The core jobs record the step's runtime `RUNNER_TEMP` in the source gate
and build the coverage file and upload paths from it. Each shard artifact
therefore holds `coverage.*` and `source` at its root, as
`scripts/ci/report-python-coverage.sh` expects. Name `runner.temp` only in
single-line values in container jobs.

The hosted coverage job combines source-matched shards from checkout unit,
core integration, host contract, and runtime tests with CPU-only selections
from the search image, API checkout, and website common suites. It also
measures the offline k3s fixtures with the pinned schemas. The search and
website search-test selections run together so tests in both run once.

Python subprocesses inherit coverage where supported. Docker-backed CI image
network and lock provisioning probes and the website's image-backed runtime
checks remain outside these shards. The isolated launcher tests run a copy
of the source against a fixture manifest and leave those hits unattributed.
The opt-in area-membership test needs frozen data. The embedded release probe
uses a synthetic filename that cannot contribute source hits. Lines reached
only by these checks count as uncovered.

### Changed-line Python coverage

The hosted `python-coverage` job compares the tested PR merge preview
with the PR base and requires 80% line coverage on eligible changes.
Diff-cover counts executable Python lines present in the Cobertura report
and added or modified by the PR. Tests, fixtures, generated Python files,
and lines omitted by coverage.py are outside this calculation. A PR with
zero eligible lines passes. The PR summary and Cobertura artifact are
available on coverage failures.

When available CI fixtures cannot exercise the changed lines in a source file,
record a temporary risk acceptance in the `python-coverage` reviews in
`scripts/ci/exception-registry.toml`. Use a key of the form
`"<PR number> <source path>"` and record the exact `blob` from
`git hash-object <source path>`, the tracking `issue`, `owner`, `reason`,
`reviewed` date, and `expires` date. The review can last up to 30 days.
The gate still checks the remaining eligible lines and the summary states
which files were excepted. Remove the entry once the coverage gap is resolved.

`make ci-dev` measures the unit, offline integration, contract, and
offline runtime lanes alongside CPU-only checkout coverage. Its
`python-coverage` receipt lane combines the five shards and runs the shared
80% gate against the merge base with `origin/main`. Set `COVERAGE_PR` to the
PR number when using a reviewed exception. The lane log records the percentage.

Hosted PR CI also combines the Docker runtime shard. For local comparisons,
`coverage_exclusions` on the Docker lane in `scripts/ci/jobs.toml` identifies
exact statements observed to be covered only by that shard. The local report
omits their uncovered lines for the declared Git blob and prints the file
names. All remaining statements in those files still count. For source edits
that change the blob, use fresh offline and Docker shard evidence to review
and update the exact line declarations. The hosted gate measures every
eligible line from its combined coverage.

### Python size and changed-line checks

The `lint` lane runs these checks. Use `make ci-dev LANES=lint` to run them
locally. They compare your branch with the point where it left `origin/main`
locally, with the PR base SHA for a pull request, and with the previous tip for
a push to `main`. To reproduce a specific comparison, set `CI_DEV_BASE` to its
commit.

- Complexipy limits cognitive complexity to 15 per Python function.
  Extract an independent decision into a helper or use guard clauses to
  reduce nesting.
- Production Python modules under `search/`, `scripts/` and `deploy/`
  have a 1,000-line ceiling. Move an independent responsibility to a
  separate module when a file exceeds its ceiling.
- Ruff `PLR0913` limits new or expanded signatures to seven parameters
  using Ruff's parameter-counting rules. Group related inputs or split
  the operation.
- Ruff `ARG003` and `ARG004` check unused class and static method parameters
  across the tree.
- Ruff checks for exception logging without an active exception
  (`LOG004`, `LOG014`) across the tree.
- Ruff catches logging `extra` keys that collide with reserved record
  fields (`G101`) across the tree.
- Ruff catches strings formatted before gettext can look up their
  translation (`INT001`, `INT002`, `INT003`) across the tree.
- Reviewdog checks Ruff diagnostics on added or edited lines for
  `ARG001`, `B023` (loop-variable capture), `N804`/`N805`/`N818` (method
  receiver and exception names), `PERF401` (list-building loops), `PTH`,
  `S605` (starting a process with a shell), and selected `ASYNC`, `PLW`,
  `SIM`, `TRY` and `UP` rules. The async checks catch missing awaits,
  ineffective timeouts and calls that block the event loop. Pyupgrade
  uses the Python 3.9 default and per-file targets in `ruff.toml` and
  preserves annotations that need runtime typing on Python 3.9. The
  selection and rule exclusions live in
  `scripts/ci/ruff-changed.toml`.

The cognitive-complexity, module-length and signature checks compare the files
that changed since the merge base, following Git renames. A function or module
over its limit may keep or reduce its size. It fails if it grows, even when
another one shrinks, and a new or renamed function over the limit fails. A
missing merge base also fails. A clean checkout of `main` compared with itself
has no changes to judge, so the checks print the number of files compared and
pass.

## Adding something new

- **Python dependency.** Add it to the consuming group in
  `dependencies/pyproject.toml`. With the pinned uv, run
  `uv lock --project dependencies`, review and commit `dependencies/uv.lock`,
  and install and test the affected profile.
- **Standalone tool.** Add the version, URL, and checksum to
  `scripts/ci/tools.env`. Use a shared installer wrapper backed by
  `install-common.sh`. Wire the same wrapper into its consumers and run
  `lint`.
- **Image.** Add a Dockerfile and its context allowlist. Declare the base
  stages, add the Dockerfile directory to Dependabot, and update the build
  recipe, `deploy/docker/bake.json` and the scan inventory if the image is
  shipped. Run `image-policy` and the affected recipe tests. Check the
  corresponding hosted build and scan when the PR runs.
- **CI check.** Put the program in a file and add an ID to
  `scripts/ci/jobs.toml`. Set scope, inputs, and any hosted dependency.
  Call the ID once per workflow check step and run the manifest test and
  the affected job.
- **Make target.** Reuse an existing target, manifest job, or operator
  command. Keep the allowlist shrink-only. When retiring a target, remove
  its callers and its entry in `tests/ci/test_ci_scope.py`.
