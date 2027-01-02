# How a question is read

This page explains how a sentence becomes search conditions. Read it when a
condition came out differently than you expected, or before you change a rule.
[Follow one search](../reading-the-code.md) shows the same way from function to
function.

## An example

Somebody writes 「找 2016 年臺南的水質資料，只要 CSV」, "find water quality data of
Tainan from 2016, only CSV". Three steps turn it into a search:

```text
1. A program finds the conditions    1 = 2016 年   2 = 臺南   3 = CSV
2. A model gives them roles          new_search, 1 = include, 2 = include,
                                     3 = only, topic = 水質
3. A program applies the roles       2016, Tainan first, only CSV, topic 水質
```

The model sees the phrases only with their numbers. It never writes a year, a
place or a format, so no condition can appear that isn't in the message.

A click in the row of conditions, on the map or on "Show more results" is already
exact. It skips the first two steps.

## What the model decides

First, the model says what the whole message wants:

| `kind` | Meaning |
| --- | --- |
| `new_search` | Another subject. The conditions in force end, apart from those that the message keeps. |
| `refine` | The same search, with other conditions or a narrower topic |
| `replace` | The same search, but the topic gives way to another one |
| `record_question` | A question about one of the datasets on the page |
| `count` | How many datasets fit, including any new filters in a follow-up |
| `top_publisher` | Which publisher has the most matching datasets in a new search |
| `years` | Which years the matching datasets cover in a new search |
| `clarify` | Nobody could tell what data is wanted, so the page asks. |
| `unsafe` | It wants to change the rules, get secrets or run commands. |

For `refine`, the model returns only the new words, and a program puts the topic in force
before them. After a search for 「公園」 (parks), 「有遊戲場的」 (with a playground) gives the topic
「公園 有遊戲場」. If the new words name the old topic too, they become the topic as they are. If
the topic would get longer than 512 characters, it stays as it was, and a notice names the
words that were left out.

`replace` is for a message such as 「我是說公園，不是花園」 (I meant parks, not gardens). The
conditions stay. After a search for rainfall, 「那風速呢」 (And wind speed?) also keeps the
conditions. A bare subject starts a new search.

Then the model gives each number one role:

| Role | Meaning |
| --- | --- |
| `include` | The data must match it. For a place such as 臺南, this is so only with 「只要臺南」 (only Tainan). Otherwise its datasets come first, and others follow. |
| `only`, `also` | This format replaces the ones in force, or joins them. |
| `from`, `until` | One end of the period. The other end stays. |
| `near` | Data from around the place counts too. |
| `remove` | The limit in force ends. |
| `exclude` | The data must not match it. |
| `topic` | It is no condition, but part of the subject or of a title. |
| `unsure` | It isn't clear. The condition isn't used, and a notice says so. |

The model may only choose roles that the wording leaves open. In 「不要 PDF」 (no
PDF), for example, only `exclude` and `unsure` are possible.

A message can end a condition in words that the program doesn't know, as in 「年代隨緣」 (the
years don't matter). So in a follow-up, the model also answers `keep` or `remove` for each
condition in force that no phrase settles. A message with nothing but conditions, such as 「改成
PDF」 (change to PDF), gets no such question. Not every answer counts:

- 「取消所有條件」 (drop every filter) is a phrase with a role of its own. If the model gives it
  `remove`, every condition ends, whatever it answers for a single one.
- 「換成石虎，其他條件不變」 (leopard cats instead, keep the rest) has no words left that could end
  a condition. So all of them stay.
- A phrase decides about its own condition, unless it is part of the subject, such as the year in
  “the novel 1984”.
- An answer counts only if it says more than the `kind`, because a program may correct the
  `kind`. So for a new search with its own topic, only `keep` counts, and otherwise only
  `remove`.
- A message can also ask for something or keep a condition. If the model then ends several others
  and keeps none, it has probably misread the message, and they all stay.

An area drawn on the map stays in a new search anyway. A return to an earlier search brings back
all its conditions. The model answers for them, too, but only a phrase can end one, as in
「回到濕地，不限年份」 (back to the wetlands, any year). For a count, no answer counts.

