# Make your first change

This page takes you from an empty folder to a pull request. As an example, we change the
text of a button. You can follow it without a GPU, without a model, and without having
read any other page.

## What you need

- Linux on x86-64, Git and GNU Make
- Docker, and an account other than root that may use it. The tests run in a container,
  so you install no test tools.
- Python 3.9 or newer as `python3`, and 3.11 for the commands with `LANES`. It only starts this
  container, which has the Python 3.13 of the site inside.
- [Node.js 24](https://nodejs.org/en/download) and
  [uv](https://docs.astral.sh/uv/getting-started/installation/), to see the page in your
  browser

To add [a search step to your own site](reading-the-code.md#add-a-step-of-your-own), Git and Python
3.13 are enough. Start on that page.

## Open the site

On GitHub, make a fork of the
[repository](https://github.com/ThreeMonth03/depositarAI). Then get your copy and start the
website with invented datasets:

```sh
git clone https://github.com/YOUR-NAME/depositarAI.git
cd depositarAI
bash scripts/ci/install/install-npm.sh web
npm --prefix web run build
uv run --project dependencies --only-group checkout npm --prefix web run dev
```

The last command prints `Listening on` and an address. Open the address with `?lang=en` at
its end, and search for `coastal erosion data for 2024, CSV only`. Open **Details** under a dataset.
Its last button is "Not relevant". Suppose that you want it to be a whole sentence.

## Change the text of a button

The texts of the search page, also those of its buttons, stand in two files, one for each
language: `web/src/locale-en.ts` and `web/src/locale-zh-tw.ts`. The folder of the same name beside
each holds most texts about datasets, filters, places and the map. (Help and **Data and privacy**
have files of their own, in `web/src/help` and `web/src/privacy`. A new section also goes into the
list in `help/facts.ts` or `privacy/outline.ts`, and into the one in
`web/tests/tabbed-page.spec.ts`.) Every text has a name, and the name is the same in both languages.
So you go from the words on the screen to the name, and from the name to the two files.

1. Start a branch:

    ```sh
    git switch -c clearer-report-button
    ```

2. Search for the words that you saw:

    ```sh
    git grep 'Not relevant' web
    ```

    ```text
    web/src/locale-en.ts:  feedbackIrrelevant: "Not relevant",
    web/tests/card-details.spec.ts:      "Not relevant",
    web/tests/card-details.spec.ts:    "Not relevant",
    web/tests/control-looks.spec.ts:    await pressEnter(card.getByRole("button", { name: /^Not relevant/ }));
    web/tests/english-ui.spec.ts:          first.getByRole("button", { name: "Not relevant" }),
    web/tests/english-ui.spec.ts:        ).toHaveText("Not relevant");
    web/tests/feedback.spec.ts:  await card.getByRole("button", { name: "Not relevant" }).click();
    ```

    The first line has the name of the text, `feedbackIrrelevant`. The others are in four test
    files that expect these words.

3. Search for the name. This finds the text in both languages, and the place in the code
   that shows the button:

    ```sh
    git grep feedbackIrrelevant web
    ```

    ```text
    web/src/locale-en.ts:  feedbackIrrelevant: "Not relevant",
    web/src/locale-zh-tw.ts:  feedbackIrrelevant: "回報不相關",
    web/src/search-feedback.tsx:        {sent ? messages.feedbackReported : messages.feedbackIrrelevant}
    ```

4. Change the text in `web/src/locale-en.ts`, for example to "Report as not relevant".
   Both languages must say the same, and here the Chinese text is already right. If it weren't, you
   would change it in `web/src/locale-zh-tw.ts`.
5. Change the words in the test files in the same way.
6. Look at it. Stop the server with Ctrl+C, build the page, and start the server again:

    ```sh
    npm --prefix web run build
    uv run --project dependencies --only-group checkout npm --prefix web run dev
    ```

## Test it

Run the test files that step 2 found:

```sh
make test TESTS="web/tests/card-details.spec.ts web/tests/control-looks.spec.ts \
  web/tests/english-ui.spec.ts web/tests/feedback.spec.ts"
```

The first run downloads the container image and the packages, which takes some minutes.
At the end stands how many tests have `passed`. If some failed, the last lines have the command
that runs only those again.

You can also name one test yourself. A Python test has its name, and a test of the page has the
number of its first line. The first command shows this number for the test of our button. Write it
in place of `NUMBER`:

```sh
git grep -n 'expansion, and feedback' web/tests
make test TESTS=web/tests/english-ui.spec.ts:NUMBER
make test TESTS=tests/test_private_io.py::test_one_process_holds_a_directory
```

These are the commands for more tests:

| Command | What it runs |
| --- | --- |
| `make test TESTS=FILE` | One file or folder of tests, with your files as they are |
| `make test TESTS=web/tests` | All tests of the page |
| `make test` | All Python tests, but no test of the page and none that starts containers |
| `make ci-dev` | The checks that your last commit needs and that run on your machine. Commit everything first, or it stops. |

GitHub runs all checks on your pull request, also those that start containers or need a service
of GitHub. It skips them while the pull request is a draft, so click **Ready for review** when you
want them to run. `make ci-dev` first lists what it leaves to GitHub, and says why.

Some tests also take pictures of the page. To get them, name a new folder. The last line then
says where they are:

```sh
make test TESTS=web/tests/privacy.spec.ts SHOTS="$(mktemp -d)"
```

## Send it in

1. [Open an Issue](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml) and say
   in two sentences what you want to change. For a bigger change, wait for an answer, so
   that you don't work for nothing. Every pull request names its Issue.
2. Let the tools correct the format of the files that you changed:

    ```sh
    (cd web && npx prettier --write src/locale-en.ts tests/english-ui.spec.ts tests/feedback.spec.ts)
    ```

    For Python files and shell scripts, use `make format` instead. It needs Docker, and corrects all
    of them, not only yours. This command needs no Docker, and corrects one Python file:

    ```sh
    uv run --project dependencies --only-group checkout ruff format tests/test_limits.py
    ```

3. Commit, and send the branch to your fork. `git add` also takes the new files in the folders that
    you name, such as a picture, and the second line shows what the commit will have:

    ```sh
    git add web
    git status --short
    git commit -m "Make the text of the report button a sentence"
    git push -u origin clearer-report-button
    ```

4. Open a pull request on GitHub. The form has four headings. A few sentences under each
   are enough. Put the number of your Issue under the first one:

    ```markdown
    ## Issue
    Related to #123

    ## Motivation
    I didn't know that "Not relevant" sends a report.

    ## Method
    The English button now says "This isn't relevant".

    ## Results
    With commit 1a2b3c4, the tests in `card-details.spec.ts`, `english-ui.spec.ts` and
    `feedback.spec.ts` pass. I looked at the button in both languages, but not on a phone.
    ```

The maintainer reads each pull request personally, so the first answer can take some days.
Only then do the checks on GitHub start, because the maintainer has to allow them for each
pull request from outside. Until then, GitHub shows that they wait, and you have to do
nothing. If you want to know the result earlier, run `make ci-dev`.
[CONTRIBUTING.md] says what happens next.

<a id="check-your-changes"></a>

## If a check fails

Open the red check in the list of your pull request. The summary of its run shows the last lines of
each failed step and the command that repeats this step on your machine. For `public-diff` and
`secret-scan` you see only the command, because their output can hold what must not become public.

The command checks your last commit, so commit all changes and new files first. A local run shows
the last lines of a failed check at its end:

```sh
make ci-dev LANES=web-static
```

It checks what differs from the place where your branch left `main` of your fork. After you
have merged newer work of ours into your branch, name our `main`:

```sh
git fetch https://github.com/ThreeMonth03/depositarAI.git main
CI_DEV_BASE=FETCH_HEAD make ci-dev LANES=web-static
```

`LANES` takes one or more of these names. `lint` on GitHub has five steps, and each has a name of
its own:

| Red on GitHub | Name for `LANES` | What it looks at |
| --- | --- | --- |
| `lint`, at "Scan the reachable Git history for secrets" | `secret-scan` | Keys and passwords in all commits |
| `lint`, at "Look for private details in the new commits" | `public-diff` | Private addresses and e-mail addresses in new lines and commit messages |
| `lint`, at "Verify the catalog recipe version and sample" | `catalog-recipe` | Whether a change of the catalog has [a new version](reference/catalog-build.md) |
| `lint`, at "Run the lint checks" | `lint` | Format and rules of all files but the page, and links in pages |
| `lint`, at "Check Python types" | `python-types` | Types in Python |
| `web-static` | `web-static` | Format, types and rules of the page |
| `website-browser (1/2)` and `(2/2)` | `website-browser` | The page in a real browser |
| `core-host`, `core-host-api`, `core-host-contracts`, `k3s-install`, `k3s-offline` | The same name | The Python tests |
| `observability-offline` | `observability-offline`, `observability-producers` | The tests of the monitoring |
| `python-coverage` | `python-coverage` | Whether the Python tests run at least 80 % of your changed lines |
| Build reader handbook | `docs` | This handbook |
| Copy-paste ratchet | `duplication` | Code that you copied |
| `core-api`, `observability-startup`, `website-fixture`, `website-nginx`, and names with `entry-` | The same name, [with Docker](#a-check-that-needs-docker) | The programs in their containers |
| Trivy / rendered chart configuration | `chart-config` | The settings of the containers |
| Check work description | – | The four headings of the pull request, and private details in its text |
| Other names with Trivy, Python lock audit, Dependency Review | – | Known security holes in images and packages. Often, they aren't from your change. |
| `validate`, `private-website`, Container image security | – | Nothing of their own. They are red because another check is. |

After a change of `tools.env`, `prepare-ci-image` is red in every pull request from a fork, and
[BUILD.md] says what to do then. If you can't find a reason, ask in the pull request.

## Other changes

| You want to change | Look in | Test |
| --- | --- | --- |
| How the page looks or reacts | `web/src/` | `make test TESTS=web/tests/NAME.spec.ts` |
| Which model reads a question or writes a summary | [Choose the models](operations/models.md). This is a setting, without a change in our code. | [Eight questions to your models](operations/models.md#test-the-models) |
| The files that visitors save (CSV, JSON, RIS) | `web/src/search/export.ts` | `make test TESTS="web/tests/citation.spec.ts web/tests/result-export.spec.ts"` |
| How a question is read | [How a question is read](reference/questions.md#change-something) | `make test TESTS=tests/api/conversation` |
| Which results come first | [How results are ordered](reference/results.md#change-something) | `make test TESTS=tests/api/retrieval` |
| Which fields a card has | [When the format changes](reference/api.md#when-the-format-changes) | `make test TESTS="tests/api/retrieval tests/website_backend"` |
| The steps of a search or summary | [Follow one search](reading-the-code.md#how-the-search-api-handles-a-message) | `make test TESTS=tests/api/conversation/flow` |
| Which other questions a site answers | [Your own agents and tools](operations/your-own-agents.md), without a change in our code | `agents check`, as that page says |
| How the catalog is built | [The catalog](reference/catalog-build.md) | `make test TESTS=tests/catalog` |
| What the website server does | `src/depositarai/website_backend/` | `make test TESTS=tests/website_backend` |
| A page of this handbook | `docs/guide/`, after [the rules for its pages](https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/HANDBOOK.md) | `make ci-dev LANES="docs lint"` |

To find out which function does something, read [Follow one search](reading-the-code.md).
The [map of the folders] says where a new file goes, [STYLE.md] how we write code, and
[BUILD.md] how you change a dependency or an image.

### A check that needs Docker

Some checks control Docker, so they run on your machine only if you allow it. Never do that on a
machine that runs a site:

```sh
CI_DEV_DOCKER=1 make ci-dev LANES=website-nginx
```

One test of the page, `gateway.spec.ts`, runs only in this check, because it needs nginx in a
container. `make test` refuses it.

### Set up the Python checkout

For a debugger, your editor or an offline Python test, use Python 3.13.
Choose a folder outside the repository:

```sh
bash scripts/ci/install/packages.sh /absolute/private/depositarai dev
. /absolute/private/depositarai/dev/bin/activate
```

From the repository root, run `python -m pytest FILE` for one offline test file.
Repeat the first command when `dependencies/uv.lock` changes. Some tests also need programs that
this doesn't install, above all those in `tests/deployment`, which need Helm and kubeconform. Those
of the web servers need threads and a local socket pair, and say so if your shell refuses them. Run
all these with `make test`, which has everything.

[CONTRIBUTING.md]: https://github.com/ThreeMonth03/depositarAI/blob/main/CONTRIBUTING.md
[map of the folders]: https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/REPOSITORY_LAYOUT.md
[STYLE.md]: https://github.com/ThreeMonth03/depositarAI/blob/main/STYLE.md
[BUILD.md]: https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/BUILD.md
