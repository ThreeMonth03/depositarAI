# Relative dates

The model identifies the relative period in the user's wording. The code
validates the phrase and computes absolute dates. See
`search/api/conversation/time.py` and the conversation engine for
implementation and the [private API](API.md) for the clock contract.

```text
找最近三年水質資料 (Find water quality data from the past three years)
  → The model selects a phrase from the input and returns rolling / year / 3
  → The code validates the text, kind, unit, count, and reference time
  → Compute the absolute interval, then retrieve, filter, and rank
```

## Date conventions

| Kind | Examples | Calculation |
|---|---|---|
| rolling | `最近三年` (the past three years), `過去一個月` (the past month) | Count back N years or months from the reference date. Clamp an invalid day to the last day of the target month. |
| rolling | `過去 N 天` (the past N days), `過去 N 週` (the past N weeks) | Include today, for a total of N or 7N days. |
| calendar | `去年` (last year), `今年` (this year), `上個月` (last month), `上週` (last week), `昨天` (yesterday) | Use the full calendar year, month, week, or day. Weeks run Monday through Sunday. |
| to_date | `今年截至今天` (year to date), `本月至今` (month to date) | Use the first day of the current period through the reference date. |

The start and end dates are inclusive and apply to the period the dataset
covers. For example, `最近一年` (the past year), `去年` (last year), and
`今年截至今天` (year to date) span different dates. The interface shows the
actual dates so users can confirm them.

## Validation across turns

The sole time reference is the validated `context.reference_time` and IANA
`timezone`. The BFF supplies the current UTC time for each turn. With no
clock, the engine asks for clarification.

The phrase must come from the current input. The engine rejects a mismatch
such as returning 2 for `三` (three), the wrong unit or kind, a compound
period, or an incomplete quote. The generation schema restricts the model
to phrases detected in the current turn. The engine validates the result.

The engine leaves unsupported qualifiers intact. For example, it cannot
approximate `最近三年半` (the past three and a half years) by discarding the
fraction. The grammar supports a fixed set of expressions, and unfamiliar
wording may be misinterpreted.

The session stores the resolved absolute dates. A follow-up that only changes
the format to CSV keeps the previous dates, even across a new year. A new
explicit request for `去年` (last year) resolves it again. A relative phrase
in an old pending question cannot override a new topic.
[Lunar dates use text search](SEARCH_LUNAR_TEXT_SEARCH.md).

When changing these rules, use `tests/api/conversation/test_conversation_time.py` and
related conversation tests to cover year boundaries, leap years, month ends,
time zones, missing clocks, format follow-ups, and removing date restrictions.
Run `make test TESTS=tests/website_backend` for the website flow. Assess date correctness and
retrieval relevance separately.
