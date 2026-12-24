# Where things are

This page helps you to find a file, and to choose the place for a new one. To follow one search through
the code, use the page [Follow one search](../guide/reading-the-code.md).

## The folders

| Folder | What is in it |
| --- | --- |
| `web/` | The page in the browser, with React and TypeScript. Its tests are in `web/tests/`. |
| `src/depositarai/` | All Python programs of the site ([overview](../../src/depositarai/README.md)) |
| `src/depositarai/website_backend/` | The website server. The browser talks only to it. |
| `src/depositarai/api/` | The search API: understanding a message, searching, and the AI overview ([overview](../../src/depositarai/api/README.md)) |
| `src/depositarai/conditions/` | The conditions of a search, such as dates, places and formats, and how a dataset is compared with them |
| `src/depositarai/catalog/` | The catalog file: building, checking and reading it ([overview](../../src/depositarai/catalog/README.md)) |
| `src/depositarai/reranker/` | The service that sorts the results |
| `src/depositarai/operations/` | The programs of an operator: copying metadata, filling the index, releases, certificates ([overview](../../src/depositarai/operations/README.md)) |
| `tests/` | The Python tests, mostly in the same folders as the code. Tests in `tests/integration/` start real services. |
| `deploy/` | Images, Helm charts, timers, and settings without secrets ([overview](../../deploy/README.md)) |
| `scripts/` | Programs that you start by hand or that CI starts. `scripts/depositarai.py` has the commands of the site. |
| `dependencies/` | The versions of all Python packages |
| `skills/` | A skill with which coding agents search a catalog |
| `docs/` | `docs/guide/` is the handbook, which is also a website, and `docs/theme/` has a few templates for that website. `docs/development/` is for maintainers, such as the page [Only on our own machine](TEST_SITE_MACHINE.md), and [Settings](../REFERENCE.md) lists the values of a site. |

## Files at the top level

**The top level is only for files that a tool or a platform expects there.** Everything else goes into a
folder.

Git and GitHub:

| File | What it does | Why it is here |
| --- | --- | --- |
| `.github/` | CI, Dependabot, and the forms for Issues and pull requests | GitHub reads the CI and Dependabot files only there. |
| `.gitignore`, `.gitattributes` | Which files stay out of Git, and which are binary or generated | They count only for their own folder and what is below it. |
| `.git-blame-ignore-revs` | Lists commits that only moved or formatted code, so that `git blame` shows who really wrote a line | GitHub reads it only here. |

GitHub uses the last one by itself. For your own Git, type this once:

```sh
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

Settings that a tool finds by itself, so that your editor, pre-commit and CI use the same ones:

| File | What it does | Why it is here |
| --- | --- | --- |
| `Makefile` | The commands `make …` | `make` looks in the folder where you type it. |
| `pyproject.toml` | The Python package, and the settings of pytest, coverage, the type check and the import rules | These tools look in the folder where they start. |
| `conftest.py` | Settings and checks for all Python tests | pytest reads it for every test below it. It would also find it in `tests/`, but the file looks for `scripts/ci/jobs.toml` next to itself. |
| `ruff.toml`, `eslint.config.mjs`, `.editorconfig` | Rules for Python, for JavaScript outside `web/`, and for shell scripts | The tools look in the folder of each file and then upwards. Here, one file is enough for all folders. |
| `.hadolint.yaml`, `.yamllint.yml` | Rules for Dockerfiles and YAML files | The tools look in the folder where they start. |
| `.pre-commit-config.yaml` | The checks before each commit | pre-commit looks for it at the top of the repository. |
| `mkdocs.yml` | The menu and the look of the handbook | MkDocs looks in the folder where it starts. |

Pages for people:

| File | What it does | Why it is here |
| --- | --- | --- |
| `README.md` | What this is, and where to start | GitHub shows it on the first page. |
| `CONTRIBUTING.md`, `SECURITY.md` | How to send a change or report a security problem | GitHub links to them where people need them. It would also find them in `docs/`. |
| `AGENTS.md` | Rules for coding agents | They look for it at the top of the repository. |
| `STYLE.md` | How we write code and pages | No tool needs it here. It is next to `CONTRIBUTING.md`, because the same people read both. |

## Where a new file goes

| New file | Place |
| --- | --- |
| Part of the page in the browser | `web/src/`. What a search is doing belongs in `web/src/search/`, and requests in `web/src/api/`. |
| A rule about dates, places or formats of a search | `src/depositarai/conditions/` |
| Understanding a message, or answering it | `src/depositarai/api/conversation/` |
| Searching the index, or sorting results | `src/depositarai/api/retrieval/` |
| Anything about downloading metadata | `src/depositarai/operations/metadata_sync/`. The builder in `catalog/build/` never downloads. |
| A command for operators | `src/depositarai/operations/cli.py`, and its work in a folder next to it |
| A program that only CI needs | `scripts/ci/` |
| An image | `deploy/docker/<name>/`, with a `Dockerfile.dockerignore` |
| A test | The folder in `tests/` with the name of the package. Helpers for several tests go to `tests/support/`. |
| A page for users, operators or new developers | `docs/guide/`, with a line in `mkdocs.yml` |
| Details of one part | The page in `docs/guide/reference/` that explains this part |

A file is named after its task, without the name of its folder. See the
[naming rules](../../STYLE.md#file-and-directory-names).

**Not in Git:** models, the index, copies of the metadata, secrets, logs, and raw results of
measurements. They lie in private folders outside the repository.

## When you add or move a module

Some places list files or folders, and must know about the change. CI finds most of what is missing, but
it helps to know them:

- **The images.** `Dockerfile.dockerignore` in `deploy/docker/<name>/` names the folders that an image
  gets. A new file in one of them needs nothing. A new folder needs a line. Packages that only tests
  or linters need belong to the stage `tests` in `deploy/docker/api/Dockerfile`, so that the image of
  the site stays without them.
- **Who may import whom.** `[tool.importlinter]` in `pyproject.toml` has the order of the packages. A
  package imports only from those below it. A new package needs a place there.
- **What makes the catalog.** `SOURCE_FILES` in `src/depositarai/catalog/build/identity.py` lists the
  files whose content decides how a catalog looks. If the result changes,
  [raise `RECIPE_VERSION`](../guide/reference/catalog.md#change-how-it-is-built). Never give an old catalog a
  new version to avoid building it.
- **The old name.** Change all callers and delete it. We keep no second path to the same module.

Before you join two similar functions, check that both trust the same input and fail in the same way.
[STYLE.md](../../STYLE.md#shared-rules) says when to share.