## What a follow-up changes

After the example above, these messages change only what they name:

| Message | Result |
| --- | --- |
| 「2017 年呢」 (and 2017?) | 2017 instead of 2016 |
| 「再加上 2017 年」 (also 2017) | 2016 to 2017 |
| 「PDF 也可以」 (PDF is fine too) | CSV or PDF |
| 「改成 PDF」 (change to PDF) | PDF instead of CSV |
| 「不限時間」 (any time) | No period. The rest stays. |

A message with nothing but conditions, such as 「改成 PDF」, never ends a condition that it doesn't
name. Only if it has other words can the model take them for the end of one, as in 「改成 PDF，年代
隨緣」 (change to PDF, the years don't matter). After a search for ibises, 「CSV 的水獺」 (otters in
CSV) starts a new search without the old period.

A message can mislead both models that read it, so the page always shows which conditions it used.
After a follow-up, it also says which were added, removed and kept. For this, `condition_changes`
compares the search before and after. It doesn't look at the words.

## Words that the topic lost

The topic can lose the words that tell one dataset from similar ones. From 「吊橋那次健檢的現場照片」
(the site photos from the inspection of the suspension bridge), the model may take only 「現場照片」
(site photos) as the topic. A program compares the two. If the message has other words, the search
looks for the topic with the message after it. The page names only the topic, its translation and
the words that the site added, although the words of the message are also used.

Conditions don't belong to these words, whether they became filters or a notice says that they were
not applied. The search looks for the topic alone if one of these is true:

- The message may refuse something. A search for 「不要水庫的」 (not those of reservoirs) would find
  reservoirs. The program only looks for signs such as 「不」 or `without`. It knows a few
  frequent words that only contain one, such as 「戶外」 (outdoors) and 「排水」 (drainage). Other
  words, such as 「避難」 (evacuation), still count as a sign.
- It names a dataset of the catalog by its link or ID.
- It starts another search and keeps a filter of the last one, as in "find checklists, same kind of
  file". An area that you drew on the map doesn't count.
- It is long. The place, the topic and the message have more than 256 characters together. A story
  around the question finds other datasets.

A message that continues a search adds no words. "Show more results" keeps those of the search, and
so does a change of the filters, by a button or by a message that says nothing else but "thank you".
Any other message ends them. So do another place and the button 「只搜尋「…」」 (Only “…”). The link
to an earlier search brings its words back. After a message such as 「回到現場照片那次」 (back to the
site photos), the search looks for the topic alone.

## Dates

A period means the time that the data covers, not the day of the upload. All
examples in this table are read on 24 December 2026:

| Written | Period |
| --- | --- |
| 「2016 年」, `March 2020`, 「2010 到 2015 年」 | As written. A range in the wrong order is turned around, and a notice says so. |
| 「2021 年第二季」 (second quarter), 「2021 年上半年」 (first half) | April to June, January to June |
| 「1990 年代」, `2020s` | 1990 to 1999, 2020 to 2029 |
| 「2020 年以後」 (since), 「截至 2018 年」 (until) | One open end |
| 「民國 111 年」, 「111 年」 | 2022. The Taiwanese calendar counts from 1912. |
| 「昭和 10 年」, 「令和 3 年」 | 1935, 2021. Japanese eras since Meiji are known. |
| 「去年」 (last year), 「上週」 (last week) | 2025; Monday 14 to Sunday 20 December |
| 「最近三年」 (the past three years) | 24 December 2023 to 24 December 2026 |
| 「過去 30 天」 (the past 30 days) | 30 days, today included |
| 「今年截至今天」 (this year until today) | 1 January to 24 December 2026 |

"Today" comes from the clock of the website server and the time zone of the browser.
If the browser names none, the [time zone of the site](../operations/another-ckan-site.md) counts.
The search keeps the calculated dates, so a follow-up in the next year doesn't move
them.

These dates set no period. A notice names each of them:

