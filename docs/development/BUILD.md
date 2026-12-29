# Versions, images and checks

Read this page when you change a dependency, a container image, or a check of CI. For any
other change, [Make your first change](../guide/development.md) is enough.

Suppose you want a newer Hadolint. You change its version, address and checksum in
`scripts/ci/install/tools.env`, and nothing else. The installer, the CI image and the tests
all read that file. Most versions in this repository have only one such place, and a table names
[those with more](#versions-that-you-move-by-hand).

`tools.env` also decides the CI image, and GitHub lets a fork publish no image here. So the job
`prepare-ci-image` fails in a pull request from a fork. Test the change with `make ci-dev`, which
builds the image on your machine, and write that in the pull request. The maintainer publishes the
image from a branch of this repository, and then starts your checks again.

## Where each version stands

| What | Where | Updated by |
| --- | --- | --- |
| Python packages | A group in `dependencies/pyproject.toml`, with the hashes in `dependencies/uv.lock` | Dependabot |
| Packages of the page | `web/package.json` and its lock | Dependabot |
| The search for copied code | `scripts/ci/source/jscpd/package.json` and its lock | Dependabot |
| Base images | The `FROM` line of a Dockerfile, with tag and digest | Dependabot, with [exceptions](#versions-that-you-move-by-hand) |
| Images that others build | `deploy/k3s/chart/workloads.yaml`, `deploy/k3s/gpu/device-plugin.yaml`, `deploy/charts/observability/values.yaml`, `deploy/edge-tls/vm.compose.json` and `src/depositarai/operations/image_recipes.py` | You, once a month |
| GitHub Actions | The `uses:` line, with the full SHA and the version as a comment | Dependabot |
| Python, Node and uv, and single programs such as Helm or Trivy | `scripts/ci/install/tools.env` | You |
| Packages of the operating system | `scripts/ci/install/os-packages/`, one list for each distribution | You |

`tests/ci/source/test_versions.py` and the `lint` check fail if one of these versions stands in a
second place, or if two places disagree.

## Update a version

**A Python package.** Change it in `dependencies/pyproject.toml`, and renew the lock with the uv
version of `tools.env`:

```sh
uv lock --project dependencies
```

Update Transformers, Tokenizers and Hugging Face Hub together, because the reranker needs versions
that fit each other and its base image. `bash scripts/ci/source/python-audit.sh` looks for known
vulnerabilities in all Python packages.

**A program.** Change version, address and checksum in `tools.env`.

**A package of the operating system.** There are two kinds of lists:

- `[ci]` has exact versions from one dated snapshot of Ubuntu. Change the date and the versions
  together.
- `[runtime]` has only minimum versions, for security repairs that the base image doesn't have
  yet. Take the number from the advisory of the distribution. When a newer base image has the
  repair, delete the line.

Then commit, run `make ci-dev`, and wait for the scan of the images on GitHub.

### Versions that you move by hand

Dependabot can't change these, because each of them stands in more than one file. A comment in
`.github/dependabot.yml` gives the reason for each.

| Version | Change together |
| --- | --- |
| Python, Node, uv | `tools.env` and every `FROM` line that uses them |
| Ubuntu | The base of the CI image, the `[ci]` list, and in `tools.env` the address of Python and the Docker packages |
| nginx | `deploy/docker/web-nginx/Dockerfile` and `deploy/edge-tls/vm.compose.json` |
| Playwright | `@playwright/test` in `web/`, and the image `playwright-base` in `deploy/docker/ci/Dockerfile`, which brings Chromium. Dependabot opens one pull request for each. Put both into one, because each fails alone. |
| Java | The Temurin pin in both the extractor and CI Dockerfiles. Change the major version only between long-term releases. |
| Redis | The base image, after you have read the comment about old files |

A new base image of OpenSearch also needs a [new version of the
catalog](../guide/reference/catalog-build.md).

## Install in one way

Every tool has one script that installs it and checks its hash:

| What | Command |
| --- | --- |
| Python packages, or the packages of a check | `bash scripts/ci/install/packages.sh DIRECTORY NAME`, for example `dev` or `docs` |
| Packages of the page | `bash scripts/ci/install/install-npm.sh web` |
| One program | `bash scripts/ci/install/install-tool.sh TOOL DIRECTORY` |
| Packages of the operating system, in a Dockerfile | `scripts/ci/install/install-os-packages.sh` |

Call these scripts from workflows, Dockerfiles and guides. A direct call of pip, npm or APT anywhere
else fails in `lint`, and so does a download that goes straight into a shell. The hooks in
`.pre-commit-config.yaml` look for the usual forms, so they don't find every one.

**Requests in a guide** need limits, a certificate, and no password on the command line:

```sh
curl --disable --fail --silent --show-error --max-time 10 --max-filesize 1048576 \
  --noproxy '*' --proto '=https' --cacert "$ca" --netrc-file "$netrc" \
  --url "$url" | jq -e '.ready == true' >/dev/null
```

For a port on your own machine, add `--connect-to "$address"`.

## Images

`deploy/docker/bake.json` lists the images, and `make images` builds those that the site runs.
Each has a folder in `deploy/docker/` with two files:

- **`Dockerfile`.** Each base image has a name that ends in `-base`, and later stages use that
  name. The last stage is the one that we ship, and it runs as a numeric user other than root.
- **`Dockerfile.dockerignore`.** It leaves out everything and then admits single files, or all
  files of one type in one folder. A file that no rule admits isn't in the image. A new module
  in a folder that is already there needs no change.

The image of the website server takes only single modules of the search API and the catalog, so
its list names each of them. If the website server begins to import another one, add it there.
`tests/deployment/images/test_image_import_closure.py` tells you if you forget it.

### From a merge to the registry

After a merge, `main` builds, scans, publishes and signs the images. The tag is a hash of
everything that goes into the image: the Dockerfile, the files, and the entry in `bake.json`. If
an image with this hash is already there and signed, nothing is built. So a change of a page
doesn't make a new image, and the revision in an image names the commit that built it, not the
newest one.

The site, the scans and `make ci-dev` accept only images that `main` has signed. The images are
public, so nothing private may go into a build.

A published image never changes, and its packages get older. When the scan finds a vulnerability
that has a repair, raise the version as above. This changes the hash, and `main` builds a new
image.

## Add something

- **A program:** its steps into `install-tool.sh`, and the rest into `tools.env`.
- **A folder or module directly below `src/depositarai/`:** also into the ordered list of the
  Import Linter in `pyproject.toml`. It can import only what stands below it.
- **A value of the chart:** into `values.yaml` and `values.schema.json` in `deploy/k3s/chart`.
  Helm refuses a name that the schema doesn't have.
- **An image or a check:** see below.

### Add an image

`bake.json` is the only list of our images. The scans, the hash of an image and `make ci-dev`
read it, so a new target there is built, checked and scanned.

1. Make the folder `deploy/docker/NAME/` with both files, and add it to
   `.github/dependabot.yml`.
2. Add the target `NAME` to `bake.json`, with the fields that the others have. If its
   `Dockerfile.dockerignore` admits all files of a type, add the target `NAME-context` too, as
   for `web`. It lists the files that Docker gets, and a check compares them.
3. If Python is in the image, add it to `PROFILES` in
   `scripts/ci/images/image_python_lock.py`. The scan then compares its packages with our lock.
4. If the site runs it, add it to the group `k3s` in `bake.json`, and to the chart in
   `deploy/k3s/chart`: the container to `workloads.yaml`, its Pod and what it may reach to
   `templates/workloads.yaml` and `templates/network.yaml`, and its name to `images` in
   `values.schema.json`. The tests need a pin for it in `tests/deployment/k3s/values.yaml`.

`make test TESTS="tests/ci tests/deployment tests/operations"` names what is missing. Some tests
of the chart state how much all containers reserve together. Change the sums there.

After the merge, GitHub keeps the new package private. A maintainer makes it public in the
settings of the package, or no other machine can download the image.

### Add a check

Use a setting of a tool that we already have, such as a rule of Ruff or a `pygrep` hook in
`.pre-commit-config.yaml`. A program of our own needs two real defects that it would have
stopped. Name them in the pull request. Repair what the new rule finds in the whole repository
in the same pull request.

If it really needs an entry of its own:

1. Add it to `scripts/ci/jobs.toml`, with its command and when it runs.
2. Add one step to the workflow, `bash scripts/ci/ci.sh NAME`.
   `tests/ci/runner/test_jobs_manifest.py` compares the two.

A new check gets no `make` target. The six targets are for people.

**Programs belong in files.** A program of more than five lines in a workflow, a Dockerfile or a
string gets a file of its own, because no linter reads it otherwise. Scripts end in `.py`, `.sh`
or `.bash`.

## How CI chooses

`scripts/ci/ci.sh` runs one entry of `jobs.toml`, on GitHub and on your machine. Which entries
run depends on the files that changed:

- The Python tests and `lint` always run.
- `docs` runs for the handbook, `website-browser` for the page and for the Python code
  behind it. The patterns are in `scripts/ci/runner/changed_scope.py`.
- Images are built and scanned if something changed that goes into them.

`make ci-dev` uses the same rules. An entry with `hosted` runs only on GitHub, and the entry says
why. An entry with `container = true` needs Docker.

**The CI image** has every program that a check needs. It includes the JARs from
`deploy/docker/extractor/jars.lock` so you can test the PDF and CSV parsers offline.
The other locked packages come separately. Your machine needs only Docker and Python 3.9 or
newer, or 3.11 for `LANES`. So the programs in `scripts/ci/runner/` that `make` starts must run
with Python 3.9.

**The one difference.** On GitHub, root owns the files and another user runs the tests. On your
machine, both are you. `private_files.py` refuses files of another user, so a test that gives it
a file of the repository passes for you and fails on GitHub. Copy the file to `tmp_path` first.

**Where to look.** These files in `scripts/ci/runner/` choose and run the checks:

| Question | File |
| --- | --- |
| Why was a check skipped? | `changed_scope.py` for one job of the workflow `CI`, `ci_image_scope.py` for all checks of `make ci-dev` |
| What does `make ci-dev` do, and what is in its receipt? | `ci_image_dev.py`. The order of the checks is in `ci_image_graph.py`, their share of the CPUs in `ci_worker_budget.py`. |
| What do `make test` and `make format` do? | `ci_image_run.py` |
| How does the CI image start, and with which packages? | `ci_image.py` |
| Why does a run wait? | `ci-image.sh`, which all three commands start first |
| What does a check get that needs Docker? | `ci_dev_containers.py` |
| Which tests belong to which job? | `run-pytest.sh` |

### Coverage

The check `python-coverage` compares the changed lines with `main` and needs 80% of them to be
covered. It counts what the Python tests reach, also in a process that they start. It doesn't
count what runs only inside a container, so test the logic outside. There are no exceptions.

### Limits for size

- A function has a cognitive complexity of at most 15 (Complexipy) and a McCabe complexity of at
  most 10 (Ruff).
- A Python file has at most 1,000 lines, and a shell script in `scripts/` at most 100.
- A function has at most seven parameters.

Some older functions are above a limit. They may stay or get smaller, but not grow. The test files
that are still too long stand in `scripts/ci/source/lint.sh`, until somebody splits them.

### Rules that surprise people

- **YAML:** no unquoted octal number such as `0644`, because two versions of YAML read it
  differently. Templates of Helm are checked after Helm has filled them in.
- **Shell:** each `case` needs a branch `*)`. `[[ "$(command)" == value ]]` fails, because it hides
  that the command failed. Put the result in a variable first. If the CI runner sets a
  variable, begin the script with `: "${RUNNER_TEMP:?}"`.
- **Shell arrays:** put quotes around the keys, `["core-host"]=`. Without them, `make format` takes
  the hyphen for a minus sign and changes the key.

## Exceptions

Every exception needs a reason that a reader finds beside it. A test or a hook checks each kind,
and a kind that isn't in this table isn't allowed, for example `type: ignore`.

| Exception | Where | What it needs |
| --- | --- | --- |
| Ruff, ESLint, ShellCheck | In the line | The exact rule, and the reason in a comment beside it. It fails when nobody needs it any more. |
| Ruff for a whole file | `ruff.toml` | A reason. Seven parameters are the limit, 13 for the files in the list. |
| zizmor, an update that Dependabot must not make | The line above | The reason and `Review by YYYY-MM-DD`, at most 30 days ahead. A few that stay for good need only the reason. |
| A vulnerability | `container-allowlist.json`, `chart-config-allowlist.json` and `python-lock-allowlist.json` in `scripts/ci/images/`, `python-audit-allowlist.json` in `scripts/ci/source/` | Exact versions, `owner`, `reviewed`, `reason`, and `expires` at most 30 days later. For a finding in a program or library also `files`, the paths that the scan prints. |
| A value in public text | `.github/security/public-text.toml` | A group with a reason |
| An old secret that is none | `.gitleaksignore` | Commit, file and line, and a comment that says what is there |
| Old findings of ESLint | `web/eslint-suppressions.json` | Nothing new. The list only gets shorter. |

When a date is over, the daily run on `main` fails, and GitHub opens the Issue "Main is failing".
Its test lists what needs a review. A pull request fails only for a date that it changes. Look at
the exception again. Then remove it, or write a new date and a new reason. For an image, look up
its newest release and its other builds first, and write in the reason which version you looked
at.
