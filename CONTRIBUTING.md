# Contributing

Thank you for looking at depositar AI. In short:

- **A question or a bug**: open a [bug report](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml).
  It has four fields. English and Chinese are both fine.
- **A security problem**: use the [private form](SECURITY.md), not an Issue.
- **A change**: open an Issue first and say what you would like to do. Small pull
  requests are welcome. The maintainer reads each one personally, so it can take
  some days.
- **Before a pull request**: run `make format` and `make test TESTS=...` for the
  part you changed. The [development guide](docs/guide/development.md) says what
  you need for that.
- **Licence**: there is none yet, and it is still open which one it will be.
  Please keep that in mind before you put a lot of work into a change.

The rest of this page is how the maintainer and the coding agents work. You don't
need it for a first pull request.

## How we plan work

One Issue is one result that somebody can check on its own. Small steps are checkboxes
in it. If a part has another owner, it gets its own sub-issue, with a link to its
parent.

Before you start, look for open Issues and pull requests that touch the same thing. Two
changes can collide without sharing a file, for example when one writes a format that
the other one reads. Then agree who changes the shared part.

If you change pins, installers, images, build commands or CI checks, read the
[build style guide](docs/guide/build-style.md) too.

## Issues

Use the [work item form](.github/ISSUE_TEMPLATE/work.yml). If you create the Issue with
the API or `gh`, keep the same headings, because CI looks for them. Show what you mean:
a short example says more than a long text.

````markdown
### Work type
Bug

### Parent issue
None

### Motivation
Whoever changes the year of a search wants to keep the topic and the format.

### Example / bug reproduction
```text
1. New search: "Find climate datasets from 2020 to 2025, CSV only."
2. Follow-up: "Use 2024 instead."
Now: the results are no longer limited to CSV.
```

### Expected outcome
```json
{"topic": "climate", "time": {"start": "2024", "end": "2024"},
 "formats": {"mode": "any", "include": ["CSV"], "exclude": []}}
```

### Scope and coordination
Owner: agent-search
Writes: conversation state and its tests
Interface: a new time keeps topic and formats
Depends on: None
Resources: CPU tests, then one run with the real model

### Acceptance criteria
- [ ] AC-1: A follow-up changes the time and keeps topic and CSV.
- [ ] AC-2: The labels on the cards still show the dates of the source.
````

This bug is made up. Use made-up data and example addresses in Issues, never the
searches of real people. A sub-issue has the type `Sub-issue` and names its parent, such
as `#123`.

**If a plan doesn't work out,** change it, and write a comment that says what was planned,
why it changed, and what replaces it. Then correct the Issues that depend on it. Don't
make the goal smaller only because the code doesn't reach it yet.

## Pull requests

