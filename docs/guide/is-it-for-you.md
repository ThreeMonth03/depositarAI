# Is it for you?

This page is for people who run a data catalog or have many datasets, and want to know whether
depositar AI is worth a closer look.

**In short:** you can install a site for your own catalog on one machine and try it yourself. It
isn't ready for your visitors yet. The only catalog that depositar AI searches every day is
depositar. Our site for it is a private test on a machine with four graphics cards.

One person maintains the project, with the help of AI agents. You can ask questions on GitHub, but
nobody can promise you an answer by a certain day, or a repair. Plan with somebody of your own who
looks after your site.

## What your visitors get

A usual search box finds the words that a visitor types. depositar AI also finds datasets
that describe the same thing in other words or in another language. It reads the years, the
place and the file format in a sentence such as:

> Find river water quality in Taipei City for 2024, CSV only

It then lists the datasets, marks what it couldn't confirm, and writes a short summary with
links to its sources. [Search for data](using-search.md) shows this from a visitor's side.

The website is in Chinese and English. It doesn't replace your catalog, because every result
leads to its page there. If your visitors also ask for other things, such as your opening hours, you
can [add your own agents and tools](operations/your-own-agents.md).

## How good the results are

AI models wrote all the questions below, not people. For each question of these tests, one dataset
was the right one before we asked. We counted how often it was among the first ten results, and how
often it came first:

| Questions to our own site | Among the first ten | In first place |
| --- | ---: | ---: |
| 80 everyday questions (December 26, 2026) | 79 | 72 |
| 70 about datasets without a description (December 26) | 62 | 51 |
| 120 of three kinds, asked for the comparison below (December 30, older version) | 104 | 95 |
| 100 new ones, asked with and without the change below (December 30) | 98, without it 92 | 87, without it 70 |

**Compared with the search that comes with CKAN.** We asked CKAN's own search the 120 questions,
too. The two didn't search exactly the same data. CKAN had a copy of the catalog from December 28,
without the names of the authors. Our site had a newer catalog and also searched excerpts of files.
With its delivered settings, CKAN had the right dataset among the first ten for 27 of the 120
questions. Then we took the best of 24 settings, chosen with 150 earlier questions:

| Kind of question | Number | depositar AI | CKAN with the best settings |
| --- | ---: | ---: | ---: |
| A few keywords | 40 | 40 | 40 |
| Other words than those of the record | 40 | 32 | 12 |
| A whole question in English | 16 | 16 | 16 |
| A whole question in Chinese | 24 | 16 | 23 |

So depositar AI helps most when a visitor doesn't know the words of your catalog. If your visitors
know them, [better settings of CKAN](better-ckan-search.md) may be enough, for keywords and for whole
questions. [All numbers and settings](https://github.com/ThreeMonth03/depositarAI/issues/1457) are on
GitHub.

**Whole questions in Chinese.** The last row shows a fault of the version that we asked. One cause
was that it searched only for the short topic of a question. The version that our site has run since
December 30 usually also searches for the other words of the question. We asked 100 new questions
without this change, with it, and in the same CKAN with its best settings. For the 50 whole
questions in Chinese, the right dataset came first 35 times without the change, 45 times with it and
47 times in CKAN. It was among the first ten 46, 49 and 50 times. So with these settings, CKAN is as
good at such questions. Over all 100 questions, depositar AI had 98 among the first ten and CKAN 87,
again because of the questions in other words. We also used these questions to decide about the
change, which can favor our site. [Our
numbers](https://github.com/ThreeMonth03/depositarAI/issues/1466#issuecomment-8221071636) and [those
of CKAN](https://github.com/ThreeMonth03/depositarAI/issues/1457#issuecomment-8224803967) are on
GitHub.

**With other catalogs.** On December 29, we took 300 records each from public catalogs in Canada,
Australia, Germany and Japan, and asked 48 questions in English, French, German and Japanese. For 38
of them, one of the first five results fitted. For 8 more, one fitted in part. [The numbers of each
country](https://github.com/ThreeMonth03/depositarAI/issues/1449#issuecomment-8201830497) are on
GitHub, too. Your visitors still see a page in Chinese or English.

**With other language models.** In December, our site read questions and wrote summaries with
gpt-oss 20B, but a service on the internet can do this, too. On December 30 and 31, we asked 30
invented questions with gpt-oss 20B, with Gemini 3.5 Flash-Lite at Google and with gpt-oss 120B at
Groq. Both services ran with free accounts. Two AI judges agreed that each model understood at least
28 of the questions. This shows that a site can work with other models, but 30 questions are too few
to say which one is better. [The numbers of each
model](operations/models.md#how-good-the-models-of-two-services-were) also show where they made
mistakes.

AI models also judged the results of the four catalogs and of the three models. We don't know yet
how often real visitors find what they need.

## What it needs

Both sizes are for one Linux machine (x86-64) with k3s, a small version of Kubernetes:

| Part | To try it, without a graphics card | Our own site |
| --- | --- | --- |
| Language models | A service on the internet, which then gets the full text of every question, or models of your own. [Without any](operations/models.md#search-without-a-language-model), visitors choose the filters by hand and get no summary. | Our models, on this machine |
| Graphics cards | None. The example leaves out the reranker and the AI summary. You can run the reranker on the CPU, but it is slow there. | Four from NVIDIA. No card used more than about 8.3 GiB of its memory, even when several people asked at once. |
| Processor | 4 cores | 11.5 cores always reserved, 2.5 more during an update, and at most 59 when everything is busy |
| Memory | 16 GB | 108 GiB reserved, and 2 GiB more during an update. About 13 GiB were in use when a few people searched. |
| Disk | 60 GB | About 75 GB: 28 for the models, 12 for the programs, and 35 for the search index and the sessions. Earlier versions of the catalog need some more, which we haven't measured. |

We test the smaller size every week with invented datasets. Sizes in between may work, but we haven't
tried them. A site answers one question at a time unless you allow more, and three more can wait.
When all places are taken, the page tries again by itself. A site with a separate subject model can
answer a first question with a [plain search](architecture.md#from-a-question-to-a-list).

[Install the site](operations/install.md) takes about an hour of your time. After that, the machine
computes for some hours. You don't need to know Kubernetes. For a site that is open to visitors, you
do, and also [a second machine](operations/open-to-visitors.md#what-you-need). If a service on the
internet reads the questions, first see [how many searches its free account
allows](operations/models.md#how-much-quota-a-search-needs).

## What doesn't work yet with another catalog

Your catalog must run on CKAN, the software behind many public data portals, and have at most
10,000 datasets after filtering. You write [a short file](operations/another-ckan-site.md) with the address of
your catalog and the names of its fields. For now, you then have to do without:

- **Files at other addresses.** Each night, the site reads the contents of some CSV and PDF
  files, but only of those that are on the CKAN site itself.
- **Places outside Taiwan.** Visitors can draw a box on the map, but the site doesn't know the
  names of your cities.

## What you can do today

1. [Try the website on your machine](try-it.md) with invented datasets, in a few minutes.
2. Read [how it works](architecture.md) and [where your visitors' questions
   go](architecture.md#where-your-question-goes).
3. [Install a site](operations/install.md) for your own catalog, and search in it. The code is free
   software, so you don't have to ask us. If you change it, your visitors must be able to get [your
   source code](https://github.com/ThreeMonth03/depositarAI/blob/main/README.md#data-source-and-licence).
4. [Tell us on GitHub](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml)
   if something is missing for your catalog.
