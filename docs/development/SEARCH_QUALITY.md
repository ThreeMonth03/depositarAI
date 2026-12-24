# Search quality

How do you know that a change didn't make the search worse? There are two questions, and
each has its own answer:

| Question | How to answer it |
| --- | --- |
| Does the search keep to the conditions, and do the cards say what the catalog says? | [Check captured replies](#check-captured-replies) with a program |
| Are the datasets on top what somebody needs? | [Judge a ranking change](#how-a-ranking-change-is-judged) with a fixed set of questions |

Neither runs in CI, because CI has no models.

## Check captured replies

You need a plan and a capture. The plan says what you ask and what you expect. The capture is
the same with the replies of the site. The command compares both, and needs no network, model
or container:

```sh
python3 scripts/depositarai.py check-search-quality --plan tests/fixtures/search-quality.json
python3 scripts/depositarai.py check-search-quality --plan tests/fixtures/search-quality.json \
  --input "$private_dir/search-capture.json"
```

The first line only checks that the plan is well formed. The second one checks the replies
and prints a report. [Set up the Python checkout](../guide/development.md#set-up-the-python-checkout)
first.

| Exit code | Meaning |
| ---: | --- |
| 0 | All is right (`passed`), or the plan is well formed (`plan_valid`) |
| 1 | Something is wrong (`failed`), or something couldn't be checked (`incomplete`) |
| 2 | The files can't be read (`invalid_input`) |

`failed` doesn't always mean a fault in the search. Your expectation can be wrong too, or the
replies come from another catalog.

### The plan

[`search-quality.json`](../../tests/fixtures/search-quality.json) has 17 conversations: years
and formats that change and go away, a new topic, invalid dates, refusals, and six searches
whose results are judged. Add a case to it, or write a plan of your own. This one asks for
climate data from 2020 to 2025, and then only for CSV files:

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

| Field of `expected` | Meaning |
| --- | --- |
| `time`, `formats` | The conditions after this message, or `null`. Always needed. |
| `retain_topic` | The topic stays the same as before. Always needed. |
| `topic_changed` | The topic must be another one. |
| `extensions`, and the [conditions from the catalog](../API.md#catalog-field-conditions) | Like `formats`. If you leave one out, it means `null`. |
| `status`, `reason` | For a question back or a refusal, for example `clarification_required` and `missing_topic` |
| `relevance_case` | The results of this message are [judged](#judge-the-results) |

`retain_topic` compares only whether the topic changed, not how the model words it. Places and
lunar dates can't be checked. Neither can a relative date such as “last year”, unless you write down
the years that it meant on that day.

### The capture

The capture has the same cases with two more fields for each message:

- `response`: the JSON of the reply. It must come from the private address
  `POST /_depositar_operator/api/turn`, because the public one leaves out the version of the
  code. Don't keep keys, cookies or tokens.
- `source_metadata`: for each dataset in the reply, its entry in `condition_metadata` of the same
  catalog bundle

If the conversation is a [shared search](SEARCH_TRACES.md#check-the-quality-of-a-record),
`search-traces quality` writes this file for you.

So that you compare the right things:

- Start each case with a new conversation, and send its messages in order. Don't repeat a
  message that failed, and don't move the later ones up. What is missing stays in the report as
  `turn_not_captured`.
- Use the same plan and the same catalog before and after a change. The report has a digest of
  the plan (`plan_sha256`).
- If an expectation turns out to be wrong, correct the plan and capture both sides again. Don't
  change only one of them.
- All replies of a case must come from the same version of the code and the same catalog.

A file has at most 8 MiB and 32 cases, a case eight messages, and a reply 20 cards.

### What it checks

- The conditions after each message, in the state and in the search that ran
- Each card against the catalog: period, formats, and whether it meets each condition. A
  dataset that is known not to match may not be there.
- That a question back or a refusal changes nothing
- That the counts, the order and the warnings fit together

A dataset without a period isn't an error. It counts as `unknown`, and the report says how many
there are. A period only has to overlap: data from 2020 to 2025 matches the year 2024.

The report can't say which other datasets the search should have found.

## Judge the results

With `relevance_case`, a message also needs people or models who judge the cards. The six
searches in the plan have examples of what is relevant and why. For “historical maps of
Tainan”, a map of Tainan and Hualien is relevant, and one of Hualien alone isn't.

1. Get the capture from a shared search, because only a record has the texts that the reranker
   scored.
2. Judge each card without knowing how the site ranked it: `relevant`, `irrelevant` or
   `undetermined`. To compare two versions, put the cards of both together first, so that the same
   dataset gets the same judgment.
3. Add the judgments to the message in the capture:

   ```json
   "relevance_review": {
     "catalog_manifest_sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
     "judgments": {"fixture-a": "relevant", "fixture-b": "irrelevant"}
   }
   ```

4. Run the check with the catalog: add `--bundle` with its folder and `--manifest` with its digest.

The report counts relevant cards that the page would hide as weaker results
(`false_negative_count`), and others that it would show as relevant (`false_positive_count`). It
also says how many of the first five are relevant.

The check builds the texts for the reranker again from the catalog, and compares their digests
with the record. If one is missing or differs, the message counts as `not_measured`. You can
then not tell what the reranker saw, so the message doesn't pass.

## How a ranking change is judged

The plan above has only six topics. Whether we take over a change of the ranking is decided
with a larger set of questions, made in
[#499](https://github.com/ThreeMonth03/depositarAI/issues/499):

- Each question starts from a real dataset. Some are easy, some hard, some have no answer in
  the catalog, and some are no search for data at all.
- For each question, the first ten results of several search methods are judged together. So
  a new method doesn't lose because it finds something that the others missed.
- Two models judge without seeing each other's answer, and a third step decides where they
  differ. **No person has judged them.** Keep that in mind when you read the numbers.
- One part is for development, and you can use it again and again. The other part is used once,
  right before the decision, and whoever wrote the change can't see it.

The main number is nDCG@10: are the relevant datasets among the first ten, and near the top?
We also look at whether the site says so when there is no answer, and at how long a search
takes. The questions aren't in Git. The results are in the PR of each change.

## Why the topic is translated

The same Chinese description gets a much lower score for an English search than for a Chinese
one, and the difference isn't always the same. So no single limit could keep what is relevant and
drop the rest. Also, a Chinese search and an English description share no words. That is why the
API first translates the topic, searches with each wording, and scores each dataset against the
wording in its own language. [Result relevance](../API.md#result-relevance) has the rules.

This has a price:

- A translation can be wrong, above all for the names of small places, such as Lyudao (綠島). This
  makes the results worse, but it never changes the topic or the conditions that the visitor
  sees.
- A dataset that only one list ranks well can get lost when all lists are joined. So the
  reranker scores up to 40 datasets, and the best 20 stay.
- A synonym finds datasets but doesn't score them. Otherwise a wrong one could push the wrong
  dataset to the top.

What a score means depends on the version of the reranker. With a new version, set the limits
again with the development questions. They are in
[`schemas.py`](../../src/depositarai/api/retrieval/schemas.py), as `RELEVANCE_FLOOR_OFFSET` and
`RELEVANCE_MARGIN`.

## Change the check

The rules are in `src/depositarai/quality/`: `contract.py` for the plan and `evaluator.py` for the
comparison. They use the date and format rules of the product, so the two can't drift apart.

```sh
make test TESTS="tests/quality tests/trace"
```
