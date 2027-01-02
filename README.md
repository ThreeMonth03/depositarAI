# depositar AI

[![CI](https://github.com/ThreeMonth03/depositarAI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ThreeMonth03/depositarAI/actions/workflows/ci.yml)

depositar AI finds public research data for you. You write what you need in your own words, in
Chinese or English, for example:

> Find river water quality in Taipei City for 2024, CSV only

It lists the datasets that fit, says in a short summary what they contain, and links to the page
of each one. It also finds datasets that say the same in other words or in the other language,
and it marks what it couldn't confirm. All its models can run on the site's own machine. Then no
question goes to an AI service of another company.

For each dataset, [a page of its own](docs/guide/using-search.md#see-how-complete-a-description-is)
shows which details are given, which ones the site found elsewhere, and which are missing. If you
prefer your own AI assistant, such as Claude Code or Codex, a site can offer
[the whole catalog as one file](docs/guide/using-search.md#get-the-whole-catalog) for it.

**There is no public site yet.** The one that we run is a private test. You can
[open the page with invented datasets](#try-it-on-your-machine) in a few minutes, or
[try it privately with your own catalog](docs/guide/operations/install.md). A site for visitors
[needs more](docs/guide/operations/open-to-visitors.md#what-you-need). There is no numbered release
yet, so use the branch `main`. One person maintains the project with the help of AI agents, so
nobody can promise you support.

[![The page after a search for data about coral reefs, with a summary, filters and the first dataset](docs/guide/images/demo.png)](https://www.threemonth03.com/depositarAI/)

Select the picture to watch this search in the handbook. The video takes one minute and has no
sound.

## Try it on your machine

You can open the website with invented datasets in a few minutes. It needs Linux on x86-64, Git,
[Node.js 24](https://nodejs.org/en/download) and
[uv](https://docs.astral.sh/uv/getting-started/installation/), but no graphics card:

```sh
git clone https://github.com/ThreeMonth03/depositarAI.git
cd depositarAI
bash scripts/ci/install/install-npm.sh web
npm --prefix web run build
uv run --project dependencies --only-group checkout npm --prefix web run dev
```

Open the address after `Listening on`, and search for `coastal erosion data for 2024, CSV only`.
[Try it on your machine](https://www.threemonth03.com/depositarAI/try-it/) says what you should
see, and what this doesn't show. With only Python 3.12 or newer, you can also [try the tools
without a website](docs/guide/try-it.md#try-the-tools-without-a-website), for example to see what
the search would take from your own CKAN site.

This shows the pages, but no real search. These are the ways to run it:

| | On your machine, as above | [With your own catalog](docs/guide/operations/install.md) | Our own site |
| --- | --- | --- | --- |
| Datasets | A few invented ones | Yours, from a CKAN site with at most 10,000 public datasets [after filtering](docs/guide/operations/another-ckan-site.md#the-size-of-your-site) | Those of [depositar](https://data.depositar.io) |
| Who reads the questions | Nobody. The answers are prepared. | The AI service that you choose, or a model that you run yourself. [Without a language model](docs/guide/operations/models.md#search-without-a-language-model), nobody: visitors then choose the filters by hand, and there is no summary. | Models on our own machine |
| AI summary | Prepared | With the reranker [on a card](docs/guide/operations/models.md#use-your-own-card-for-the-reranker) or [on the CPU](docs/guide/operations/models.md#the-reranker-on-the-cpu) | Yes |
| What it takes | A few minutes | About an hour of your time, then some hours of computing | Four graphics cards |

## Where to go on

The handbook is in [English](https://www.threemonth03.com/depositarAI/) and
[Chinese](https://www.threemonth03.com/depositarAI/zh-TW/).

| You want to | Page |
| --- | --- |
| Find data, and know how far to trust the results | [Search for data](docs/guide/using-search.md) |
| Decide whether your data catalog should try this | [Is it for you?](docs/guide/is-it-for-you.md) |
| See how good the results are, also next to CKAN's own search, and what we haven't measured | [How good the results are](docs/guide/is-it-for-you.md#how-good-the-results-are) |
| Try it with your own CKAN catalog | [Install the site](docs/guide/operations/install.md) |
| Know what happens to a question, and which models read it | [How it works](docs/guide/architecture.md) |
| Look after a site | [The work of an operator](docs/guide/operations.md) |
| Let your site answer other questions, or add a step to its search | [Your own agents, tools and search steps](docs/guide/operations/your-own-agents.md) |
| Change the code | [Make your first change](docs/guide/development.md), [contributing](CONTRIBUTING.md) |
| Ask a question, or report something that doesn't work | [This form](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml), in English or Chinese |
| Report a security problem | [The private form](SECURITY.md#report-a-problem) |
| Look up an interface, a rule or a setting | [The API of the search](docs/guide/reference/api.md), [the requests of the website](docs/guide/reference/website-api.md), [settings](docs/REFERENCE.md) |

## Data source and licence

The datasets come from [depositar](https://data.depositar.io), a public catalog of research data.
depositar AI is a project of its own, and depositar doesn't run or endorse it. The page of each
dataset on depositar has its terms of use.

Copyright (C) 2026 the contributors of depositar AI

The code is free software under the [GNU Affero General Public License](LICENSE), version 3 or any
later version. You may use it, change it and pass it on, also for money. If you pass it on, or offer
a changed version as a website, you must give people your source code under the same licence. There
is no guarantee. All our texts, such as the handbook, the other pages in `docs/` and this page, are
under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). The work of others keeps its
own licence, which stands beside it: [maps](src/depositarai/catalog/geo_data/README.md),
[place names](src/depositarai/catalog/region_data/README.md),
[dictionaries](deploy/config/opensearch/dictionary/README.md),
[packages of the page](web/src/third-party.txt) and
[models](docs/guide/operations/models.md#what-the-licences-ask). We wrote parts of the code and of
the texts with AI tools.

**Additional permission under section 7 of the licence, for the files in
`src/depositarai/reranker`:** you may combine them with PyTorch, Transformers, `regex`, the model's
own program code and NVIDIA's CUDA libraries, and pass on the combination. Those five parts stay
under their own terms, and our files stay under the AGPL. If you change our files, you may take this
permission out.

**Three models that we trained further are public, too.** The first two are under the Apache License
2.0, and the third is under [OpenMDW 1.1 and the Apache License
2.0](docs/guide/operations/models.md#what-the-licences-ask):

- The [request filter](https://huggingface.co/threemonth03/depositarai-request-filter-ministral-3-8b)
  says whether a message asks for data. Our own site uses it, and [so can
  yours](docs/guide/operations/models.md#use-our-model-for-the-subject-check).
- The [search model](https://huggingface.co/threemonth03/Llama-depositarai-dataset-search-embeddinggemma-2)
  finds descriptions of datasets by their meaning. In our whole search, it was slightly worse than
  the model without our training, perhaps by chance. So we don't use it.
- The [question model](https://huggingface.co/threemonth03/depositarai-question-reader-nemotron-3.5-bolt-e4b)
  reads a question and plans its search. In a test, it needed about a fifth of the time of gpt-oss
  20B. Our own site uses it, and [so can
  yours](docs/guide/operations/models.md#let-a-small-model-read-the-questions).
