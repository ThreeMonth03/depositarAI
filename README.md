# depositar AI

[![CI](https://github.com/ThreeMonth03/depositarAI/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ThreeMonth03/depositarAI/actions/workflows/ci.yml)

depositar AI finds public research data for you. You write what you need in your own words, in
Chinese or English, for example:

> Find river water quality in Taipei City for 2024, CSV only

It lists the datasets that fit, says in a short summary what they contain, and links to the page
of each one. It also finds datasets that say the same in other words or in the other language,
and it marks what it couldn't confirm. By default, all its models run on the site's own machine, so
no question goes to an AI service of another company.

![The page in Chinese after a search for historical maps and old photos of Tainan, with a summary, filters and the first dataset](docs/guide/images/results.png)

**There is no public site yet.** The one that we run is a private test.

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
see, and what this doesn't show.

## Where to go on

The [handbook](https://www.threemonth03.com/depositarAI/) is in English and Chinese.

| You want to | Page |
| --- | --- |
| Find data, and know how far to trust the results | [Search for data](docs/guide/using-search.md) |
| Decide whether your data catalog should try this | [Is it for you?](docs/guide/is-it-for-you.md) |
| Try it with your own CKAN catalog | [Install the site](docs/guide/operations/install.md) |
| Know what happens to a question, and which models read it | [How it works](docs/guide/architecture.md) |
| Look after a site | [The work of an operator](docs/guide/operations.md) |
| Change the code | [Make your first change](docs/guide/development.md), [contributing](CONTRIBUTING.md) |
| Look up an interface, a rule or a setting | [The API](docs/guide/reference/api.md) and the pages beside it, [settings](docs/REFERENCE.md) |

## Data source and licence

The datasets come from [depositar](https://data.depositar.io), a public catalog of research data.
depositar AI is a project of its own, and depositar doesn't run or endorse it. The page of each
dataset on depositar has its terms of use.

The code has no licence yet. Ask us before you use it for a site of your own.
