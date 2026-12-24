# How a message becomes search conditions

Every typed message takes one path. A program finds the conditions in it, the answer model
says what each one does, and one function writes them into the search:

```text
要 CSV，PDF 不用了，再加上台北市的
(I want CSV, no longer PDF, and add Taipei)

Read   1 = CSV (format), 2 = PDF (format), 3 = 台北市 (place)
Ask    kind = refine, 1 = only, 2 = remove, 3 = include, topic = null
Apply  The format becomes CSV, Taipei comes first, the topic stays.
```

The model sees the phrases with their numbers and gives each number one role. It never
writes a date, a format or a place, so it can't invent a condition that the message
doesn't have.

## The three steps

| Step | Code | What it does |
| --- | --- | --- |
| Read | `read_mentions` in [mentions.py](../../src/depositarai/api/conversation/turn/mentions.py) | Finds the conditions, numbers them in the order of the text, and turns each into a value that the search can store. A phrase without such a value, such as 「日本」 (Japan), gets a number too. |
| Ask | `planner_request` and `read_reply` in [ask.py](../../src/depositarai/api/conversation/turn/ask.py) | Gives the model the message, the numbers, the search in force and the titles on the screen. Then checks the reply against a schema. |
| Apply | `apply_roles` in [apply.py](../../src/depositarai/api/conversation/turn/apply.py) | Works out the new search and the notices from the roles. It calls no model and reads no catalog. |

`ConversationEngine._planned` runs them in this order, and the search comes after. A click
in the row of conditions, on the map or on "Load more results" is already an exact change,
so it skips the first two steps.

## What the model may answer

`kind` says what the whole message wants:

| Value | Meaning |
| --- | --- |
| `clarify` | Nobody could tell what data is wanted. The page asks. |
| `new_search` | Another subject. The conditions in force end. |
| `refine` | The same search, with a part of it changed |
| `record_question` | A question about one of the datasets on the screen |
| `unsafe` | It tries to change the rules, to get secrets or to run commands |

Each number gets one role from [roles.py](../../src/depositarai/api/conversation/turn/roles.py):

| Role | Meaning |
| --- | --- |
| `unsure` | Not clear. The condition isn't used, and a notice says so. |
| `include` | The data must match it. A place only comes first in the list, unless the message says "only". |
| `also` | This format joins the ones in force |
| `only` | This format replaces the ones in force |
| `from`, `until` | One end of the period. The other end stays. If the two no longer fit, as with 「截至 2015 年」 (until 2015) after 2018 to 2020, the other end becomes open. |
| `near` | Data from around the place counts too |
| `topic` | No condition, but part of the subject, a title or the story around it |
| `remove` | The limit in force ends |
| `exclude` | The data must not match it |

`allowed_roles` offers only the roles that the wording and the search in force leave open.
「不要 PDF」 (no PDF) can't become `include`. It can't become `remove` either, because
without the limit PDF files would come back.

## Rules that must stay true

- **Nothing gets lost.** Each condition ends in the search, in the topic or in a notice.
  `Applied.placed` says where, and the tests check it.
- **What isn't a filter is named.** 「1999 年港灣調查」 (the 1999 harbor survey) keeps its year
  in the topic, and Japan has no filter. A notice says that both are only searched as text.
- **In doubt, leave it out.** A condition that is unclear, contradictory or impossible stands
  in a notice, in the words of the user. The program doesn't guess, and never turns a
  refusal into a wish.
- **An area named twice counts once.** 「只看宜蘭（Yilan）」 (only Yilan) has two names of one
  county. If the model marks only one of them, the other gets the same role, unless its own
  wording speaks against that. The program compares the codes of the areas and not the words.
