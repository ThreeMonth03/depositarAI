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

On December 17, 2026, we sent 75 questions to the whole site. For 70 of them, at least one of
the first ten results was a dataset that fits the question. AI models judged what fits, not
people, and the site has changed since then.

We have measured only depositar.

## What it needs

Both sizes are for one Linux machine (x86-64) with k3s, a small version of Kubernetes:

| Part | To try it, without a graphics card | Our own site |
| --- | --- | --- |
| Language models | A service on the internet, which then gets every question of your visitors word for word, or models of your own. [Without any](operations/models.md#search-without-a-language-model), visitors choose the filters by hand and get no summary. | Our models, on this machine |
| Graphics cards | None. Then there is no AI summary, and no model checks how well each result fits. | Four from NVIDIA. No card used more than about 7 GB of its memory, even when eight people asked at once. |
| Processor | 4 cores | 10.5 cores always reserved, 2.5 more during an update, and up to 43 when all models are busy |
| Memory | 16 GB | 72 GB, and 2 GB more during an update |
| Disk | 60 GB | About 70 GB: 22 for the models, 12 for the programs, and 35 for the search index and the sessions. Earlier versions of the catalog need some more, which we haven't measured. |

We test the smaller size every week with invented datasets. Sizes in between may work, but we haven't
tried them. A site answers one question at a time unless you allow more, and three more can wait.
When all places are taken, the page tries again by itself. A site with a separate subject model can
answer a first question with a [plain search](architecture.md#from-a-question-to-a-list).

[Install the site](operations/install.md) takes about an hour of your time. After that, the machine
computes for some hours. You don't need to know Kubernetes. For a site that is open to visitors, you
do.

## What doesn't work yet with another catalog

Your catalog must run on CKAN, the software behind many public data portals, and have at most
10,000 datasets after filtering. You write [a short file](operations/another-ckan-site.md) with the address of
your catalog and the names of its fields. For now, you then have to do without:

- **Files at other addresses.** Each night, the site reads the contents of some CSV and PDF
  files, but only of those that are on the CKAN site itself.
- **Places outside Taiwan.** Visitors can draw a box on the map, but the site doesn't know the
  names of your cities.
- **A refresh at another time.** It starts every day at 19:30 UTC, which is night in Taiwan. No
  setting changes this yet.

The work on this is in [Issue #1239](https://github.com/ThreeMonth03/depositarAI/issues/1239).

## What you can do today

1. [Try the website on your machine](try-it.md) with invented datasets, in a few minutes.
2. Read [how it works](architecture.md) and [where your visitors' questions
   go](architecture.md#where-your-question-goes).
3. [Ask us on GitHub](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml)
   whether you may use the code, because it has no licence yet. Tell us which catalog you have.
4. [Install a site](operations/install.md) for your own catalog, and search in it.
