# Search datasets

Describe the data you need in your own words. The home page offers example
searches. Choose one to fill the search box, then review or edit it before
submitting.

## Start a search

Enter a dataset topic and select **Search** (↑). You can give the topic,
coverage period, and format in the same request. Each input can contain up to
512 characters. For longer requests, start with the topic and add conditions
in follow-ups.

Search normally loads up to 10 results. Select **Load more results** if the
latest turn has 10 cards and every card meets the relevance threshold, or if
the turn had no relevance assessment. This runs a search with the same
conditions and expands the list to up to 20 results. It uses one search from
your quota. The page shows progress and placeholders while it waits for the
dataset cards.

**Help** opens a separate page about asking questions, filters, and search
limits. **Data and privacy** in the footer explains what the site records, for
how long, and who can access it. Both pages show one topic at a time. Select a
tab to change the topic, copy the URL to share it, or use the browser's Back
button to return to the previous one. Printing includes every topic.

**Back to search** on the help page restores your conversation, draft, and
scroll position. On the data and privacy page it opens an empty search, so open
that page in a new tab to keep your results.

On sites with voluntary test recording, **Help improve search** appears in
the search header. Open the notice and opt in. The choice takes effect the
next time you start a new search.

**Explore depositar** opens the public catalog in a new tab.

## Change conditions on the results page

In the latest results, open **Time** to set coverage years or **Format** to
include or exclude resource formats. Select a chip to edit its condition or
select its × to remove that condition, for example to stop excluding ZIP.
Applying a change reruns the search for the same topic and uses one search from
your quota. If there are no results, you can remove the year limit or select
one of the suggested filter changes to broaden your search.

## Refine a search with a follow-up

Enter a follow-up in the box below the results and submit it. Chips above the
results show the applied conditions. If a condition was omitted, a notice
appears in the same area. Open **About these results** for details.

| Change | Example follow-up |
| --- | --- |
| Require a format | "CSV only" |
| Include or exclude a file extension | "File extension .abc123" or "No .zip" |
| Change the coverage period | "Change the year to 2024" |
| Remove the time restriction | "Remove the time filter" |
| Change the topic | "Search for land use instead" |

Choose **New search** in the header to start over. You can expand earlier
turns within the conversation to see their cards and corresponding conditions.

## Resource formats

"CSV only" matches any dataset listing at least one CSV resource, including
datasets that also offer other formats. The catalog uses declared formats and
filename extensions even if no one has parsed the file. For example, a
`.zip` file declared as SHP qualifies as both SHP and ZIP. Excluding ZIP also
excludes that dataset.

| Example follow-up | Condition | What matches |
| --- | --- | --- |
| "CSV only" | **Lists CSV** | The dataset lists a CSV resource. |
| "CSV or JSON" | **Lists CSV or JSON** | The dataset lists at least one of those formats. |
| "Both CSV and JSON" | **Lists CSV and JSON** | The dataset lists resources in both formats. |
| "No ZIP" | **Excludes ZIP** | The dataset has no ZIP resources. |

A follow-up can change one part of the format filter, such as allowing PDF as
an alternative or clearing exclusions. Other conditions stay in effect. If
one message includes and excludes the same format, the site applies neither
and says so in a notice.

The condition bar uses **or** between alternative formats and **and** between
conditions that must hold together. A search holds one period, so it cannot
pair each year with its own format. A request for PDFs from 2023 or CSVs from
2024 applies neither pair, and a notice names them. Search for one pair at a
time.

Use the toolbar to filter by **Publisher**, **Data type**, **Language**, or
**Licence**. Counts reflect the results shown for that turn. Open **Publisher**
to search for a name. You can include any of the selected values or exclude
selected values within a field. Filters across different fields, including time
and format, must all match. The toolbar and conversational search share format
options such as HEIC, KML, and WAV. A catalog resource declared as `image/heic`
matches HEIC. Conversational search also recognizes TIF, Excel, Word, and
Shapefile.

A message can lift one of these four filters by its name, such as "any data
type" or "clear the publisher filter".