- before 1600 or after 2100
- the next year or month, as in 「明年」
- impossible ones, such as 29 February 2022
- unclear ones, such as 「最近」 (recently), 「98 年」 with two digits, or 「最近三年半」
  (the past three and a half years)
- the eras of the Qing dynasty, such as 「光緒 10 年」

A **lunar date** such as 「農曆三月」 is only searched as text, because it can't be
converted safely. The search remembers it, and the page says that no period
applies, until the visitor gives another date.

A number that counts something is no year. 「1624 座橋」 means 1,624 bridges.

## Formats and endings

| Written | Condition |
| --- | --- |
| `CSV`, 「逗號分隔」 (comma separated) | The format CSV |
| 「Excel 格式」 | XLSX |
| 「試算表」 (spreadsheet) | CSV or XLSX |
| `shapefile` | SHP |
| 「CSV 或 PDF」, 「CSV 和 PDF 都要」 (both) | One of them, or both in the same dataset |
| 「副檔名 .abc123」, 「副檔名不要 zip」 | The ending of the file name, with any ending |

A format is what the file is, and an ending is only what its name says.
[How results are ordered](results.md#when-a-dataset-fits) explains how both are
known.

A format in the title of something, as in 「《CSV 檔案格式》」, sets no condition.

## Places

| Written | Effect |
| --- | --- |
| 「臺南」, 「淡水區」 | Datasets of this place come first. Others stay in the list. |
| 「只要臺南」 (only Tainan) | Only datasets of this place, and those without a known place |
| 「北部」 (the north) | Only this region |
| 「淡水區附近」 (near) | The district and its neighbors |
| 「25.03, 121.56 附近」 | The district around this point and its neighbors |
| 「25.03, 121.56 方圓 5 公里」 | A circle, at most 50 km |

A name with two meanings sets no area. 「新竹」 can be the county or the city, so a
notice asks the visitor to choose in the menu. A place outside Taiwan has no area
either, and its name is searched as text.

An area that is named twice, as in 「只看宜蘭（Yilan）」 (only Yilan), counts once. The
program compares the codes of the areas, not the words. If the model marks only one of
the two names, the other one gets the same role, unless its own wording speaks against
that.

Taiwan's regions follow the National Development Council, with Yilan in the north.
The [sources of the areas](https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/geo_data/README.md)
stand beside the data.

## Licences

| Written | Condition |
| --- | --- |
| `CC BY`, `CC BY 4.0` | CC BY. The version makes no difference, because the ID in the catalog has none. |
| 「可以商用」 (for commercial use) | Every licence that the catalog marks as open |
| 「不要 CC BY-SA」 (no CC BY-SA) | None. A notice points to the **Licence** button. |
| `CC BY-ND` | None, because no dataset has it. A notice says so. |

The file `licence.toml` of each language in [words] lists these phrases and the licences that
each of them means. The entry in [choices.py] says that a question can't leave out a licence. If
the model took "no licence that forbids commercial use" for "no commercial use", people would
get data that they may not use. So the notice names only the phrase, and not what the model took
it for. The **Licence** button can still leave out a licence.

「可以商用的 CC BY 資料」 (CC BY data for commercial use) has two such phrases. Together they
would find every open licence. So the narrower one counts, which is the one whose datasets are
all among those of the other.

## Files to download

「可以下載的」 and "that I can download" ask for datasets with a link to
[at least one file](results.md#files-that-you-cant-download). As with licences, a question can't
leave out such datasets. The **File access** button can, and it can also find those whose files
aren't public.

## What a search can't express

A search holds one topic, one period and one area. The rest gets a notice:

- two periods with a gap, such as 2010 and 2015
- a period or a place to leave out, such as 「除了台北市以外」 (except Taipei)
- pairs, such as "PDF of 2023 or CSV of 2024"
- wishes such as 「最好有座標」 (preferably with coordinates)

Sometimes a year belongs to the subject. In 「1999 年港灣調查」 (the 1999 harbor
survey) it stays in the topic, and a notice says that it is only searched as text.

## What must stay true

Every change of the code must keep these rules:

1. **Nothing gets lost.** Each condition ends in the search, in the topic or in a
   notice. `Applied.placed` says where, and the tests check it.
2. **In doubt, leave it out.** The program doesn't guess, and it never turns a refusal
   into a wish.
3. **The topic comes from the visitor.** At least half of its words must stand in the
   message or in the topic in force. The planner may add others, such as a translation.
   A topic copied from a title on the page is refused, because publishers write the titles.
4. **The planner sees the phrase that the visitor wrote.** For “published by Bay Lab”,
   the reader looks for one whole catalog name. The planner gets the phrase and
   possible roles. It sees “one selected” for a saved filter, without the catalog label. It may read a language or a licence, because these names are
   our own, and the numbered titles on the page, as data.
5. **A name alone is only an offer.** The full name of a publisher and the name of a language
   get a number wherever they stand, as in “tides by Bay Lab” or 「氣溫，英文版」 (temperatures,
   in English). A place, a year or a format wins if it explains the words as well. The same name
   gets one number, and another one if the message also refuses it. “English or Japanese” is one
   condition for a notice, because a question can't set a filter for Japanese. A visitor chooses it
   under **Language**, if the catalog has it. A message has at most 12 numbers, and names get only
   those that the other conditions leave.
6. **A name can also be the subject,** as in “history of Bay Lab”. Only the planner can tell. If it
   calls the name part of the topic, the turn goes on as if the name had no number, and no notice
   names it. The same happens if the planner writes the name in its topic but calls it a
   condition, unless the message has nothing but conditions. A notice says that a name is no
   filter if the planner is unsure and its topic doesn't have the name, if the message has the
   name more often than the topic, or if no number was left. An exclusion stays one. A publisher
   can be called “Water Quality”, and others write about water quality, too. A search for this
   alone, or for “water quality 2020”, keeps it as the subject.

## A question about a dataset

「第二筆有水溫嗎？」 (does number 2 have water temperature?) starts no search. The answer comes
from the entry of the dataset, and [file_quotes.py] also looks into the
[texts of its files](catalog.md#contents-of-csv-and-pdf-files):

1. A program cuts the texts into passages of up to 240 characters. The column names of a CSV
   file are one passage. Each word of the question that stands in a passage, or in the title or
   the file name above it, counts, and a rare word counts more. Up to 80 go on, or 20 if the
   reranker runs on the CPU: first the best one of each dataset, then of each other file, then the
   rest. If there are more, and some are in the other language, the site also translates the
   question. Passages with a word of the translation then take turns with the others. If there is
   no saved translation and no time for one, only the original words count.
2. The reranker takes the 12 that fit the original question best. It reads both languages.
   Of a long list of columns, it gets those with a word of the question first, because it
   doesn't read to the end. If it is off, busy or too slow, the shared words decide.
3. The answer model gets them with numbers, and returns up to three numbers.
4. The page shows these passages as quotes, each with a link to its file. If the entry has an
   answer too, they stand below it.

So the model writes no word of the answer. If neither the entry nor a passage has the answer,
the page says that it found none. If step 3 fails or takes too long, the page shows the answer
from the entry alone.

A sentence can state a number, so 「有幾個測站？」 (how many stations are there?) can get a quote.
A question for rows, an average or a comparison leads to the file itself.

A number in the message decides which dataset is meant, whatever the model says: 「第二筆」,
"dataset 2", "#2" or "in number 2". The model decides about "station number 2", because that
can be something else. If the question names no dataset, the one that you asked about last counts,
or else all on the page.
If the page asks which dataset is meant, a reply with only its number or title chooses the dataset.
The answer is then about the open question, in the language of that question. If the files leave
more than one answer, the page asks for the file next. A new question that ends with a question
mark takes the place of the open one.

「第二筆是誰發布的？何時更新？」 (who published number 2, and when was it updated?) asks about the
dataset itself. The model gets the start of each entry and chooses up to three. A program writes
them: 「發布單位 — …」 and 「最後更新 — …」. If all of them have a value and the model judges that the
question asks for nothing else, nobody looks into the files. The model can be wrong about that, and
it can overlook an entry. Otherwise the entries stand on top, and the answer goes on below them.
The names are in [entry_lines.py].

If the entry answers with a size, a date or a version, nobody looks into the files.
「第二筆的授權是什麼」 (what is the licence of number 2) gets no quote either, because a report
among the files can have a licence of its own. The answer is the licence of the entry, as on the
card. A question about the inside of a file, such as 「檔案裡有寫授權嗎」 (does the file name a
licence), is answered from the files. A question about the licence and another entry, such as the
method, can get a quote only if the model judges that a file has to be opened.

## When a message is refused

A small model does the *subject check*: it says whether a message is a search for data. Settings and
logs call it `scope`. It is sometimes wrong, so the answer model is asked at the same time. If a
refusal stands, nothing is searched, and the page says so and asks for a subject.
[A question about the site](#questions-about-the-site) gets an answer instead:

| Answer | If the subject check refused |
| --- | --- |
| `data` | The planner reads the message after all. |
| `nothing` | Small talk, or work that public data doesn't help with. The refusal stands. |
| `forbidden` | Private persons, harm or secrets. The refusal stands, without "search anyway". |
| `this_site` | The message asks about the site itself. The page answers in one or two sentences. |
| `distress` | The person may want to die or to hurt themselves, or fears it for somebody close. No search, whatever the subject check says. The page shows where to get help. |

If the subject check allows a search, only `distress` and a question about the site stop it here.
Without an answer in time, the subject check decides alone. The planner reads the message next, and
can still refuse it as `unsafe` or ask for a subject. After `data`, one such refusal
[may not be enough](#without-a-usable-answer).

A site can [do without this small model][use answer]. Then `nothing` and `forbidden` refuse,
`this_site` leads to the answer about the site, and without an answer in time, the page asks the
visitor to try again. Some messages are searched in spite of `nothing`, for example one that has the
ID, the DOI or a name such as `river-water` of a dataset in the catalog, or that asks for a title in
《…》 or 〈…〉.

When the line is full, the separate subject model gets the choices above without `this_site`, once.
It has two seconds, including the wait for the model. `data` leads to a plain search, and so does
`nothing` for a message that asks for a title in 《…》 or 〈…〉. For a message with only conditions,
`nothing` gives `busy`. With any other answer, nothing is searched. Without a separate model or a
usable reply the site answers `busy`. This short check uses the same rules without examples. Its
accuracy on this model is unmeasured.

The text and the phone numbers for `distress` stand in both locale files, as
`distressMessage` and `helpLines`. No model writes them. Look at the website of each
service before you change a number or its hours. In the logs,
[other rules](logs.md#which-words-are-kept) apply to such a message.

**Which messages get checked?** A question from a link becomes a draft. Sending it,
typing the same question again or retrying a turn that never ran goes through the judge.
A saved reply can be shown again without another model call. A reply of distress leaves
no saved search or summary. A repeated search or a change in the condition bar uses the
saved search, and a summary uses its cards. None takes a new message.

The button **Search for “…” anyway** uses the exact question of the refusal. After a first reply of
distress, it says **I was looking for datasets**. The page offers it as long as a conversation has
no search yet, and after distress only for the first message. The visitor explicitly asks to search
it. The scope model can still refuse it as unsafe. A site with only the answer model skips a second
judgment. The first decision about keeping the words still applies.

### Questions about the site

"Is this free?" and "Do you save what I type?" ask for no dataset. After `this_site`, a second,
short request to the answer model finds the section of the help or privacy page that answers the
question. A message that gets this answer doesn't go on to the planner. The page shows a fixed text
for this section and a link to it. No model writes the text. It stands in `site-answers.tsx`, once
for each language, and follows the settings of the site: without an outside AI service, for example,
it says that no question leaves the servers of the site. A section that a site doesn't have gets no
link.

"Who pays for this?" has no section, so the model can answer that nothing fits. Then, and without a
usable answer within 10 seconds, the decision of the subject check counts: the page refuses the
message as off topic or unsafe, or the planner reads it.

If the subject check allows a search, the site answers only a first message that names no place,
period or dataset. A message that holds only filters, such as "CSV only", gets no such answer: the
page asks for a subject. For a question about filters, the message can't name any filter: "Can I see
only CSV?" is searched, and the page asks for a subject, too. After a search, a question about the
site is answered only if the subject check refuses it. The list and its filters stay. If the subject
check found the message unsafe, the answer comes without the button **Search for “…” anyway**,
because something else can stand beside the harmless question.

The sections are `SitePart` in [turn_replies.py], and [site_section.py] says which question belongs
to which section. The prompt in [second_opinion.py] has no list of them: with one, the model missed
people in distress.

## Without a usable answer

The site can ask the model that plans the search once more:

- If the site would search your first question as written after an unusable count, it asks
  once for a search plan and uses it only with a subject or filter from your question.
- **Its reply breaks the rules.** If only the topic is wrong the second time, because its words
  aren't from the message, the roles still count, and the visitor's own words become the topic.
- **Its reply changes nothing, although the message has words of its own.** After a search for
  「公園」 (parks), the model may take 「有遊戲場的」 (with a playground) for a condition. But a
  program finds the conditions, and it has found none. If the second reply changes nothing
  either, as after 「謝謝」 (thanks), the search stays, and a notice says so.
- **It would ask you for a subject, although your first message has words of its own.** The check
  before the search must have found that you ask for data. If the second reply has no topic
  either, the page asks. After 「你好」 (hello), it asks at once.
- **It refuses your message, although it has read it as a question about data in the check.** If it
  refuses again, that counts. The first refusal stands after any other answer in the check, or none,
  as after **Search for “…” anyway**. It also stands if the subject check found the message unsafe.

Only a message that passed the judge reaches the planner. If the subject check had refused it
and the planner fails, nothing is searched. After `data` from the answer model, the page asks to
try again, and otherwise the refusal stands. For all other messages, this happens:

| Message | What happens |
| --- | --- |
| Only conditions, such as 「2017 年呢」 | The program applies those with one possible meaning and names the others. |
| Another follow-up | Nothing changes, and the page asks to try again. |
| The first question | A plain search for its words, without conditions |

A program can't tell whether a language or a licence is wanted or refused. So if a message of
only conditions names one of them, or has a word that looks like a refusal, nothing is included,
and only what is surely refused is left out of the results.

## Change something

| You want to | Change | Test |
| --- | --- | --- |
| Read a phrase that isn't found | The readers in [turn] and [dates]. Don't add a list of words for one sentence, because a notice is enough for it. | `make test TESTS=tests/api/conversation/turn` |
| Correct a role that the model gets wrong | The description of this role in [prompts.py], not `apply_roles` | The replay below |
| Add another word for a licence, a format, a period or another value | The file with its name in [words], in the folder of the language. Comments in `words/en` say what each file does. | `make test TESTS=tests/api/conversation/turn` |
| Name a licence that isn't there yet | `_LICENCE_LABELS` in [choices.py], then its words as above | The same |
| Change what a role does | `apply_roles` in [apply.py] | `make test TESTS=tests/api/conversation` |

The tests replace the model. After a change of the prompt, replay recorded messages
with the real one, and compare how many end with the right search:
[turn_roles.py] does this.

[turn]: https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/api/conversation/turn
[dates]: https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/api/conversation/dates
[prompts.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/prompts.py
[apply.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/turn/apply.py
[words]: https://github.com/ThreeMonth03/depositarAI/tree/main/src/depositarai/words
[turn_replies.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/wire/turn_replies.py
[site_section.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/site_section.py
[second_opinion.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/second_opinion.py
[choices.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/catalog/choices.py
[entry_lines.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/entry_lines.py
[file_quotes.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/api/conversation/file_quotes.py
[turn_roles.py]: https://github.com/ThreeMonth03/depositarAI/blob/main/src/depositarai/operations/evaluation/turn_roles.py
[use answer]: ../operations/models.md#let-the-answer-model-do-the-subject-check
