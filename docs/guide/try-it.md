# Try it on your machine

You can open the website on your own machine in a few minutes. It needs no graphics card,
account or Kubernetes. The datasets are invented, so you see how the pages work, but not how
well it finds real data.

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