You can also ask for a licence in your own words, such as "water quality data
that I may use commercially" or "forest maps under CC BY". **Open** stands for
all licences that the repository marks as open. They allow any use, also a
commercial one. "Non-commercial" finds these and CC BY-NC-SA. If you also name
a licence, as in "CC BY data that I may use commercially", the search looks for
that licence only. Many datasets name no licence. The site can't tell what they allow, so they come after the
matches and carry the note "Unconfirmed: licence". Read the terms on the
dataset page before you use the data.

Cards can retain a dataset with an unconfirmed condition. For example, when
resource metadata and filenames provide no usable format, the site cannot
confirm a format exclusion. It can also flag time when coverage dates are
missing, when the only stated date does not fall fully inside the requested
period, or when a resource filename mentions the requested year but the
dataset's declared coverage omits it. Format chips still show the formats
the source lists, so a card can show PDF while another format is unconfirmed.
Web links such as videos or map viewers do not count as ambiguous download
formats. Check the source dataset page to confirm.

## File extensions

For a type outside the built-in format list, specify the extension, such as
"file extension .abc123". The filter checks the end of the resource filename
without regard to case. For example, `.abc123` does not match `.xabc123`.
You can request all of `.csv.gz` or just `.gz`. Condition chips distinguish
inclusion from exclusion.

Include the leading dot, or use the equivalent of "file extension" directly
before the extension name. For example, "副檔名不要 zip、rar" (exclude the
file extensions zip and rar) also works. Requests such as "CSV only" still
refer to formats. If the filename appears only in a URL parameter or the resource
is an unrecognized web page, the card may flag the extension as unconfirmed.

## Coverage periods

Time conditions refer to the period covered by the data. Creation, publication,
and last-update dates are separate metadata.

- Use Gregorian or explicit Republic of China (ROC) years. For example,
  "民國 111 年" (ROC year 111) corresponds to 2022.
- A period can use the years 1600 to 2100. For old maps, try "1624 to 1662" or
  "before 1900". Write years of the Qing dynasty as Gregorian years.
- If you give the endpoints in reverse order, the site puts them in order,
  searches, and says so in a notice.
- A search can use one continuous period. If you already set 2010–2015 and
  ask to add 2020, the period stays 2010–2015 and a notice names 2020. Ask for
  "2010 to 2020" or "change the year to 2020" instead.
- "Until 2015" or "since 2020" sets one end and keeps the other. If the period
  in force lies beyond the new end, as with 2018–2020 and "until 2015", the
  other end becomes open.
- A request for "2000–2010, except 2009" keeps the continuous range. A notice
  names 2009, because datasets covering it can still appear.
- "Recent" by itself sets no period, and a notice says so. Give a period such
  as "the past year" or explicit endpoints. When the query already specifies a
  period such as "the past ten years", the site uses it. "Recently" in
  background about your own work does not set a coverage filter.
- Relative dates such as "last year" use the search's reference date and time
  zone. Check the date in the conditions section under **Help**.
- Lunar dates remain in the search text without calendar conversion or a date
  filter. Use Gregorian dates for precise coverage filtering.

The condition chip shows full years or months as "2035", "Mar 2024", or
"2020–2025". Other ranges show both endpoint dates. Future years are valid
because planning records can cover them.

## Search by area

You can include a region in the first request or refine the location after
the results appear. Open **Area** in the condition bar. Select a city or county,
draw a rectangle on the map, or enter its four bounds with the keyboard and
preview the area. Select **Apply** to search that area or **Cancel** to
keep the previous conditions.

Enter bounds in WGS84 decimal degrees. A rectangle can span up to 10° in
either direction and must stay on one side of the antimeridian. Any dataset
with a known location intersecting the rectangle can qualify, including
datasets outside Taiwan. The list shows up to 20 results and counts those
inside the selected area and those with unknown locations separately. Expand
the unknown-location results to inspect them.

A manually selected area remains in the conversation until you remove it
with × or choose **Clear area** and apply the change. Applying or clearing
the area uses one search from your quota.

## Read dataset cards

A card shows the title, organization, description excerpt, coverage dates,
coverage area, and resource formats when available. Select **Show full
description** to expand a long description. Select the title to open the
dataset's original page.

