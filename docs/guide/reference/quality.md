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
topic stays the same. For a question back or a refusal, add `status` and `reason`.
Other conditions, such as `publisher`, look like `formats`.

Without more, any subject passes, even a wrong one. To check it too, add the words that it must have
to `expected`. Each list holds the accepted forms of one word:

```json
"topic_concepts": [["wintertime", "winter"], ["waterbirds", "aquatic birds"]]
```

The order of the words, capital letters and spaces don't matter. `topic_mismatch` means that the
subject lacks one of the words, or has others too.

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
python3 scripts/depositarai.py shared-searches quality --root "$trace_root" \
  --shared-search-id "$record_id" --output "$private_dir/quality" \
  --plan "$private_dir/plan.json" --case climate-then-csv \
  --bundle "$bundle_dir" --expected-manifest-sha256 "$manifest_sha256"
```

| Value | Where you find it |
| --- | --- |
| `trace_root` | The folder `records` inside `sharedSearches.hostPath` of your Helm values |
| `record_id` | The page showed it to the one who shared the search. [`inspect`](logs.md#read-a-record) lists it as `shared_search_id`. |
| `manifest_sha256` | It names the catalog that the search ran on. [`export`](logs.md#read-a-record) writes the record into files, and each `turn-….json` there has it under `identities` as `catalog_manifest_sha256`. It is `null` for a message without a search. |
| `bundle_dir` | The folder of this catalog, `sha256-…`. The nightly refresh keeps its catalogs in `cache/bundles` in the [refresh root](../operations/nightly-refresh.md#the-settings). The first one of a site is the `bundle_path` in the file `catalog.json`, in the folder of the [installation](../operations/install.md). |

If you have several catalogs, this prints the right one. `REFRESH_ROOT` is one of the [names in the
commands](../operations.md#names-in-the-commands):

```sh
sha256sum "$REFRESH_ROOT"/cache/bundles/*/bundle-manifest.json | grep "$manifest_sha256"
```

| Exit code | Meaning |
| ---: | --- |
| 0 | All is right (`passed`), or the plan is well formed (`plan_valid`). |
| 1 | Something is wrong (`failed`), or something couldn't be checked (`incomplete`). The command that reads a [shared search](logs.md#read-a-record) writes this word as `quality`, and ends with 0 for `incomplete`. |
| 2 | The files can't be read, or the capture names another catalog than `--bundle` (`invalid_input`, or `trace_operation_failed` for a shared search). |

The report compares the conditions after each message, the period and formats of each
card with the catalog, and the counts, order and warnings with each other. It can't say
which datasets the search should have found. `failed` doesn't always mean a fault in the
search. Your expectation can be wrong too.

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

Two versions can both get 72 of 80 first cards right and still differ: five questions got better, and
five got worse. So `first_card` compares them question by question:

- `gains` lists the questions with a right first card only in the candidate, `losses` those with one
  only in the baseline. `unchanged` counts the others.
- `missing_baseline` and `missing_candidate` list the questions without any result, and `unknown`
  those where nobody has decided whether the first card is right. They don't count. Neither do
  questions without a known relevant dataset.
- `votes` counts conversations, because the questions of one conversation depend on each other. Each
  conversation has one vote, for the version that got more of its first cards right. Without a
  difference, it doesn't vote.
- `p_value` says how often chance alone would split the votes at least this unevenly, if a vote for
  either version were equally likely.

If a capture doesn't have the questions of the plan, the comparison stops, and
`question_set_mismatch` lists what is missing or different.

Each version, `baseline` and `candidate`, also gets these numbers under `strong_matches`:

- `false_positive`: of the questions without a relevant dataset (`no_relevant`), those that still got
  a strong card
- `false_negative`: of the questions with a relevant dataset (`has_relevant`), those for which the
  page shows none before you open anything, also if the search never returned it

For example, the catalog has the oxygen in a pond, but not its pH. For a question about the pH, both
versions return the oxygen dataset, so both score zero in the ranking. Only the version that shows it
as a strong card gets a `false_positive`.

Strong cards are the first `relevant_count` cards, or all of them if this number is missing. A search
that compares two datasets can have more, up to `comparison_visible_count`. The page shows them and
folds away the weaker cards, those with unconfirmed conditions, and all copies after the first in each
group. If no card is strong, the page says so and shows the whole list, except for the copies. These
cards count as shown, but not as strong.

For these counts, judge all cards of both lists, also the folded ones and those after the tenth. If
you know a relevant dataset that neither list has, add it to `relevance_review`. If nothing fits a
question, give a review with empty `judgments`, even if both lists are empty. A question with a
missing or undecided judgment counts as `unknown`. The list `changed` has the questions that only
one version gets right by these two counts, not those where only the order is different.

The two counts don't change the verdict about the ranking. But if the new version folds away the last
relevant card that was visible, or no longer finds it, `visible_loss` is true, and the comparison
reports a loss even if the score stays the same. A missing judgment that could change the verdict
leaves it inconclusive.

For example, `next_judgment` can point to rank 2 of turn 1 in the candidate capture.
Judge that card, update `relevance_review` and compare again. The program tries both
answers for each card and picks the one with the narrowest worst-case range. It stops
when the verdict is certain. If no card can help, `reason` is `no_decisive_card`.

In `judgments`, use `invalid_reply` for an unreadable answer, `timeout` for a timeout
and `undetermined` when the judge can't tell. Each has its own count. None counts as
irrelevant.

Both lists still score against the same ideal order (nDCG@10). Each dataset counts
once, with more weight near the top. The report shows how many of the first ten lack
judgments and resamples whole conversations to estimate uncertainty.

Include questions that have no answer in the catalog, because the site should say so. The easiest way
is to take a question with an answer and change one fact, such as the river. The [example plan] does
this in Chinese and English for twelve invented datasets. Include some requests that aren't a search
for data at all.

If models judged and no person did, say so wherever you show the numbers.

The report of one capture also takes judgments, as `relevance_review` of a message. It then counts
relevant cards that the page would hide (`false_negative_count`), and others that it would show as
strong (`false_positive_count`). The page shows one card for all copies. If that card is relevant,
its relevant copies don't count as hidden. If a card has no judgment there, the report is
`incomplete`, or `failed` if something is wrong.

The record of a shared search doesn't say which cards were folded as copies, so the reports count them
as shown. It also leaves out `comparison_visible_count`.

For a question with a `relevance_case` in the plan, the check also puts together again what the
reranker read. A new version of the program can give it another text, for example with the names of
the files. The check of an older capture then says `incomplete`, and `reranker_replay` lists
`passage_version`. `--compare` doesn't put this text together, so it still compares an older capture
with a new one.

## How we decide on a change

1. Split your questions into two parts. Use the first one as often as you like while you
   work.
2. Keep the second part away from whoever writes the change. Use it once, right before
   the decision. Otherwise you only learn that the change fits the questions you know.
3. Look at the time of a search and at the two counts in `strong_matches` too, not only at nDCG@10.
4. Ask all questions twice with each version, because a model doesn't always answer in
   the same way. There is no fixed number for "worse". We take over a change that isn't
   worse in either round, after a look at each single question that got worse.
5. Write in the pull request what you measured, with the version, the catalog and the
   hardware, and what you didn't measure.

A new version of the reranker gives other scores. Then set
[the two limits for relevance](results.md#what-counts-as-relevant) again, with the first
part of your questions.

## Change the check

In `src/depositarai/quality/`, [contract.py] checks the plan, [turn_check.py] checks one
reply, [relevance.py] scores the order of its cards, [evaluator.py] writes the report
and [comparison.py] compares two captures.

```sh
make test TESTS="tests/quality tests/trace"
```

[contract.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/contract.py
[turn_check.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/turn_check.py
[relevance.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/relevance.py
[evaluator.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/evaluator.py
[comparison.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/quality/comparison.py
[example plan]: https://github.com/ThreeMonth03/depositarAI/blob/main/tests/fixtures/search-quality.json
