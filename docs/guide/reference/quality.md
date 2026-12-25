# Measuring quality

How do you know that a change didn't make the search worse? There are two questions, and
each has its own way:

| Question | How you answer it |
| --- | --- |
| Does the search keep to the conditions, and do the cards say what the catalog says? | A program [checks replies](#check-replies). |
| Are the first datasets what somebody needs? | People or models [judge the results](#judge-results). |

Neither runs in CI, because CI has no models. For both, you write questions of your own
that fit your catalog.

## Check replies

Write a plan first: what you ask, and what you expect. This one asks for climate data
from 2020 to 2025, and then only for CSV files:

```json
{
  "schema_version": 1,
  "cases": [{
    "id": "climate-then-csv",
    "turns": [
      {"query": "找2020到2025年的氣候資料",
       "expected": {"time": {"start": "2020", "end": "2025"}, "formats": null,
                    "retain_topic": false}},
      {"query": "只要CSV",
       "expected": {"time": {"start": "2020", "end": "2025"},
                    "formats": {"mode": "any", "include": ["CSV"], "exclude": []},
                    "retain_topic": true}}
    ]
  }]
}
```

`time`, `formats` and `retain_topic` are always needed. `retain_topic` says whether the
topic stays the same, not how the model words it. For a question back or a refusal, add
`status` and `reason`. Other conditions, such as `organizations`, look like `formats`.

Save the plan as `plan.json` in a folder outside the repository that only you can read.
Below, `private_dir` is the path of this folder. After
[setting up Python](../development.md#set-up-the-python-checkout), check the plan:

```sh
python3 scripts/depositarai.py check-search-quality --plan "$private_dir/plan.json"
```

It prints `plan_valid`. Now you need a capture: the same file, with the replies of the
site. The easiest way is a [shared search](logs.md#shared-searches). Ask the questions
of one case in a conversation that you share, and wait until the record is complete.
The plan for it may have only this one case. Then this command writes the capture and
the report. Run it as the [user of the website server](logs.md#read-a-record), to whom
the records and the catalogs belong:

```sh
python3 scripts/depositarai.py search-traces quality --root "$trace_root" \
  --session "$record_id" --output "$private_dir/quality" \
  --plan "$private_dir/plan.json" --case climate-then-csv \
  --bundle "$bundle_dir" --expected-manifest-sha256 "$manifest_sha256"
```

| Value | Where you find it |
| --- | --- |
| `trace_root` | The folder `records` inside `trace.hostPath` of your Helm values |
| `record_id` | The page showed it to the one who shared the search. [`inspect`](logs.md#read-a-record) lists it as `shared_search_id`. |
| `manifest_sha256` | It names the catalog that the search ran on. [`export`](logs.md#read-a-record) writes the record into files, and each `turn-….json` there has it as `catalog_manifest_sha256`. |
| `bundle_dir` | The folder of this catalog, `sha256-…`. The nightly refresh keeps its catalogs in `cache/bundles` in the [refresh root](../operations/nightly-refresh.md#the-settings). The first one of a site is the `bundle_path` in the file `catalog.json`, in the folder of the [installation](../operations/install.md). |

If you have several catalogs, this prints the right one. `REFRESH_ROOT` is one of the [names in the
commands](../operations.md#names-in-the-commands):

```sh
sha256sum "$REFRESH_ROOT"/cache/bundles/*/bundle-manifest.json | grep "$manifest_sha256"
```

| Exit code | Meaning |
| ---: | --- |
| 0 | All is right (`passed`), or the plan is well formed (`plan_valid`). |
| 1 | Something is wrong (`failed`), or something couldn't be checked (`incomplete`). The command that reads a [shared search](logs.md#read-a-record) ends with 0 for `incomplete`. |
| 2 | The files can't be read (`invalid_input`). |

The report compares the conditions after each message, each card with the catalog, and
the counts, order and warnings with each other. It can't say which datasets the search
should have found. `failed` doesn't always mean a fault in the search. Your expectation
can be wrong too, or the replies come from another catalog.

To compare two versions, use the same plan and the same catalog for both. If an
expectation turns out to be wrong, correct it and capture both versions again. If you
write captures yourself, `check-search-quality --input` checks them. The fields are in
[contract.py].

## Judge results

A program can't tell whether a dataset helps somebody. So the first results of each
question are judged one by one.

1. **Write down what is relevant** for each question, before you look at the results. For
   "historical maps of Tainan", a map of Tainan and Hualien is relevant, and one of
   Hualien alone isn't.
2. **Put the results of all versions together** and remove duplicates. If you judge only
   the results of the old version, a new one loses when it finds something better.
3. **Judge without knowing** which version found a dataset, and at which place: relevant,
   not relevant, or can't be decided. Let two people or two models do this separately,
   and decide only where they differ.
4. **Compare the captures** with `check-search-quality --plan plan.json --input old.json
   --compare new.json`. For `--compare`, exit 0 means a win or tie, 1 means a loss or
   an inconclusive result, and 2 means invalid input. Read `verdict` for the outcome.

Suppose the catalog has dissolved oxygen readings for a pond but no pH readings.
Ask for each in turn. If both versions return the same oxygen dataset for the pH
question, both score zero. Only the version that shows it as a strong match gets
a `false_positive` in `strong_matches`.

For each version, `baseline` and `candidate`, you get two counts of questions:

- Of `no_relevant` questions with no relevant dataset, `false_positive` counts those
  with at least one strong card.
- Of `has_relevant` questions with a relevant dataset, `false_negative` counts those
  with no relevant card shown as strong, even if the search never returned it.

Judge all cards from both lists, including folded ones and those past rank ten.
Add any relevant datasets you know of outside the lists to `relevance_review`.
A missing or undecided judgment makes the question `unknown` for both counts.
Even for two empty lists, supply a review with empty `judgments` if nothing fits.
The list `changed` gives the case, turn and outcome for each version where they differ.

Strong cards are those in the first section before you open anything. The page
starts with `relevant_count` cards, or all cards if the count is absent. A comparison
can extend this range with `comparison_visible_count`. The page folds away weaker
cards, cards with unconfirmed conditions and copies after the first in each group.

The counts stand beside the ranking verdict. If the new version folds away the
last visible relevant card, `visible_loss` is true and the comparison reports a loss
even if the order stays the same. A missing judgment that could change the verdict
leaves it inconclusive.

For example, `next_judgment` can point to rank 2 of turn 1 in the candidate capture.
Judge that card, update `relevance_review` and compare again. The program asks first
for the largest change in rank weight and stops asking once the verdict is certain.

Both lists still score against the same ideal order (nDCG@10). Each dataset counts
once, with more weight near the top. The report shows how many of the first ten lack
judgments and resamples whole conversations to estimate uncertainty.

The [example plan] pairs questions in Chinese and English for twelve invented
datasets. Change just one fact, such as the river, and check that the catalog
has no answer to the second question. Include some requests outside data search too.

If models judged and no person did, say so wherever you show the numbers.

The report of a shared search also takes judgments, as `relevance_review` in the
capture. It then counts relevant cards that the page would hide
(`false_negative_count`), and others that it would show as relevant
(`false_positive_count`).

## How we decide on a change

1. Split your questions into two parts. Use the first one as often as you like while you
   work.
2. Keep the second part away from whoever writes the change. Use it once, right before
   the decision. Otherwise you only learn that the change fits the questions you know.
3. Look at the time of a search, the two counts in `strong_matches` and nDCG@10.
4. Ask all questions twice with each version, because a model doesn't always answer in
   the same way. There is no fixed number for "worse". We take over a change that isn't
   worse in either round, after a look at each single question that got worse.
5. Write in the pull request what you measured, with the version, the catalog and the
   hardware, and what you didn't measure.

A new version of the reranker gives other scores. Then set
[the two limits for relevance](results.md#what-counts-as-relevant) again, with the first
part of your questions.

## Change the check

In `src/depositarai/quality/`, [contract.py] checks the plan, [evaluator.py] checks
the replies and [comparison.py] compares two captures.

```sh
make test TESTS="tests/quality tests/trace"
```

[contract.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/contract.py
[evaluator.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/evaluator.py
[comparison.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/comparison.py
[example plan]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/fixtures/search-quality.json
