# Code and documentation style

These rules help the next person to understand and change the code. Tools check what
they can: `ruff.toml` and CI. People look at names, explanations, and whether each part
has one job. Read the code around your change first, and keep improvements of style in
commits of their own.

## File and directory names

- Use directories for domains and filenames for responsibilities within them.
  For example, `deployment/public_entry/` contains the entry policy,
  identity adapter, and quota rules.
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
their benefit. A new check must be a setting of an existing tool. Otherwise,
name two real defects that it would have stopped.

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

## Error messages

If a person can set the value, the message names it and says what was expected.
Print what was found only if it is a number or a digest, because any text can
be a secret or a private address. A check with many conditions needs one message
for each part, or a person has to try them all. Ruff refuses more than 14
conditions in one test (`PLR0916`).

## Comments and docstrings

Good names and a clear structure say what the code does. A comment says what the code
can't: why it is like this, what must always be true, and which limit it keeps. How we
came to it belongs in the Issue or the pull request.

Write a docstring for a function that other modules use, if its name doesn't explain it
already. The first line is a full sentence that says what the function does. After a
blank line comes what a caller must know: units, errors, side effects, or the shape of the
data. To describe single parameters, use `:param name:`, `:return:` and `:rtype:`.

Code that supports an old format or an old name for a while says when it can go:
`# Remove after 2027-01-31: open pages still use the old name.` Delete it with its tests on
the first change after that date.

Keep the reason for a security check next to the check. Before two callers share one
check, make sure that both trust the same input. The shared check must still refuse
everything that each of them refused before, with the same kind of error. What a caller does
after a refusal, for example to get back to a safe state, must also still work. If the code
doesn't show why something is refused, write the reason down.

## Documentation

- Start with what the reader wants to do. First the steps, then the reasons. A guide for
  operators says what you need, what to type, what you should see, and what to do if it
  goes wrong.
- Use short sentences and everyday words, and explain a technical term the first time.
- The README says what the product is and where to go on. The handbook in `docs/guide/`
  is for reading. Details of the API, the settings and the design are listed in the
  [technical reference](docs/REFERENCE.md).
- Explain each thing in one place, and link to it from the others.
- Describe how it is now. Plans belong in Issues. Test results, commit numbers and
  progress belong in pull requests. How it was before is in Git.
- If something doesn't work or has a limit that the reader will meet, say so in the guide.
- Write documentation and code comments in English. The product UI keeps the
  zh-TW and en locales. The most important pages of the handbook also exist in Chinese:
  `page.zh-TW.md` is the translation of `page.md`. Change both in the same PR, as
  [Chinese pages](docs/guide/development.md#chinese-pages) says.
- The [documentation index](docs/README.md) lists the pages, and
  [where things are](docs/development/REPOSITORY_LAYOUT.md) the folders.

MkDocs builds the [handbook website](https://www.threemonth03.com/depositarAI/) from
`docs/guide/`. Write its pages for people who run or change a site of their own. What is
only about the maintainers' machine goes to `docs/development/`. Check navigation, links,
and the local preview after editing. See the
[development guide](docs/guide/development.md#preview-handbook) for commands.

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

Moves, formatting and changes of behavior go into separate commits. The message says why.
Run the tests of the part you changed first, and all required checks before the merge. The
development guide has [the commands](docs/guide/development.md#run-tests-while-you-edit).

A test checks what the code does, not how a page or a text happens to look.

When you add or move a module of the product, check that its image still gets it: the
`COPY` lines of the Dockerfile and the list of allowed files. A change of a model, of the
search or of its speed also needs a run on the GPUs.

The readability and documentation principles draw on the
[SOLVCON style guide](https://github.com/solvcon/solvcon/blob/da2315ab2d37becd7d4f2124ae6f3857f0f508a2/STYLE.md).
This file, `ruff.toml`, and CI define the checks for this repository.
