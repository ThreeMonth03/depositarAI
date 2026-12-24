# Dates and eras

[Civil dates](../src/depositarai/api/conversation/dates/civil_dates.py) are read from the
message and [converted](../src/depositarai/api/conversation/dates/calendar_eras.py) to
Gregorian dates. [Conversation planning](development/CONVERSATION_PLANNING.md)
describes how a date becomes a condition.
See the [search guide](guide/using-search.md), [relative date rules](SEARCH_RELATIVE_TIME.md),
and [lunar text search](SEARCH_LUNAR_TEXT_SEARCH.md).

## Era rules

| Input | Behavior |
|---|---|
| `111 年的澎湖古蹟資料` (Penghu historic sites in year 111) | Read ROC year 111 as 2022, because the catalog covers 2022 and not the year 111 CE. Include a conversion notice. |
| `民國 111 年` or `民國一百一十一年` (ROC year 111, in digits or Chinese numerals) | Add 1911 to get 2022 and include a conversion notice. |
| `西元 111 年` (111 CE) | Leave the date filter unset and name the date in a notice. The filter starts at 1600. |
| `明治 28 年` (Meiji 28) | Convert it to 1895. Qing era names such as `光緒` (Guangxu) are not converted: a notice names the year. |
| `1624 座橋` (1,624 bridges) | Read the number as a count, because `座` is a counting word. "Data on 1624 bridges" is a count as well, but "1624 maps" can be maps of 1624. |
| `民國 113 年 2 月 29 日` (February 29, ROC year 113) | Validate the leap day and convert it to 2024-02-29. |
| `民國 111 年 2 月 29 日` (February 29, ROC year 111) | Leave the date filter unset, because the date is invalid, and name it in a notice. Keep the previous conditions. |
| `最近三年` (the past three years) | Apply the relative time rules. |

ROC and CE are year-numbering systems. Lunar and Gregorian are calendars.
An explicit ROC date uses the Gregorian month and day unless the user marks
it as lunar. Lunar conversion is outside the scope of this parser.

## Preserve meaning and state

The code reads every written date, range, quarter and half-year with its
Gregorian bounds. The planner says what each of them does in the message: a
wanted period, a start, an end, a part of the subject, or a limit to remove.
A range that is written backwards is put in order, and a notice says so.

A date that the code cannot resolve sets no filter. A notice names it, and the
topic, formats, and other conditions stay in place. The same happens when one
message names two separate periods, because a search holds only one.

Format edits distinguish `keep`, `clear`, and replacement with 1–4 allowlisted
values separately for `include` and `exclude`. An empty array cannot represent
both keeping and clearing a group.

Date filters compare the period the data covers. The metadata modification
date plays no role. Records with unknown dates stay marked, and a valid query
date yields no coverage guarantee for individual cards. The service has
no general parser for academic years, fiscal years, historical eras, or
arbitrary calendars.

When changing these rules, run
`make test TESTS="tests/api/conversation tests/website_backend"` to cover short ROC years, leap days, format retention,
and date replacement across turns. Evaluate real model quality separately
with a fixed set of queries.
