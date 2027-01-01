# Search for data

**There is no public site yet.** This page describes the search of our private test. You can
[try the website on your own machine](try-it.md) with invented datasets.

Write what data you need, in Chinese or English. One sentence can hold the topic, the place,
the years and the file format:

> Find river water quality in Taipei City for 2024, CSV only

Datasets from Taipei then come first, but [others follow](#narrow-the-results). You can also write a
whole question. A new search looks for its topic, and for the other words in it.

The site lists up to ten datasets that fit, each with its publisher, its licence and the number
of its files. Select a title to open the page of the dataset on depositar, where you find the
files and the terms of use.

If you know the name of a file, write only the complete name, such as "water_quality_2024.csv". The
name that a file got when you downloaded it works too. The dataset that has this file comes first.
If more than three datasets have a file of that name, the site searches for its words instead.

You can also ask about the site itself, for example "Is this free?" or "How do I export
citations?" If it finds the answer in its own pages, it gives you one or two sentences, usually with
a link to the page that says more.

The site keeps your questions, and some sites also send them to an AI service of another company.
[What happens to your question](#what-happens-to-your-question) says more.

## Narrow the results

Write a follow-up below the results, or use the buttons above them, such as **Period**, **Place**
and **Format**. **More** shows the rest of the buttons. On a phone, **Filters** shows all of them.
A filter that is set has a label instead of a button: select the label to change the filter, or
**×** to remove it. If the label can't be selected, as for a file extension, you can only remove
the filter. The other filters of your search stay as they are.

| You want | Write |
| --- | --- |
| Another year | "change the year to 2022" |
| All years again | "remove the time filter" |
| Another topic | "search for land use instead", or select **New search** |

**A place works differently from a year or a format.** If you only name a city or a county, its
datasets come first, and others follow. To see nothing else, write "only":

| Write | What you see |
| --- | --- |
| "soil data in Taipei" | Datasets from Taipei first, then those from other places |
| "soil data, only in Taipei" | Only datasets from Taipei. Those that name no place are behind a button at the end of the list. |

Some names belong to several places. If you search for "roads near 中正區", the site asks above the
results whether you mean the one in Taipei or the one in Keelung. Your other filters stay.

## What you can filter by

| Filter | What you can write | Good to know |
| --- | --- | --- |
| Years | "from 2015 to 2020", "since 2020", "before 1900", "last year" | These are the years that the data covers, not the date of the upload. A dataset from 2018 fits "from 2015 to 2020" too. |
| Places in Taiwan | "Taipei City", "northern Taiwan", "near Hualien", "within 5 km of 25.05, 121.5" | With "northern Taiwan" or "near Hualien", you see only datasets from that area. "Near" works with cities and counties. For a district, write its full Chinese name, as in "near 淡水區". You can also use some English spellings, such as "near Tamsui District" or "near Danshui". For a place in another country, draw a box on the map under **Place**. |
| Formats | "CSV only", "CSV or JSON", "no PDF", "file extension .gpkg" | "CSV only" means at least one CSV file, and "no PDF" leaves out every dataset that has a PDF file. |
| Licences | "for commercial use", "CC BY" | "For commercial use" finds datasets with an open licence. depositar decides which licences are open. |
| Files | "that I can download" | Some datasets have a description, but no file. Their results say so, and this filter leaves them out. |
| Publisher | "published by Bay Lab", "tides by Bay Lab or East Lab" | Write the full name, or choose it under **More**. If you write "published by" and the catalog doesn't have the name, or several names fit, the site tells you that it left this filter out. |
| Language | "in English", "Chinese only" | In a question, you can name only these two. For another language of the catalog, choose it under **More**. If the publisher names none, the site can often tell Chinese or English from the text, and marks it "(inferred)". |

The page shows the filters above the results, so you can check whether it understood you.

For example, the winter of 2023 is December 2023 to February 2024. Select the label to change the
dates.

It also says which part of your sentence it couldn't use as a filter. **Not applied** means that
the site left the part out. This happens when you exclude a place or a licence, name two
separate periods, or write only "recent". To exclude a licence, use the **Licence** button above
the results. If you name two places, such as "soil data in Hualien or Taitung", the site
searches for both names as ordinary words instead.

The site highlights one matching word or phrase in the title and one in the description. It
looks for your words first, then for the translation that this search used. If neither appears,
nothing is highlighted.
When you search for 「台北」, the site also matches 「臺北」.
In titles and descriptions, a single Chinese character or a very short English word is never marked.

## Why a result is "unconfirmed"

Suppose that you ask for data from 2024, and the publisher of a dataset hasn't said which years it
covers. The dataset may be what you need, so the site keeps it. It puts the dataset after those that
surely fit, often behind **Show more** at the end of the list, and says why: "No dates given, so we
can't tell whether it has data from 2024."

The same can happen with a place. If you draw an area on the map or search within a distance, and a
dataset names only its district, the site can't know on which side of your line the data lies.

It can also happen with a format. It often happens with a licence, because almost
two thirds of the datasets name none. Open the page of the dataset to find out. If it doesn't
name any terms either, ask the publisher before you use the data.

## See how complete a description is

**Description check**, under **Details** in a result, opens a page about its description. The page
shows what is given for ten entries. The columns of the CSV files follow if the site has read any. A
program counts the points by fixed rules, without an AI model:

| Points | When |
| --- | --- |
| 1 | The entry is given. |
| 0.5 | The entry is empty, but the site found it in the title, the description or the files. |
| 0 | The entry is missing, and the program found nothing. |

If the period or the place is missing, but AI found it elsewhere in the record, the page shows the
sentence. The score stays the same. Not every site has this. The sentence stands in the record word for
word, but AI may have misunderstood it.

These are the ten entries:

| Entry | Why it matters |
| --- | --- |
| Description | Without it, readers can only guess the content from the title. |
| Keywords | They help people who search in other words to find the dataset. |
| Period | Without it, a search for certain years can't always confirm that the dataset fits. |
| Place | Without it, a search for a certain place can't always confirm that the dataset fits. |
| Language | Without it, a search for one language can't always confirm that the dataset fits. |
| Data type | It says whether the data is a table, a document or an image, for example. |
| Method | It says how the data was made, so readers can judge whether to rely on it. |
| Organization or author | It says whom to ask about the data. |
| Licence | It says whether others may use the data, and on which terms. |
| File format | It says which kind of program opens the files. |

Some of them have a rule of their own:

- **Description:** One that repeats the title, or adds only one or two characters, gets no point.
- **Period:** Years in the title, such as 「民國112年」, get half a point. Often they are the years of
  a project and not of its data. A column with the name "date" gets none, because the name doesn't
  say which years the file covers.
- **Place:** Without a place from the publisher, a CSV file can bring half a point. It needs
  columns for both latitude and longitude, or a column for coordinates (座標). Without column names,
  its first row needs a longitude and a latitude of Taiwan side by side, with at least three
  decimals each.
- **Organization or author:** The page names the organization, or else the author, after the word
  "Author:". The text after the first sign of a contact, such as "Tel", "@" or a long number, is left
  out. If no name is left, the entry is missing. A search for a publisher finds only organizations.
- **Licence:** "License not specified" gets no point. Neither does a dataset that is only marked as
  open, because nobody can tell under which licence.
- **File format:** The page names the same formats as the result. A reading that confirms the
  publisher's format earns a full point. If only the file gives the format, it earns half a point.
  When a publisher leaves the format out, depositar may fill it in from the address of the file.
  That earns a full point too, because the catalog doesn't record who filled it in.

**Version 2 of these rules came in December 2026.** In version 1, only an organization
counted, so a dataset with only an author had one point less.

**The score says nothing about the quality of the data.** Good data can have a poor description.
Only the publisher can improve it, on depositar. The page usually shows the change on the next day.

## How far you can trust the summary

For a list with relevant results, there can be an **AI summary**. It says in one to three sentences
which datasets fit best. If you see **Generate AI summary**, press it to ask for one. The number at
the end of a sentence leads to the dataset. If the sentence speaks about one part of it, such as a
column name, that part is marked. **Back to AI summary** takes you back. The title, the years and
the formats come from the catalog. An AI model writes the rest from the description of the dataset.

**The summary can be wrong, and it can miss a better dataset.** So look through the list too,
and read the page of a dataset before you cite it.

## Ask what is inside a dataset

You can ask about a dataset in the list, for example: "Does number 2 record water temperature,
and how was it measured?" The page then shows what the catalog says about it. If the files say more,
it also quotes up to three passages from them, word for word, with links to the files. If your
question isn't quite right, select **Edit** next to it.

You can also ask about the dataset itself, for example: "Who published number 2, and when was it
updated?" The answer comes from the catalog. If an entry is empty, the answer usually says so.

The page can only describe the datasets of the current list. If you ask about one of an earlier
search, it says so and shows **Go back to this search**. Select it, then ask again.

We have read only the beginning of some PDF files and the names of the columns in some CSV
files. If nothing fits, the page says so, but the answer can still be in the file. To look
up, calculate or compare values, open the file yourself.

## Ask how many datasets there are

Ask "How many datasets are about water quality?", or after a search "How many of these have a CSV
file?" The site counts datasets in the whole catalog, not values in their files. It says what it has
counted, and how many more datasets it couldn't check, if there are any. Below the number, it lists
the matching datasets, and your next question is about this list.

You get only the number, and your list stays, if no match is certain, or if your question and the
list both filter the same thing, such as the format. In a new search, you can also ask which
publisher has the most datasets, or which years they cover.

## If you find too little

1. Remove a filter, first the format and then the years. If nothing fits all your filters, the page
   offers what helps, such as "Remove “CSV”: 21 datasets", or a search without any filter. The new list can be shorter than that number, because it shows only the datasets that
   fit best. With one to three results, the number counts the further datasets in the catalog that
   fit. Each offer can show one of them as an example, which you can open first.
2. Use a wider word. If there is nothing about "chlorophyll a", try "water quality".
3. Look at the end of the list. **Show more** opens the unconfirmed and weaker matches that you have
   already. After that, **Show more results** searches again for up to ten more, which counts as a
   question.

If you see **Email us about a missing dataset** after an empty or weak list, the link opens a draft
email with the catalog version and, if the search has one, its reference. Your question isn't in it,
so add what you were looking for before sending. While the site keeps its records, the reference can
help the operator find your question. Each question has one of its own. If there is none, write when
you searched. If you don't want that, delete the line.

The site searches descriptions, not values. It can find out who measures the temperature of a river,
but not how warm it was yesterday. After such a question, **Files that may have the answer** can
name up to three files with a column that fits.

## Keep and share your results

**Your search lasts 30 minutes from your first question.** Shortly before it ends, the page shows
**Keep for 30 more minutes**. You can use it up to five times. When the site is busy, it may not be
possible, so download the list in time if you need it.

You can ask up to 20 questions in one search, and each changed filter counts as one. **View previous
results** opens the earlier list and costs no question, but your next question is still about the
latest list. **Go back to this search** runs an earlier search again with its filters, also after
you load the page again. It counts as one question. Save what you want to keep. **Download and share**, to the
right of the number of results, opens this menu:

- **Download list** saves the list as a CSV or JSON file, with a link to each dataset.
- **Download citations** saves a RIS file with all datasets of the list, for programs that manage
  references, such as Zotero.
- **Copy summary and sources** copies the AI summary with the links to its datasets.
- **Copy link to this search** makes a link with one question, written from the topic and the
  filters you have now. The page says which filters it can't express. Whoever opens the link finds
  the question in the search box, can change it, and has to send it.

You can also save less than the whole list:

- **Add to comparison**, under **Details** in a result, puts two or three datasets side by side.
  **Download comparison** saves the table as a text file, with the links and room for your notes.
  **Days in common** includes both ends: a period that ends on March 14 and one that starts on March
  1 share March 1 to 14. The table uses only the dates that the publishers declared. If one of them
  gives only a month or a year, it names the months or years in common instead, and the periods may
  still share no day. If two CSV files have a column with the same name, check the units and what a
  row stands for before you join them.
- **Download citation**, under **Details** in a result, saves a file for programs that manage
  references, such as Zotero. Look up the year of publication on the dataset's page. The catalog
  knows only the date of the last change.

The site's **Help** page says how many questions you can ask in an hour.

## What happens to your question

**Some sites send your question to an AI service of another company,** in full and before
anything is masked. On our own site, all models run on its own machine, and no other company gets
the question. The page **Data and privacy** of each site says how it is there, and names the
service.

To make the search better, the site also keeps your questions, your filters and the results that you
open. If its monitoring collects them, they stay there for up to 365 days. The programs of the
site also write them into log files. Older files are deleted about two days after the last entry.
The newest one stays until it is full or its program is replaced, so it has no fixed limit.

In these records, the site masks the usual forms of e-mail addresses, the numbers of Taiwanese IDs
and residence permits, Taiwanese telephone numbers that begin with “0”, and those that begin with
“+”. If its operator has chosen so, it also keeps your own words, and until your search expires, it
always holds them. It can't recognize names, postal addresses and other telephone numbers, so please
leave them out. Only the people who maintain the site and its server can read these records.

If you turn on **Help improve search**, the site also records your whole next search in your own
words, without masking anything. It deletes this record after seven days, or earlier if you ask for
it.

The page **Data and privacy** has all the details and is binding.

## Get the whole catalog

For one number, [ask the site](#ask-how-many-datasets-there-are). To compare many datasets or make
your own statistics, use the whole catalog as one file. If the operator of the site offers it, you
find it under **Help**. It has the descriptions and the lists of files. When the catalog changes,
the site writes a new file, usually at night. Its format is SQLite, a common format for databases.

For a question such as "Which CSV files have a water temperature column?", save the
[guide and the program](https://github.com/ThreeMonth03/depositarAI/tree/main/skills/ckan-catalog)
from **Help** in one folder. Then give Claude Code, Codex or another AI tool the folder and your
question. You can also run the program yourself, with Python 3.9 or later. After it has downloaded
the catalog, it works without a network.

When you export the catalog to a spreadsheet, treat cells that begin with `=`, `+`, `-`, `@` or a
control character as text. Otherwise the spreadsheet can run them as formulas.

**There is no public API,** which would let your own program use the search. Use the file instead.
Only if you run a site of your own, your program can search there with [the requests of the
website](reference/website-api.md).
