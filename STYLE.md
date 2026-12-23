# Code and documentation style

These conventions reduce maintenance and handoff costs. Use the root
`ruff.toml`, pinned tools, and CI for mechanical checks. Review ownership
boundaries, names, and explanations for clarity. Read the surrounding code
before editing and make style improvements in focused batches.

## File and directory names

- Use directories for domains and filenames for responsibilities within them.
  For example, `deployment/public_entry/` contains the ingress profile,
  identity adapter, and quota policy.
- Mirror source domains in tests. Keep the `test_` discovery prefix, as in
  `tests/deployment/public_entry/test_profile.py`. Name shared fixtures
  for their purpose.
- Keep filenames required by tools, including `__init__.py`, `Dockerfile`,
  matching `Dockerfile.dockerignore` files, and dependency locks.
- Keep `depositarai.py` the only file directly in `scripts/`. Add an operator
  command as its subcommand. Put CI programs in `scripts/ci/`, host tools in
  `scripts/operations/` and data builders in `scripts/data/`.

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

Python lint uses Ruff and Vulture, pinned in `dependencies/uv.lock`.
The rules in `ruff.toml` apply to every tracked Python file. See
[Python lint rules](docs/guide/build-style.md#python-lint-rules) for the
exceptions and for how to add a rule. Propose new rules separately and explain
their benefit.

Commit your work, then check it in the container image that CI uses:

```sh
make ci-dev LANES=lint
```

The `lint` lane runs the Ruff lint and formatter checks, Vulture, and the
complexity checks. It also checks the format of shell scripts, and it lints
shell, Dockerfiles, YAML, Lua and workflows.
To apply the formatter, run `make format` and inspect the diff. See
[Check your changes](docs/guide/development.md#check-your-changes) for the
other lanes. Website and calendar checks must include `ruff.toml` even when
they mount only part of the source tree.

Every function under `src`, `scripts`, `tests`, and `deploy/docker` must
pass the McCabe complexity limit of 10 (Ruff `C901`). The check includes new
files automatically. Split complex functions by responsibility, for example
by extracting an independent check or dispatching to small event handlers.
Fix violations in the code without `noqa`, baselines, or broad exclusions. The
`lint` lane reports C901 violations with the other Ruff diagnostics.

Ruff checks unused imports and locals with `F401` and `F841`, and unused
function, class method and static method parameters with `ARG001`, `ARG003` and
`ARG004`. Vulture rejects unused parameters and unreachable code at 100%
confidence. For overrides and callbacks whose signatures the standard library
requires, `scripts/ci/source/python-unused.sh` lists exceptions by filename and name.
Document the interface behind each new exception.

The same script rejects functions, classes and methods in `src`, `scripts` and
`deploy/docker` that nothing but a test names. Delete them with their tests. If
a framework calls one, add its name and the framework to the list in the
script. First check entry points, dynamic loading and deployment inputs, because
Vulture can't see them.

## Shared rules

Write a rule once if all its places must change together, even if there are
only two. Keep code apart if it only looks alike. The shared version takes the
strictest check of the versions that it replaces, and each caller keeps its own
error type and message. Don't add an option that only one caller needs.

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
  zh-TW and en locales. Two guides also have a Chinese version, whose name ends
  with `.zh-TW.md`. Change both versions in the same PR. The page for the daily work
  of an operator is only in Chinese. See the [documentation index](docs/README.md)
  and [repository layout](docs/development/REPOSITORY_LAYOUT.md).

MkDocs builds the handbook from `docs/guide/`. Check navigation, links, and the
local preview after editing. See the development guide for commands.

## Website

Commit your work and run `make ci-dev LANES=web-static`. It runs lint,
Prettier, the web gate tests, both TypeScript checks, and the build. Lint and
Prettier cover every JavaScript and TypeScript file in the repository. The
root `eslint.config.mjs` applies `web/eslint.config.js` outside `web/`. The
configuration uses the recommended ESLint, typescript-eslint, and React Hooks
rules. Every file also has a cyclomatic complexity limit of 10, a cognitive
complexity limit of 15, and a length limit of 1,000 lines. Some older functions
are above the limit of 10. The table `complexityCeilings` in
`web/eslint.config.js` keeps them from growing: it has the highest complexity
in each of their files. Lower the number when you split that function. Product
TypeScript also uses `strictTypeChecked` and the SonarJS rules for deprecated
calls, mixed return types, and sorting without a comparison. Existing findings
are recorded in `web/eslint-suppressions.json`. Fix new findings. To remove
unused entries from that file, run `npm run lint:eslint --
--prune-suppressions` in `web/`. Product JSX follows the recommended
`jsx-a11y-x` rules. ESLint uses TypeScript 6 APIs. TypeScript 7 and Vite build
the app.

nginx runs the scripts under `deploy/` with its njs engine, which supports
only part of ES2015. ESLint rejects the syntax that njs can't parse. Keep the
index loops in these files, and keep every catch binding. Start the name of an
unused one with `_`.

The source settings in `web/tsconfig.json` enable `noImplicitReturns`,
`noUnusedLocals`, and `noUnusedParameters`. Verify whether exported entry points
are still needed by checking their callers.

## Commits and verification

Separate formatting, refactoring, and behavior changes. Explain each batch's
purpose and list the checks you ran. Start with affected tests, then complete
the required checks before merging. The development guide lists the
[test commands](docs/guide/development.md#run-tests-while-you-edit). Use the [CI workflow](.github/workflows/ci.yml) to check
the separate website OSS and browser jobs, their selection rules, and their
combined result. Test behavior, contracts, or meaningful evidence. Avoid
assertions on incidental layout or duplication in documentation.

When adding or moving a product module, check source allowlists, Docker
`COPY` inputs, and import verification inside the image. Run GPU experiments
when inference, model, retrieval, or performance changes need them.

The readability and documentation principles draw on the
[SOLVCON style guide](https://github.com/solvcon/solvcon/blob/da2315ab2d37becd7d4f2124ae6f3857f0f508a2/STYLE.md).
This file, `ruff.toml`, and CI define the checks for this repository.
