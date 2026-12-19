# Code and documentation style

These conventions reduce maintenance and handoff costs. Use the root
`ruff.toml`, pinned tools, and CI for mechanical checks. Review ownership
boundaries, names, and explanations for clarity. Read the surrounding code
before editing and make style improvements in focused batches.

## File and directory names

- Use directories for domains and filenames for responsibilities within them.
  For example, `deployment/public_entry/` contains `profile.py`, `host.py`,
  `preflight.py`, and `updates.py`.
- Mirror source domains in tests. Keep the `test_` discovery prefix, as in
  `tests/unit/deployment/public_entry/test_profile.py`. Name shared fixtures
  for their purpose.
- Keep filenames required by tools, including `__init__.py`, `Dockerfile`,
  matching `Dockerfile.dockerignore` files, and dependency locks.
- Name flat CLI entries under `scripts/` so their purpose is clear at the
  command line, as in `prepare_search_models.py`. When renaming an entry,
  update imports, test entry points, and source packaging together.

## Python

- Use four spaces for indentation, UTF-8, LF, and double-quoted strings. Use the
  Ruff formatter and E501 with a 79-character line limit. Wrap comments and
  strings that the formatter leaves untouched. Keep built-in E501 exceptions for
  URLs and similar cases.
- Use `snake_case` for functions and variables, `CamelCase` for classes, and
  `UPPER_CASE` for constants. Choose names that explain their purpose.
- Make dependencies visible in imports. Use explicit paths across ownership
  boundaries and avoid wildcard imports. Keep package initializers lightweight
  and free of secret reads, model startup, and Docker operations. When moving a
  module, update its callers and remove the old entry point.
- Keep each step compact. In longer functions, separate steps with one blank
  line. Extract decisions, validation, and state transitions from I/O when they
  can be understood and tested independently. Add classes, files, and shared
  utilities only when they have a distinct responsibility.
- Prioritize types for HTTP contracts, cross-module interfaces, and important
  state. Update older annotations when editing related code. Apply stricter type
  checks incrementally.

