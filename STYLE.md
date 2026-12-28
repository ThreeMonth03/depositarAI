# Code and documentation style

These rules help the next person to understand and change the code. Tools check what they can.
People look at names, explanations, and whether each part has one job. Read the code around your
change first, and keep improvements of style in commits of their own.

## File and directory names

- Directories are domains, and filenames are responsibilities within them. For example,
  `deployment/public_entry/` contains the entry policy, the identity adapter and the quota rules.
- A file repeats the word of its folder only if several files would have the same name otherwise.
- Tests have the folders of the source: those of `src/depositarai/website_backend/` are in
  `tests/website_backend/`. The programs for operators are the exception. Those of
  `operations/catalog/`, `operations/deployment/` and `operations/metadata_sync/` have their tests
  in `tests/catalog/`, `tests/deployment/` and `tests/metadata_sync/`. If you don't find the test of
  a file, search `tests/` for its name. Name shared fixtures for their purpose.
- Keep filenames that tools require, such as `__init__.py`, `Dockerfile`, the matching
  `Dockerfile.dockerignore`, and dependency locks.
- `depositarai.py` stays the only file directly in `scripts/`. A command for operators is its
  subcommand. CI programs go to `scripts/ci/`, host tools to `scripts/operations/`, and data
  builders to `scripts/data/`.
- Scripts start in the root of the repository, as `make` and CI start them. So they don't look for
  the root, and those that import each other start with `python3 -m scripts.…`.

## Names

- **Read a new name where it is used, without its definition. What would you expect?** If something
  else is there, find another name. These are names that we had to change:

  | Ask | Before | Now |
  | --- | --- | --- |
  | How far does the change go? | `sync` | `stage-catalog` |
  | What does switching it on promise? | `monitoring` | `monitoringKeepsLogs` |
  | Who shares the limit? | `session_limit` | `session_per_guest` |
  | What still happens when it is true? | `do_not_log` | `log_without_question` |
  | What exactly is counted? | `catalog_new_vectors_limit` | `catalog_datasets_to_embed_limit` |

  No tool finds such a name, so look for it in reviews. The [API guidelines of
  Swift](https://www.swift.org/documentation/api-design-guidelines/) go further into this.
- One thing has one name, and two things don't share one. Leave out a word that the folder already
  says, unless two files then have the same name.
- Take most care with the names that others use: settings, commands and their options, fields of a
  reply, and codes of errors. To change one later takes a release that reads both names.
- A function that deletes or writes something says so with its verb.
- After a rename, search for the old name where no type check looks: commands in the guides,
  settings, JSON, names in quotation marks. Then run one of the changed examples in a fresh clone.

## Python

- Four spaces, UTF-8, LF, double quotes, and at most 79 characters in a line. `make format` does
  most of this. Wrap the comments and strings that it leaves untouched.
- `snake_case` for functions and variables, `CamelCase` for classes, `UPPER_CASE` for constants.
  Names explain their purpose.
- Import a neighbour in the same folder with one dot (`from .calendar_eras import number`), and
  everything else with its full path (`from depositarai.api.shared.schemas import StrictModel`).
- Imports show the dependencies, so don't use wildcard imports. Package initializers stay light:
  they read no secrets, start no models and don't use Docker. When you move a module, update its
  callers and remove the old entry point.
- Keep each step compact, with one blank line between the steps of a longer function. Extract
  decisions, validation and state transitions from I/O when they can be understood and tested on
  their own. Add a class, a file or a shared utility only for a distinct responsibility.
- Types matter most for HTTP contracts, interfaces between modules, and important state. Update
  older annotations when you edit the code beside them.
- When you change a file on the ANN001 list in `ruff.toml` for another reason,
  type all its function parameters and remove its ANN001 exception.
- A function has a McCabe complexity of at most 10 (`C901`). Split it by responsibility. `noqa`,
  a baseline or a broad exclusion is no way out.
- No unused parameters, and no code that only a test names. If the standard library or a
  framework needs one, add it to the list in `scripts/ci/source/python-unused.sh`, with the
  interface or framework that needs it. Before you delete code, look at entry points, dynamic
  loading and the inputs of the deployment, because Vulture can't see them.

`ruff.toml` has the rules for Ruff, and
[Versions, images and checks](docs/development/BUILD.md#exceptions) the exceptions. Propose a new rule
separately, and explain its benefit. A new check must be a setting of a tool that we have.
Otherwise, name two real defects that it would have stopped.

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

1. **Each page has one reader, one question and a length.** Whoever adds something takes
   something away.
2. **The normal case comes first.** Exceptions stand at the end.
3. **An example comes before the rule.**
4. **A paragraph has one thought** and at most four sentences, joined by "because", "so" or
   "but". Use everyday words, and explain a technical term the first time.
5. **A step is one action,** its command, and what you should see.
6. **A task can be done on one page.** Knowledge stands in one place, and the others link to it.
7. **One part has one name.** In Chinese, the catalog is 資料集目錄, and a folder on a disk is
   資料夾. Readers took 目錄 alone for a folder.
8. **What is true only once, or only for our own site, isn't in the handbook.** Plans belong in
   Issues, and results of tests in pull requests. How it was before is in Git. What is only about
   our own machine goes to `docs/development/`.

**A finding of a review has three ways out:** a program takes care of it, it becomes a row under
"If something goes wrong", or the sentence goes away. One question decides: *which question of
this page's reader does the new text answer?* There is no check for style. Before a page counts
as finished, a new reader answers fixed questions with it.

Documentation and comments are in English, and the product's website is in `zh-TW` and `en`. Some
pages of the handbook also exist in Chinese: `page.zh-TW.md` belongs to `page.md`. If you write
Chinese, change both in the same pull request, as
[Chinese pages](docs/development/HANDBOOK.md#chinese-pages) says. A Chinese page is written for a
reader in Taiwan, not translated word for word.

MkDocs builds the [handbook](https://www.threemonth03.com/depositarAI/) from `docs/guide/`. Look
at your change in the [local preview](docs/development/HANDBOOK.md#see-your-change).

## Website

`web/eslint.config.js` has the rules for every JavaScript and TypeScript file in the repository.

- Fix every new finding. The old ones are in `web/eslint-suppressions.json`. When you have
  repaired one, run `npm run lint:eslint -- --prune-suppressions` in `web/`.
- The table `complexityCeilings` in the configuration keeps old functions above the limit of 10
  from growing. Lower the number when you split one.
- Before you keep an export, check whether something still uses it.
- When code waits for a reply, ask what the visitor can do in the meantime: type, start another
  search, leave. The late reply must not overwrite it. `web/tests/verification.spec.ts` shows how
  to hold a reply back in a test.
- nginx runs the scripts under `deploy/` with its njs engine, which knows only a part of ES2015.
  Keep the index loops in these files, and every catch binding. The name of an unused one starts
  with `_`.

## Commits and verification

Moves, formatting and changes of behavior go into separate commits. The message says why.
Run the tests of the part you changed first, and all required checks before the merge. The
page for maintainers has [the commands](docs/development/MAINTAINING.md#run-the-checks).

A test checks what the code does, not how a page or a text happens to look.

When you repair a defect, write the test first and see it fail for the reason in the report. Then
repair the code, and run the same test again. A test that never failed may check nothing.

When you add or move a module of the product, check that its image still gets it: the
`COPY` lines of the Dockerfile and the list of allowed files. A change of a model, of the
search or of its speed also needs a run on the GPUs.

Some of these principles come from the
[SOLVCON style guide](https://github.com/solvcon/solvcon/blob/da2315ab2d37becd7d4f2124ae6f3857f0f508a2/STYLE.md).
