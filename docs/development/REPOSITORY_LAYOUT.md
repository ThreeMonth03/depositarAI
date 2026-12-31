# Where things are

This page helps you to find a file, and to choose the place for a new one. To see how the parts work
together, read [Follow one search](../guide/reading-the-code.md).

## The folders

| Folder | What is in it |
| --- | --- |
| `web/` | The page in the browser, with React and TypeScript. Its tests are in `web/tests/`. |
| `src/depositarai/` | All Python code of the site. The next table explains its folders. |
| `tests/` | The Python tests, mostly in the same folders as the code. Those in `tests/integration/` start real services. |
| `deploy/` | Images, Helm charts, timers, and [settings without secrets](../../deploy/README.md) |
| `scripts/` | Programs that you start by hand or that CI starts. `scripts/depositarai.py` has the commands of the site. |
| `dependencies/` | The versions of all Python packages |
| `skills/` | A skill with which coding agents search a catalog |
| `docs/guide/` | The handbook, which is also a website. `docs/theme/` has a few templates for it. |
| `docs/models/` | How we trained the models of our own, on which data, and how good they are |
| `docs/development/` | This page, [MAINTAINING](MAINTAINING.md), [HANDBOOK](HANDBOOK.md), [BUILD](BUILD.md), and [our own site](OUR_SITE.md) |

In `src/depositarai/`, a folder imports only from the rows below its own, and not from another
folder in its row. CI checks this with the `layers` in `pyproject.toml`.

| Folder | What is in it |
| --- | --- |
| `operations/` | The [commands of an operator](../../src/depositarai/operations/README.md): copying metadata, filling the index, releases, certificates |
| `website_backend/` | The website server. The browser talks only to it. Its settings are in `settings.py`. |
| `trace/` | Searches that visitors share with us |
| `quality/` | Comparing the answers of the site with what you expected |
| `api/` | The search API. `conversation/` reads a message and answers it, and `retrieval/` searches the index. The messages between the servers are in `conversation/wire/`. |
| `conditions/`, `reranker/`, `extension.py` | The conditions of a search, and how a dataset is compared with them. The service that sorts the results. [All that the agents and tools of an operator may import](../guide/operations/your-own-agents.md): a change here breaks their code. |
| `words/` | No code, only what people write for a month, a county, a format or a licence, with one folder for each language |
| `catalog/`, `http_server/` | Building, checking and reading the catalog file. What both web servers share. |
| `transport/` and single files | Requests, settings, secrets and private files |

## The top level

The top level is only for files that a tool or a platform expects there. Everything else goes into a
folder.

| File | What it does | Why it is here |
| --- | --- | --- |
| `README.md`, `CONTRIBUTING.md`, `SECURITY.md` | What this is, how to send a change, how to report a security problem | GitHub shows them or links to them. |
| `LICENSE`, `CITATION.cff` | The licence of the code, and how to cite it | GitHub shows both beside the code. |
| `AGENTS.md` | Rules for coding agents | They look for it here. |
| `STYLE.md` | How we write code and pages | No tool needs it here. It is next to `CONTRIBUTING.md`, because the same people read both. |
| `Makefile` | The commands `make …` | `make` looks in the folder where you type it. |
| `pyproject.toml` | The Python package, and the settings of pytest, coverage, the type check and the import rules | These tools look in the folder where they start. |
| `conftest.py` | Settings and checks for all Python tests | pytest reads it for every test below it. |
| `ruff.toml`, `eslint.config.mjs`, `.editorconfig` | Rules for Python, for JavaScript outside `web/`, and for shell scripts | The tools look in the folder of each file and then upwards. |
| `.hadolint.yaml`, `.yamllint.yml` | Rules for Dockerfiles and YAML files | The tools look in the folder where they start. |
| `.pre-commit-config.yaml`, `mkdocs.yml`, `mkdocs.zh-TW.yml` | The checks before each commit, and the menus of the handbook | Both tools look here. |
| `.github/` | CI, Dependabot, and the forms for Issues and pull requests | GitHub reads them only there. |
| `.gitignore`, `.gitattributes`, `.gitleaksignore` | What stays out of Git, which files are binary or generated, and old secrets that are none | Git and Gitleaks look here. |
| `.git-blame-ignore-revs` | Commits that only moved or formatted code, so that `git blame` shows who really wrote a line | GitHub reads it only here. |

For your own Git, turn the last one on once:

```sh
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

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
| A page for users, operators or new developers | `docs/guide/`, with a line in `mkdocs.yml`, and for a Chinese page in `mkdocs.zh-TW.yml` |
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
- **What makes the catalog.** Mostly the code in `src/depositarai/catalog/build/`. If its result
  changes, [raise `RECIPE_VERSION`](../guide/reference/catalog-build.md). Never give an old catalog
  a new version to avoid building it.