Python lint uses Ruff and Vulture from the `lint` group in
`dependencies/uv.lock`. CI also installs the `lint-ci` group.
`ruff.toml` enables `E4`, `E7`, `E9`, `F`, `E501`, and flake8-bugbear (`B`).
The [changed-line gate](docs/guide/build-style.md#python-size-and-changed-line-checks)
checks `B023` for closures that capture loop variables. Propose new rules
separately and explain their benefit.

`search/catalog/formats.py` reads `parts.port` to validate a URL port. Ruff
ignores `B018` in that file. The next catalog recipe change should replace
that expression with an explicit check, preserve the `ValueError` behavior,
and remove the exception.

Create and activate a virtual environment outside the repository. Install the
pinned uv release and lint dependencies.

```sh
python3 -m venv "$LINT_ENV"
. "$LINT_ENV/bin/activate"
bash scripts/ci/install-uv.sh "$LINT_ENV/bin"
bash scripts/ci/python-lint.sh install
make lint
```

`make lint` runs the Ruff lint and formatter checks, Vulture, and complexity
checks. It verifies tool versions and performs read-only checks on the source.
To apply the formatter, run `make format` and inspect the diff. Both commands
use `python3` from the active environment and can run without Docker. CI uses
the same entry points and root configuration. Website and calendar checks must
include `ruff.toml` even when they mount only part of the source tree.

Every function under `search`, `scripts`, `tests`, and `deploy/docker` must
pass the McCabe complexity limit of 10 (Ruff `C901`). The check includes new
files automatically. Split complex functions by responsibility, for example
by extracting an independent check or dispatching to small event handlers.
The limit also applies to catalog recipe files (`DATA_FILES` in
`search/operations/catalog/backend.py`). Fix violations in the code without
`noqa`, baselines, or broad exclusions. A byte change in a recipe file makes
existing catalogs incompatible, so bundle structural cleanup with a recipe
change. `make lint` reports C901 violations with the other Ruff diagnostics.

Ruff checks unused imports and locals with `F401` and `F841`, and unused class
and static method parameters with `ARG003` and `ARG004`.
`bash scripts/ci/python-unused.sh` runs pinned Vulture and rejects unused
parameters and unreachable code at 100% confidence. For overrides and
callbacks whose signatures the standard library requires, the script lists
exceptions by filename and name. Document the interface behind each new
exception. Review lower-confidence findings before deleting code. Static
references alone cannot establish whether a feature is still in use. Check
entry points, dynamic loading, and deployment inputs.

## Comments and docstrings

Use names and structure to describe what the code does. Use comments for
rationale, invariants, and constraints the types cannot express. Keep
conversation, task, and review history in the corresponding work records.

Use docstrings for important public interfaces, with a complete sentence that
describes the action. Put a blank line after the summary when adding detail.
Omit a docstring when the function is self-explanatory. Document parameters,
return values, errors, units, ownership, data shapes, and side effects as
needed. For individual parameter descriptions, use Sphinx fields such as
`:param name:`, `:return:`, and `:rtype:` consistently in that docstring.
Use inline `#` comments to explain implementation choices and constraints.

Keep the rationale for security checks close to the implementation. Before
sharing validation across callers, confirm that their trust boundaries match.
Preserve rejection conditions, error classes, and recovery contracts.

## Documentation

- Start with the reader's task, then give the context and steps they need.
  Keep the README focused on product scope and entry points. In operations
  guides, include prerequisites, commands, expected results, and recovery.
- Keep the handbook in `docs/guide/`, organized around use, deployment,
  architecture, and development. Index API details, operational settings, and
  design background in the [technical reference](docs/REFERENCE.md).
- Describe current component responsibilities, data flow, and rationale in
  architecture docs. Keep proposals in Issues and PRs. Give each procedure
  or interface one primary location and link to it from other pages.
- Keep test results, commit SHAs, acceptance checklists, and progress in PRs
  and CI. Describe a limitation in the guide when it affects what readers
  can do or decide.
- Document current operations, contracts, and design trade-offs. Use Git for
  retired entry points and acceptance history. Keep versioned measurement
  JSON with its source and comparison conditions.
- Write documentation and code comments in English. The product UI keeps the
  zh-TW and en locales. See the [documentation index](docs/README.md) and
  [repository layout](docs/development/REPOSITORY_LAYOUT.md).

MkDocs builds the handbook from `docs/guide/`. Check navigation, links, and the
local preview after editing. See the development guide for commands.

## Website

Run `npm run lint` in `web/` to check product source, tests, acceptance
scripts, and top-level JS and TS configuration. `web/eslint.config.js` uses
the recommended ESLint, typescript-eslint, and React Hooks rules. Product
TypeScript also uses `strictTypeChecked`, a cyclomatic complexity limit of
10, and a cognitive complexity limit of 15. Existing findings are recorded in
`web/eslint-suppressions.json`. Fix new findings and prune unused entries
with `npm run lint:eslint -- --prune-suppressions`. Product JSX checks keyboard
handlers for custom click and mouse handlers and disallows access keys.
ESLint uses TypeScript 6 APIs. TypeScript 7 and Vite build the app.

The source settings in `web/tsconfig.json` enable `noImplicitReturns`,
`noUnusedLocals`, and `noUnusedParameters`. Verify whether exported entry points
are still needed by checking their callers. `make static-web` runs lint,
Prettier, the web gate tests, both TypeScript checks, and the build in local
and hosted CI.

## Commits and verification

Separate formatting, refactoring, and behavior changes. Explain each batch's
purpose and list the checks you ran. Start with affected tests, then complete
the required checks before merging. `make test`, `make test-integration`, and
`make test-image` run the core tests used by the `validate` gate. Use the [CI workflow](.github/workflows/ci.yml) to check
the separate website OSS and browser jobs, their selection rules, and their
combined result. Test behavior, contracts, or meaningful evidence. Avoid
assertions on incidental layout or duplication in documentation.

When adding or moving a product module, check source allowlists, Docker
`COPY` inputs, and import verification inside the image. Run GPU experiments
when inference, model, retrieval, or performance changes need them.

The readability and documentation principles draw on the
[SOLVCON style guide](https://github.com/solvcon/solvcon/blob/da2315ab2d37becd7d4f2124ae6f3857f0f508a2/STYLE.md).
This file, `ruff.toml`, and CI define the checks for this repository.