The coverage label shows the dataset's stated period. For example, a dataset
covering 2020–2025 can match a request for 2024. Cards omit the time label
when the catalog provides no usable coverage date. If only one endpoint is
available, the card labels the missing start or end. An unconfirmed location
label expands to explain the gap.

If a dataset has no coverage dates and its title states a period in the ROC
calendar, the card reports that period **(from title)** and search uses it
for time filtering. Check the original page because a title can refer to a
project or event year rather than an observation period. When only one
endpoint is known, that endpoint confirms the match if it falls entirely
inside the requested period. A start of February 2022 can confirm a match
for 2022. A start listed only as 2022 leaves a June 2022 match unconfirmed.

Results whose conditions can be confirmed appear separately from possible
matches. Select the notice on a card to see what information is missing.
For example, a dataset that lists PDF may contain another resource with an
unknown format. If all returned conditions are unconfirmed, the page shows
a notice above the list. Open **About these results** for details.

Clearly related datasets appear first. The site collapses weaker matches by
default. Use the toggle to show or hide them. Expanded cards carry a **Less
relevant** label. When there are no clearly relevant results, the site
suggests trying a different keyword and keeps weaker results available below.
The ranking model can misjudge relevance. Printing preserves the current
expanded or collapsed state.

Each card has a number. The summary and the downloaded list use the same
numbers, and you can use them in a follow-up, such as “Is the second one a
CSV file?”

**Help** explains data sources, place-name matching, and date definitions.
Retrieval applies time and format conditions at the index and verifies them
on candidates. Each retrieval path and the merged list has a candidate limit.
Counts on screen describe the displayed results.

Taiwanese city, county, township, and district names can affect ranking.
Taiwanese regions, nearby places, and coordinate-based radii can set an area.
If the site has no area for a place, it searches for the place name as text
and says so above the results. For places outside Taiwan, search by name or
draw an area on the map. A year or a format in a name, as in "the 1999 harbor
survey", is also only searched as text. To filter by it, use the condition bar.

A location exclusion such as "exclude Taipei City" appears under **Not
applied**. The site searches the rest of the topic without the excluded
place name, and the results may still include that location. A soft
preference also appears under **Not applied**. A message can set the
**Language** filter to Chinese or English, as in "datasets in English" or
"英文資料". For another language, use the toolbar. The × beside a notice
dismisses it while keeping the search and results. Resource format labels show
what the dataset lists.

The line below a title names the publisher, the licence and the number of files.
**No licence listed** means that the publisher gave none, so ask before you reuse
the data. The files can include links to other sites.

Cards show **CSV field preview** or a file excerpt with a source link when
the active catalog indexes a resource profile. The CSV extraction uses the
first row according to the selected header policy. PDF excerpts contain a
bounded portion of the source text. Search uses these previews for dataset
discovery. For full file text, CSV row values, or calculations, open the
source file. Time chips use dataset metadata or a period in the title under
the rule above.

## Read the AI summary

When relevant results are available, the **AI summary** can show one to three
sentences above the results. Each sentence names a dataset that fits your
request and says what it holds. The number at the end of the sentence links
to its card.

An AI model writes the description from the title, description, tags and file
names in the catalog. The website itself adds the title, the period and up to
three formats, so these always agree with the card. If a description can't be
shown, the sentence has only the title and these facts. If the model finds no
dataset that fits, the summary names the closest one and says that it doesn't
seem to fit your request exactly. Look at the other results too: the model
can overlook a dataset.

The description can still be incomplete or wrong, or repeat an error in the
catalog. The model is asked not to give measured values or say which place is
best. For those, open the original dataset page.

## Download the result list

Above the latest results, select **Download** and choose CSV or JSON. The
list contains dataset IDs, rank, titles, organizations, links, licences,
formats, numbers of files and coverage status, along with the search
conditions, versions, and timestamps.
If you used **Load more results**, the list uses the expanded results
already delivered to your browser. Download original files from their
dataset pages.

