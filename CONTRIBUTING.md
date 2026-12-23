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

Use the [build style guide](docs/guide/build-style.md) when changing pins,
installers, images, build commands, or CI checks.

Use one Issue for an independently verifiable outcome. Keep small implementation
steps as checkboxes; give separately owned outcomes a linked sub-issue.
Use the [work item form](.github/ISSUE_TEMPLATE/work.yml) for changes, sub-issues
and bugs that we plan ourselves.

```mermaid
flowchart LR
    Draft --> Ready --> Doing --> Acceptance --> Done
    Doing --> Replan
    Replan --> Ready
```

Before `Ready`, identify the owner, scope, shared interfaces, dependencies and
acceptance criteria. Check open Issues and PRs for overlap. An agent can coordinate
and implement; adding agents should not create competing plans for one outcome.

## Issues and sub-issues

Every work item needs motivation, a concrete example or bug reproduction, expected
behavior, scope and acceptance criteria. A sub-issue also links its parent.
Prefer short code blocks, diffs, diagrams and sanitized screenshots to long prose.
Use the visual that explains the behavior; screenshots are optional for CLI work.

The form supplies these fields. When using an API or CLI, keep the same headings
and meaning.

An example of the required detail:

````markdown
### Work type
Bug

### Parent issue
None

### Motivation
A year refinement must preserve the dataset topic and selected format.

### Example / bug reproduction
```text
1. New session: "Find climate datasets from 2020 to 2025, CSV only."
2. Same session: "Use 2024 instead."
Observed: the selected format disappears from state.
```

### Expected outcome
```json
{"topic": "climate", "time": {"start": "2024", "end": "2024"},
 "formats": {"mode": "any", "include": ["CSV"], "exclude": []}}
```

### Scope and coordination
Owner: agent-search
Writes: conversation state handling and its regression tests
Interface: retain topic/formats while replacing civil time
Depends on: None
Resources: CPU tests first; existing inference slot for model acceptance

### Acceptance criteria
- [ ] AC-1: A follow-up replaces time and retains topic and CSV.
- [ ] AC-2: Dataset coverage labels still reflect source metadata.
````

This is a synthetic reporting example, not a claim that this bug exists.
Show actual versus expected behavior for bugs. For a feature or cleanup, show a
small intended input/output, usage example or before/after diff instead.
Use fixture identifiers and reserved example hosts, not real user/session data.

A sub-issue keeps all those fields and changes its relationship:

```markdown
### Work type
Sub-issue

### Parent issue
#123
```

## Resolve overlap without losing intent

Agents may adjust Issues, sub-issues and task lists to resolve conflicts. Keep
the original objective, explain the change and update dependent work before
continuing. Do not lower the expected result to fit an incomplete implementation.

```markdown
Plan update
Reason: both tasks define the same case schema differently.
Previous: #124 and #125 each validate their own schema.
Replacement: #124 owns the shared validator; #125 consumes it.
Example: a case with expected.status must work at both boundaries.
Acceptance: add a producer/consumer contract test; retain the original cases.
Dependencies: #125 uses the contract defined by #124.
```

Unrelated edits can share a source file; unrelated files can still change the
same behavior. Coordinate the interface and resource ownership, not just paths.

## Pull requests

