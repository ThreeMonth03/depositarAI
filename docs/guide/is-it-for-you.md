# Is it for you?

This page is for people who run a data catalog or have many datasets, and want to know whether
depositar AI is worth a closer look.

**In short:** depositar AI searches one catalog today, depositar. Our site for it is a private
test on a machine with four graphics cards. You can't run a site of your own yet, because the
file of one model isn't published. But you can try the website with invented data.

## What your visitors get

A usual search box finds the words that a visitor types. depositar AI also finds datasets
that describe the same thing in other words or in another language. It reads the years, the
place and the file format in a sentence such as:

> Find river water quality in Taipei City for 2024, CSV only

It then lists the datasets, marks what it couldn't confirm, and writes a short summary with
links to its sources. [Search for data](using-search.md) shows this from a visitor's side.

The website is in Chinese and English. It doesn't replace your catalog, because every result
leads to its page there.

## How good the results are

On December 17, 2026, we sent 75 questions to the whole site. For 70 of them, at least one of
the first ten results was a dataset that fits the question. AI models judged what fits, not
people, and the site has changed since then.

We have measured only depositar.

## What it needs

The site runs on one Linux machine (x86-64) with k3s, a small version of Kubernetes. We have
tested only this size:

| Part | Amount |
| --- | --- |
| Graphics cards | Four from NVIDIA. No card used more than about 7 GB of its memory, even when eight people asked at once. |
| Processor | 10.5 cores always reserved, 2.5 more during an update, and up to 43 when all models are busy |
| Memory | 72 GB, and 2 GB more during an update |
| Disk | About 70 GB: 22 for the models, 12 for the programs, and 35 for the search index and the sessions. Earlier versions of the catalog need some more, which we haven't measured. |

Fewer or smaller cards may be enough, but we haven't tried them. However many people ask, the
cards answer one question at a time, and four more wait. Every further question gets a
[plain search](architecture.md#from-a-question-to-a-list), which needs no graphics card.

The installation takes about four days, most of them unattended. You need somebody who knows
Linux and Kubernetes. [Install the site](operations/install.md) describes each step. Wait for
the missing model first. Without it, a site can't answer questions.

## What doesn't work yet with another catalog

Your catalog must run on CKAN, the software behind many public data portals, and have at most
10,000 datasets. You write [a short file](operations/another-ckan-site.md) with the address of
your catalog and the names of its fields. For now, you then have to do without:

- **The nightly refresh.** New datasets don't appear by themselves, and deleted ones stay.
- **Places outside Taiwan.** Visitors can draw a box on the map, but the site doesn't know the
  names of your cities.
- **Example searches.** Those on the first page are written for depositar.

The work on this is in [Issue #1239](https://github.com/ThreeMonth03/depositarAI/issues/1239).

## What you can do today

1. [Try the website on your machine](try-it.md) with invented datasets, in a few minutes and
   without a graphics card.
2. Read [how it works](architecture.md) and where your visitors' questions go.
3. [Ask us on GitHub](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml),
   and tell us which catalog you have.

The code has no licence yet. Ask us before you use it for a site of your own.