JSON includes `metadata` and `items` and currently uses `schema_version: 7`.
Each item includes `condition_parts`, which records confirmation for
individual filters, and `relevance`. The relevance values are `relevant`,
`weak`, and `not_judged`. The list includes weaker matches even when they
are collapsed. `temporal_coverage.source` gives the source of the coverage
period. In CSV, the corresponding field is `coverage_source`. A value of
`title` indicates a period taken from the title. A licence that this site knows
is in `licence.id`, such as `cc-by`, and any other is in `licence.text`, in the
publisher's own words. CSV has the columns `licence_id` and `licence_text`. If no
licence is listed, `licence` is `null` and both columns are empty.

CSV uses UTF-8. The `record_type=metadata` row gives the search conditions
and versions. Rows of type `dataset` contain the dataset list. Both formats
retain metadata for an empty result list. CSV prefixes values that could be
interpreted as spreadsheet formulas. JSON keeps the original values.

If the site supplies a catalog version, `metadata.data_version` identifies
the snapshot for troubleshooting. The list records the query reference time,
browser receipt time, and export time. Counts beside filter options remain
in the search reply and recovery data.

A download contains up to 20 displayed results and has a 1 MiB limit. If the
site cannot confirm the list for the current turn, **Download** reports
that the list is temporarily unavailable while the results remain readable.
Starting a new search, session expiry, or a change of identity clears the
list on the page. Manage previously downloaded copies on your device.

## Troubleshoot empty results and unused conditions

If there are no results, try a wider year range, remove a format restriction,
or use a more general topic.

When the site cannot use a condition, it still searches and names that
condition in a notice. You can set most of them in the condition bar. The site
asks a question only when it cannot tell which data you want. A request
outside dataset search is refused. Both leave the current conditions and
results in place.

| Request | What to do |
| --- | --- |
| A vague period such as "recent" | Give a concrete period such as the past year, or allow any time. |
| An extra year beside an existing range | Ask for one continuous range or for the new year alone. |
| A last-updated date | Use a coverage period if it matches your intent. |
| A numerical answer, comparison, or file calculation | Describe the data that would answer your question. Open **About these results** for details and use the source files for calculations. |
| Location exclusions, language requests, or preferences in a query | Review **Not applied** under **About these results**. Supported conditions, such as CSV, still apply. |
| A request about a specific result's file contents | Describe the desired data to find datasets. Open the source file to inspect or calculate from it. |
| An unrelated task such as writing a program | Change the request to a topic for dataset search. |

| What the page reports | Next step |
| --- | --- |
| Waiting for a search slot | The site resubmits after the displayed delay. A search that has yet to start does not consume quota. |
| Connection lost and reconnecting | Leave the page open. It shows the results once the connection is back, for up to 10 minutes, and this counts as one search. If your question didn't reach the site, it goes back in the box, and you can choose **Try this search again**. |
| Keyword search with conditions omitted | Open **About these results** to see which conditions were omitted and why. Try again when the service is less busy, or rephrase an unrecognized condition. |
| Service busy, connection limit reached, or requests too frequent | Wait, then choose **Try this search again** or resubmit. |
| Your earlier searches are still running | Two searches can run at the same time, for example in two tabs. Wait until one has finished, then choose **Try this search again**. |
| AI or hourly quota used up | Wait for the displayed time, or browse [depositar](https://data.depositar.io). |
| Shared network quota used up | Visitors on the same network, such as a school or company, share this quota. Try again later. |
| **Verifying your browser…** | Verification starts in the same tab if there is no conversation. If it finishes and the access check passes within two minutes, the site submits the saved query once. On timeout or failure, it restores the query to the input box. |
| Browser verification is needed again | The existing conversation, results, and omitted conditions remain visible. Choose **Verify again** to leave the page, then start a new search after verification. |
| Browser verification failed | Enable cookies and JavaScript, then choose **Verify again**. If the site cannot save the draft, you can cancel. |
| The message didn't change the search | The site kept the topic and the filters. Choose **New search** to look for something else, or rephrase the change. |
| Search expired, fell out of sync, or lost its connection | Start a new search. If your last question got no answer, choose **Start a new search and keep your question**. Set the filters again. |

Search state lasts up to 30 minutes with a limit of 20 turns. Reloading the
page starts a new search. You can keep two searches open, and a third one ends
the older of the two. To keep your findings, download the result list or save
links to the original dataset pages.

[Handbook home](index.md) · [Architecture](architecture.md)