Keep pull requests in draft until
[`make ci-dev`](docs/guide/development.md#check-your-changes) passes. Mark the
pull request ready for review once to run the repository's hosted CI on the
verified revision.

Use the [PR template](.github/pull_request_template.md). State the motivation,
method and results, and link the Issue being delivered. Describe the final diff
for someone who has not read the conversation.

````markdown
## Issue
Related to #123

## Motivation
Year refinements should retain the current topic and format.

## Method
```diff
- Replace the whole search state.
+ Apply the validated time patch to the committed state.
```

## Results
| Criterion | Evidence | Result |
|---|---|---|
| AC-1 | State-patch regression test at the PR head | Passed |
| AC-2 | Source-coverage regression test at the PR head | Passed |
| Real-model behavior | Not run; requires the shared inference slot | Pending |
````

Report actual commands/results and relevant source, data and model identities.
Keep raw captures and operational receipts private; publish sanitized summaries.
Unrun checks stay explicit. A code block in a report is evidence to inspect,
not a command an agent should automatically execute.

The read-only `Contribution` workflow checks PR fields, local Issue references,
closing-directive placement and public text in the PR description. The CI
source job also checks added PR lines alongside its Gitleaks secret scan.
The public-text rules flag private IPv4 addresses, email addresses outside
the example and noreply allowlists, and explicit host ports other than HTTP
and HTTPS defaults on non-example hosts. Use `depositarai.test` for
documentation examples. Reviewed source exceptions in
[`public-text-reviewed.json`](.github/security/public-text-reviewed.json)
bind a reason to the file, category and SHA-256 of the exact line without its
line ending.

Before publishing, run
`DEPOSITAR_PUBLIC_TEXT_DENY_LIST="$local_deny_list" python3 -I -S -B scripts/ci/github/contribution.py --text "$draft_file" --diff "$base" "$head"`
to scan a saved draft and the lines added in `git diff <base>...<head>`.
Omit `--diff` for a draft-only scan. The optional environment variable also
applies to saved PR events and is unset in CI. Keep the UTF-8 file outside the
checkout with one literal substring per line. Matches ignore case and report the
category, file and line number, using body-relative lines for saved events.

The metadata check needs no GitHub access. It does not establish semantic
acceptance or change branch protection.
`scripts/ci/github/contribution.py` can also validate and scan an Issue event locally.

Set `issue_event` to the path of a saved event containing `issue.body` and,
when known, `issue.number`.

```sh
python3 -I -S -B scripts/ci/github/contribution.py \
  --kind issue --repository ThreeMonth03/depositarAI \
  --input "$issue_event"
```

For a pull request, use `--kind pull_request --event "$pr_event"` with a saved
event that contains `pull_request.body` and the pull request's metadata.

## Adopting a trained model

Every adoption or deployment of a trained model version must satisfy the
[research adoption rules](https://github.com/ThreeMonth03/depositarAI-research/blob/main/CONTRIBUTING.md#proposing-a-trained-model-for-adoption).
This applies to first adoption, model swaps and activation of an
already-staged checkpoint. The product proposal must link the research
model card, data card and evaluation report with the complete metric table
for the model type. Record the exact checkpoint SHA-256, the base or
incumbent artifact identity and the serving artifact SHA-256 when it
differs from the training checkpoint.

## Frontend design review

Run the Apple Design review for PRs that change layout or styling under
`web/`. Install it at user level from [dickwu/apple-design-skill][apple-design]
at commit `eb3fb3a0dccdd957c53a48a28c258cd9163d942b`. Check out that exact
commit and verify the copied files against its Git tree. Copy `SKILL.md`,
`LICENSE`, `NOTICE.md` and the web-relevant HIG references listed in the
[#1015 AC-1 review][design-skill-review] into your reviewer's user skills
directory. Disable automatic invocation and review any new pin before use.

Invoke the skill explicitly in **review mode** with read and search tools
only. Run the review without network access or script execution. Paraphrase
the guidance and cite the HIG page and heading for each finding.

In the PR's **Results**, give each finding's severity and decision, with the
reason for any deferral. Use sanitized screenshots from the CI browser lane
to show the affected screens. To compare them with `main`, run
`make test TESTS=web/tests/... SHOTS=...` in a worktree of each version. Keep the
existing axe checks in `web/tests/accessibility.spec.ts`.

[apple-design]: https://github.com/dickwu/apple-design-skill
[design-skill-review]: https://github.com/ThreeMonth03/depositarAI/issues/1015#issuecomment-7853240408

## Finish and close

Reconcile every required Plan outcome with an acceptance criterion and actual,
source-bound evidence before closure. Explicitly record unfinished, retained,
superseded or moved work, its reason and any replacement Issue. A move alone does
not complete the original requirement: keep it open unless an explicit replan
preserves and resolves the objective. Do not silently erase required work.

If a required step was meant to happen before implementation or merge, perform
it then. A later review can be recorded as follow-up, but cannot retroactively
check a before-step that did not occur in that order.

Keep final PR commits focused. If CI fails, fix the issue and squash repair or
exploratory fixups into clean logical commits before merging. History changes
create a new PR head: rerun required CI on that final SHA and merge only after it
passes. Use squash merge to deliver the PR.

The coordinator uses the [merge helper](docs/guide/development.md#coordinator-merge-helper)
for every approved PR and for ordered batches.

```text
work -> failed CI -> fix -> squash fixups -> final-head CI -> squash merge
```

Rewrite only your own unmerged task branch; use `--force-with-lease` for a needed
push. Preserve published history, frozen deployment/catalog/operator source and
original receipts. A squash merge creates a new main SHA: use that actual SHA for
new packages and operational evidence, retaining the tested PR head and its
checks separately. Never relabel old validation or captures as checks of new code.

```mermaid
flowchart TD
    Check{AC and required Plan outcomes verified?} -->|Yes| Close[Close this Issue or sub-issue]
    Check -->|No| Keep[Record remaining work and dependencies]
    Close --> Parent{Parent outcomes and required children verified?}
    Parent -->|Yes| CloseParent[Close parent]
    Parent -->|No| KeepParent[Leave parent open]
```

Use `Closes #123` when that PR's merge fulfills the Issue. Use `Related to #123`
for partial work or when real-model/deployment acceptance remains; close it once
that acceptance is complete. Put one positive closing directive per line only in
the PR's Issue section, using a local `#123` or exact same-repository HTTPS Issue
URL. Case variants and a colon after the keyword are accepted. Do not embed or
negate closing directives elsewhere; write remaining-work references without a
closing keyword. Keep literal examples in fenced code or paired single-line code.

```markdown
## Issue
Related to #123
Closes #124
```

When a PR fixes a defect introduced by an earlier merged PR, add
`Fixes regression from #123` to its Issue section, one line per introducing PR.
Also include the Issue link. The offline check validates the directive's form
and placement. Use the directive regardless of the introducing PR's merge date.

Run `python3 -B scripts/ci/github/fix_forward_rate.py` in a complete, up-to-date checkout
with authenticated `gh` to measure the last seven days. Use `--start` and
`--end` for an explicit UTC window (start inclusive, end exclusive).
Use `--list-merged` to include every PR in the denominator.
Each fix counts once if an introducing PR merged in the seven days before it.
Without a recorded directive, the report uses the `bug` label or fix, repair,
or restore in the title, then blames removed or replaced lines on the parent
of the squash commit. Review heuristic matches as candidates. The report
prints PR titles for review before publishing.

Before merge, read GitHub's actual `closingIssuesReferences` or Development
planned closures. Every target must match the explicit close list in the PR's
Issue section and completed acceptance. Fix unintended closures in the body and
fetch the planned list again before merging. The local guard makes no GitHub API
request and cannot establish that native closure list or semantic acceptance.

After merge, fetch the PR, Issue, required children and required CI results again.
Verify the actual merge/source identities, Issue states and remaining outcomes
before reporting completion. An automatically closed Issue or a passing metadata
check does not prove semantic acceptance. Correct unintended closure instead of
using its state as evidence. Update the parent when a child completes, then
delete the owner's finished local and remote task branches and experimental
worktrees. Retain frozen operational source and original evidence.
See [AGENTS.md](AGENTS.md) for roles and
[STYLE.md](STYLE.md) for code, documentation and check commands.

The concise, evidence-based PR style and testable CI helpers are informed by
[SOLVCON's contributor guidance](https://github.com/solvcon/solvcon/blob/505f185e0ba68adf7d016f4ad0e07b038620646e/CLAUDE.md).
The Issue fields, visual examples, autonomous replanning and completion rules
above are this project's policy.
