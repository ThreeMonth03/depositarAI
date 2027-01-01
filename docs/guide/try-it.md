# Try it on your machine

With [the tools below](#what-you-need), you can open the website on your own machine in a few
minutes. It needs no graphics card, account or Kubernetes. The datasets are invented, so you see how
the pages work, but not how well it finds real data. If you have only Git and Python, [try the
tools](#try-the-tools-without-a-website) instead.

## What you need

- Linux on an x86-64 machine. We have tried no other system.
- Git
- [Node.js 24](https://nodejs.org/en/download)
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which also gets the right Python

## Start the website

1. Get the code:

    ```sh
    git clone https://github.com/ThreeMonth03/depositarAI.git
    cd depositarAI
    ```

2. Build the website:

    ```sh
    bash scripts/ci/install/install-npm.sh web
    npm --prefix web run build
    ```

    The last line says `built in` and a time.

3. Start it:

    ```sh
    uv run --project dependencies --only-group checkout npm --prefix web run dev
    ```

    After up to a minute you see `Listening on` and an address. Open this address in your
    browser.

To stop the website, press Ctrl+C.

## Search

1. Search for `coastal erosion data for 2024, CSV only`. You should see four confirmed
   matches, with the filters 2024 and CSV above them.
2. Write `change the year to 2022` below the results. The filter changes, and the page says
   what it kept.
3. Select **New search** and search for `颱風路徑`, which means typhoon tracks. This time, there
   is a summary above the results.

The website speaks the language of your browser. The button at the top changes it. The titles of
the datasets are always in Chinese.

## What this doesn't show

No model runs here. A small program gives prepared answers, so other questions may bring odd
results, and every search is fast. [How it works](architecture.md) says what a real site does,
and [Is it for you?](is-it-for-you.md) says what it needs.

## Try the tools without a website

Two programs of this project work without a website. One shows what the search would take from a
CKAN site, and the other one searches a downloaded catalog. They need Python 3.12 or newer, but no
other packages and no network.

Get the code as in the first step above. Then write an example into a new folder:

```sh
python3 scripts/depositarai.py try-fields --example ../example
```

The command says what the search would take from an invented CKAN site:

```text
The search would take 8 of 9 datasets.
...
  1             every dataset must have type=dataset. Add their type to
                site.types if you want them: info (1).
...
  title         8 from title
  start_time    6 from start_time
...
```

So one entry isn't a dataset, and two datasets have no start date. [The fields of your
site](operations/another-ckan-site.md#the-fields-of-your-site) says how to try your own site.

The new folder also has the file `catalog.sqlite`. Visitors of a site can download such a file and
search it on their own machine:

```sh
cd ../example
python3 ../depositarAI/skills/ckan-catalog/catalog.py overview
python3 ../depositarAI/skills/ckan-catalog/catalog.py search \
  --terms 海岸侵蝕 "coastal erosion" --year 2024 --format CSV
```

The first command counts the datasets by publisher, topic, format and decade. The second one finds
two datasets, one in each language:

```text
Matches 2 Uncertain 3
...
  header_missing 3
  dates_missing 2
...
  hits {'title': ['海岸侵蝕']}
...
  hits {'title': ['coastal erosion']}
...
```

Three more are uncertain, because nobody has read the column names of their CSV files. Two of them
also have no date.

The
[guide of this program](https://github.com/ThreeMonth03/depositarAI/blob/main/skills/ckan-catalog/SKILL.md)
has the other commands.
