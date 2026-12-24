# Relative dates

The code finds a relative period in the user's wording and computes its
dates. The model only says what the phrase does in the message. See
[time.py](../src/depositarai/api/conversation/dates/time.py) for the phrases,
[how a message becomes conditions](development/CONVERSATION_PLANNING.md) for the turn,
and the [private API](API.md) for the clock contract.

```text
找最近三年水質資料 (Find water quality data from the past three years)
  → The code reads 最近三年 as rolling / year / 3 and computes the interval
  → The model answers that condition 1 is a wanted period
  → Retrieve, filter, and rank with that interval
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
clock, the period is not applied and a notice names it.

The period comes from the current input, never from the model's reply. The
code does not approximate a phrase that it cannot compute: `最近三年半` (the
past three and a half years) sets no dates and gets a notice. The grammar
supports a fixed set of expressions, and unfamiliar wording may be
misinterpreted.

The session stores the resolved absolute dates. A follow-up that only changes
the format to CSV keeps the previous dates, even across a new year. A new
explicit request for `去年` (last year) resolves it again.
[Lunar dates use text search](SEARCH_LUNAR_TEXT_SEARCH.md).

When changing these rules, use `tests/api/conversation/test_conversation_time.py` and
related conversation tests to cover year boundaries, leap years, month ends,
time zones, missing clocks, format follow-ups, and removing date restrictions.
Run `make test TESTS=tests/website_backend` for the website flow. Assess date correctness and
retrieval relevance separately.