1. Open the pull request as a draft.
2. Run [`make ci-dev`](docs/guide/development.md#check-your-changes) until it passes.
3. Mark it ready for review. This starts the CI on GitHub, so do it once.

Fill in the [template](.github/pull_request_template.md) for a reader who doesn't know
the discussion before it. In **Results**, say for each acceptance criterion how you
checked it. If you didn't run something, say that too:

````markdown
## Issue
Related to #123

## Motivation
Whoever changes the year of a search wants to keep the topic and the format.

## Method
```diff
- Replace the whole search state.
+ Change only the time in the search state.
```

## Results
| Criterion | How it was checked | Result |
|---|---|---|
| AC-1 | New test for a follow-up with a year | Passed |
| AC-2 | Test of the labels on the cards | Passed |
| The real model | Not run yet, because it needs the GPUs | Open |
````

**Which words close an Issue.** Write `Closes #123` on a line of its own under **Issue**,
and only if the merge really completes that Issue. Otherwise write `Related to #123`.
GitHub also reads "doesn't close #123" as a request to close it, so don't use these words
in other sentences.

If you repair something that an earlier pull request broke, add
`Fixes regression from #123` on a line of its own, with the number of that pull request.
`python3 -B scripts/ci/github/fix_forward_rate.py` counts these for the last seven days.

### What may not be in public text

Issues, pull requests and commits are public. Leave out private addresses, host names,
e-mail addresses, passwords, and anything that visitors have typed. Use
`depositarai.test` in examples.

The workflow `Contribution` checks each pull request for private IPv4 addresses, e-mail
addresses and host names with a port. It also checks the headings and the closing words.
It can't see whether the work is right. If it reports a line of
source code that is fine, add it to
[`public-text-reviewed.json`](.github/security/public-text-reviewed.json), with the
file, the category, the SHA-256 of the line without its line ending, and your reason.

To check a draft and your own lines before you publish them:

```sh
DEPOSITAR_PUBLIC_TEXT_DENY_LIST="$local_deny_list" \
  python3 -I -S -B scripts/ci/github/contribution.py --text "$draft_file" --diff "$base" "$head"
```

`local_deny_list` is a file of your own outside the repository, with one text per line
that must never be published. Leave out `--diff` to check only the draft. The same
program checks an Issue or a pull request that you saved as an event of GitHub:

```sh
python3 -I -S -B scripts/ci/github/contribution.py \
  --kind issue --repository ThreeMonth03/depositarAI --input "$issue_event"
```

For a pull request, use `--kind pull_request --event "$pr_event"`.

## Adopting a trained model

Before a model that we trained goes on the site, it must meet the
[rules of the research repository](https://github.com/ThreeMonth03/depositarAI-research/blob/main/CONTRIBUTING.md#proposing-a-trained-model-for-adoption).
This is also true for a new version, and for a model that is already installed but not
yet used. The Issue links the model card, the data card and the evaluation with all
numbers. It names the SHA-256 of the trained model, of the model that it replaces, and of
the file that the site loads, if that is another one.

## Frontend design review

If a pull request changes how the website looks, review it with the Apple Design skill:

1. Install the skill for your own user from [dickwu/apple-design-skill][apple-design], at
   commit `eb3fb3a0dccdd957c53a48a28c258cd9163d942b`. Compare the copied files with that
   commit. You need `SKILL.md`, `LICENSE`, `NOTICE.md` and the pages for the web that
   [this review][design-skill-review] lists. Turn off that it starts by itself.
2. Start it in **review mode**, with tools that only read and search. It needs no network
   and runs no programs.
3. In **Results**, list what it found, how bad it is, and what you did about it. Name the
   page and heading of the guideline in your own words.

Add screenshots from the browser lane of CI. To compare with `main`, run
`make test TESTS=web/tests/... SHOTS=...` in a worktree of each version. Keep the axe
checks in `web/tests/accessibility.spec.ts`.

[apple-design]: https://github.com/dickwu/apple-design-skill
[design-skill-review]: https://github.com/ThreeMonth03/depositarAI/issues/1015#issuecomment-7853240408

## Merge and finish

**Before the merge**

- Go through the plan in the Issue. Each point is done and checked, or the Issue says what
  happened to it. Moving a point to another Issue doesn't make it done.
- If a step had to come first and somebody forgot it, do it now and write that it came
  late. Don't tick it as if it had been in time.
- Put small repairs into the commit that they belong to. The CI must pass on the last
  commit, because an earlier green run says nothing about a new one.
- Look at the list of Issues that GitHub will close (`closingIssuesReferences`, or
  "Development" on the page). It must be the same as in your text.

We merge with squash, and the
[merge helper](docs/guide/development.md#coordinator-merge-helper) does it in the right
order. Force-push only to your own branch, before it is merged, and with
`--force-with-lease`.

**After the merge**

- Look at the CI of `main`, and at whether the right Issues are closed. A merge makes a
  new commit. So build and release from that one, and don't call a check of the branch a
  check of `main`.
- Close an Issue when its own criteria are met, and its parent when all required
  sub-issues are done. A merge doesn't mean that the site has the change.
- Delete your branch and your worktree. Keep the source, data and records that a running
  site uses.

[AGENTS.md](AGENTS.md) has the rules for coding agents, and [STYLE.md](STYLE.md) those for
code and documents.

The short, evidence-based pull requests and the CI programs that can be tested follow
[SOLVCON's guide for contributors](https://github.com/solvcon/solvcon/blob/505f185e0ba68adf7d016f4ad0e07b038620646e/CLAUDE.md).