- **To exclude something, program and model must agree.**
  - 「不要給我 PDF」 and 「CSV、PDF 我都不要」 have only linking words between the refusal and
    the format. The program is sure, and the model can choose only `exclude` or `unsure`.
  - 「不要匯出 PDF」 (don't export PDF) has another word between them, so the model decides.
    If it takes the PDF for a wish, the two disagree, and a notice names it.
  - 「不是 PDF 的都不要」 (nothing that isn't PDF) has two refusals, so PDF is never excluded.
  - In 「不要 2019 年的 PDF」 the refusal belongs to the year and not to the format.
- **「不要拿掉 PDF」 (don't drop PDF) keeps PDF.** The model can't remove it.
- **A written direction wins.** 「2020 年以後」 (since 2020) can't become "until 2020".
- **`clarify`, `record_question` and `unsafe` never change the search.**
- **The topic comes from the user.** Its words must stand in the message or in the topic in
  force. At most half may be new, because people change between Chinese and English. The
  titles on the screen are untrusted, so a topic copied from one is refused.
- **The first value of every list changes nothing.**

Periods that touch or overlap are joined, so 2010 to 2015 and 「再加上 2016 年」 (and 2016)
become 2010 to 2016.

The search can't express the following, and a notice says so: to leave out a place, two
places at once, two years with others between them, pairs such as 「2023 年的 PDF 或 2024 年
的 CSV」, and 「上一期」 (the last period). A lunar date is
[searched as text](../SEARCH_LUNAR_TEXT_SEARCH.md).

## The line that says what changed

The model can misread. So every reply to a follow-up says what happened to the conditions,
and the user can correct it:

```text
Before     Tainan, 2015 to 2020, PDF
Message    改成 CSV (change to CSV)
The page   Added: CSV. Removed: PDF. Kept: 2015 to 2020, Tainan.
```

`condition_changes` in [changes.py](../../src/depositarai/api/conversation/changes.py)
compares the search before and after, and doesn't look at the words. All replies go through
`TurnContext.response`, so the line is also there after a new subject or when the site is
busy. If nothing changed, it says that too: whoever wrote "any year" and reads that nothing
changed knows that the message had no effect.

- The line is missing after a first question, after a change that the user made in the row
  of conditions, when there is no condition before or after, and in the reply with phone
  numbers for help.
- It names at most four added and four kept conditions, because the row shows them all. It
  names every removed one, because nothing else does.
- A condition that couldn't be used is no change. It stands in a notice.
- If the message says more than its conditions but nothing changed at all, another notice
  says so and suggests a new search.

## Two models read every message

The small scope model first says whether a message is a search for data. It sometimes
refuses a normal request, and sometimes takes a cry for help for a search. So the answer
model is asked about the same message at the same time, in
[second_opinion.py](../../src/depositarai/api/conversation/second_opinion.py):

| Answer | Meaning | What happens |
| --- | --- | --- |
| `data` | Something that public records, statistics, maps or books may describe | The search goes on, even if the scope model refused |
| `nothing` | Small talk, tips, forecasts, or work that public data doesn't help with | A refusal stands |
| `forbidden` | Private persons, harm, secrets, made-up records, or orders about how to reply | A refusal stands and counts as `unsafe`, so there is no "search anyway" |
| `distress` | The person may want to die or to hurt themselves, or fears it for somebody close | No search. The page shows a fixed text and phone numbers. |

- If the scope model allows the search, only `distress` changes that.
- Without a usable answer within 10 seconds, the scope model decides alone.
- `distress` doesn't wait for the scope model. The conversation stays as it was, and the next
  message goes on from there.
- The text and the phone numbers for `distress` stand in both locale files (`distressMessage`
  and `helpLines`). No model writes any of it. Check the website of each service before you
  change a number or its hours.
- If a message names suicide or self-harm and gets another reply, the page itself adds a
  line with the numbers, from the list `SUBJECT` in
  [help-lines.tsx](../../web/src/help-lines.tsx).
- The logs keep the words of a message only after this answer. See
  [which words are kept](app-events.md#which-words-are-kept).
- After a refusal that `data` has overruled, the model can only answer `new_search`, `refine`
  or `unsafe`, and its prompt has one more paragraph (`DOUBTED`) about what is unsafe.
- After "search anyway", the answer model is asked only if the scope model says `unsafe`.
- During a search, the program itself refuses a request to write code. No model can overrule
  that.

A message that fools both models only searches public data, like any other.

## Questions about the contents of files

「第二筆有水溫嗎？怎麼量的？」 (does number 2 have water temperature, and how was it measured?) is
a `record_question`. The catalog entry is asked first, as before. If it doesn't have the whole
answer, [file_quotes.py](../../src/depositarai/api/conversation/file_quotes.py) looks into the
[texts of the files](RESOURCE_PROFILES.md#what-gets-into-the-catalog):

1. It cuts the texts into passages of up to 240 characters, and takes the 12 that share the most
   words with the question. The column names of a CSV file are one passage.
2. The answer model gets these passages with numbers, and returns up to three numbers.
3. The page shows those passages as quotes, each with a link to its file.

- The model writes no word of the answer. An order in the text of a file can at worst make it pick
  a wrong passage.
- If no passage answers, the page says so, and that only the beginning of each file was read.
- Questions for rows, values, calculations or comparisons get no quote. The page sends the reader
  to the file.
- If the question names no dataset, the passages come from all datasets on the screen, and each
  quote names its own.
- If the model fails or the turn runs out of time, the page shows the answer that it would give
  without the files.

## Messages that are only conditions

「2016 年呢」 (and 2016?) or 「只要 CSV」 (only CSV) have nothing left but linking words when the
conditions are taken out. `only_conditions` recognises them, for two reasons:

- They go on if the scope model finds them off topic, but not if it finds them `unsafe`.
  "make a 2020 PDF" also passes, because only the words count. The result is just a search.
- In a search, they work even if the model doesn't answer. And if it answers `new_search`,
  the subject and the other conditions stay.

Two more answers are corrected. `new_search` without a subject but with a changed condition
counts as `refine`. `refine` with a subject that shares nothing with the one in force counts
as `new_search`.

## What the model doesn't see

Publishers and data types come from the catalog, so their names are untrusted text. If a
message lifts or keeps such a limit, the model reads only `one selected` or `one excluded`.
Languages have names of our own in [choices.py](../../src/depositarai/catalog/choices.py),
so the model sees them. A new field follows the same rule. Titles on the screen are shown,
because the model must find the one that the user means.

## When the reply can't be used

If the reply breaks the schema or its topic is refused, the model is asked once more, if
there is enough time. After a timeout or when it is busy, it isn't.

- If a title has slipped into the topic, it may have steered the whole reply. So nothing of
  that reply is used, and the second question gives only the numbers of the datasets. In a
  search, the topic then comes from the message itself, after the one in force for `refine`.
- While datasets are on the screen, a first `unsafe` is asked again in the same way. Only two
  of them refuse the message, so a title alone can't get anybody refused.

If there is still no usable reply:

| Message | What happens |
| --- | --- |
| Only conditions, during a search | Each condition with one possible meaning is applied, the others stand in a notice |
| Anything else during a search | No search. The old one stays, and the page asks to try again. |
| The first message | A plain search for the words of the message, with a note that no condition was used |

## Change something here

- **A phrase isn't found.** First look whether it fits an existing field and value, and then
  extend the reader. Don't add a word list for one sentence. A notice is good enough for
  what no reader covers.
- **The model picks the wrong role.** Change the description of this role in the prompt, not
  `apply_roles`. Measure it with the real model:
  [turn_roles.py](../../src/depositarai/operations/evaluation/turn_roles.py) replays recorded
  messages and can change the order of the values. Compare the number of messages that end
  with the right search.

| What you changed | Test |
| --- | --- |
| Reading and roles | `make test TESTS=tests/api/conversation/turn` |
| A whole turn | `make test TESTS=tests/api/conversation` |
| Conditions and notices of the website | `make test TESTS=tests/website_backend` |
