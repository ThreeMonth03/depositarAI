# Change the handbook

This page is for everybody who changes a page of the [handbook](../guide/index.md). How we write is
in [STYLE.md](../../STYLE.md).

## See your change

MkDocs builds the handbook from `docs/guide/`. To see a change at once, in English only:

```sh
bash scripts/ci/install/packages.sh /absolute/private/depositarai docs
TMPDIR=$(mktemp -d) /absolute/private/depositarai/docs/bin/python -m mkdocs serve
```

`TMPDIR` is a new folder, because a package loads its cache from there without a check.

To see both languages, build it as CI does, and open <http://127.0.0.1:8000>:

```sh
preview=$(mktemp -d)
PATH="/absolute/private/depositarai/docs/bin:$PATH" \
  bash scripts/ci/source/build-handbook.sh "$preview/handbook"
python3 -m http.server --bind 127.0.0.1 --directory "$preview/handbook" 8000
```

## Rules for the pages

A new page needs a line in the menus of `mkdocs.yml` and `mkdocs.zh-TW.yml`, also if it is only
in English. If you move or delete a page, add its old address at the end of
`scripts/ci/source/build-handbook.sh`. If you move only a part of it, leave the old anchors there,
above a sentence that leads to the new page.

People read the pages on the website and on GitHub, so:

- Link to another page of the handbook with a relative path, and to any other file with its
  address on GitHub.
- Put four spaces before a command or a paragraph that belongs to a list item. With three, the
  numbers start again at 1 on the website.
- Don't link from an English page to a `.zh-TW.md` file. That link is dead on the website, and the
  build doesn't notice it. The button leads there.
- Don't begin a page with front matter. The build writes its own there.

## Chinese pages

The button **中文** on the website leads to the same page in Chinese. The translation of `page.md`
is `page.zh-TW.md` in the same folder. Without one, the website shows the English text and says so.

- Give both pages the same headings in the same order. If a link leads to a heading, put the
  English anchor above the Chinese one, such as `<a id="names-in-the-commands"></a>`.
- Write each paragraph in one line. A line break between two Chinese characters shows as a space.
- Link to the Chinese file of a page if there is one.

**The last line of a translation names the English text that it was made from.** When you change the
English page, change the Chinese one too. A warning of the build then shows the new last line. Put it
in place of the old one yourself. If you don't write Chinese, leave the translation as it is. The
website then tells its readers that the English page is newer. To see what has changed since a
translation, take the number in its last line:

```sh
git diff NUMBER HEAD:docs/guide/architecture.md
```

## Publish the handbook

After a merge that changes the handbook, the workflow `Handbook` publishes it within a few
minutes. To publish `main` again without a change, use `gh workflow run handbook.yml`.

If the workflow fails, the old pages stay, and an Issue tells you. Open the failed run on GitHub
and choose **Re-run all jobs**. **Re-run failed jobs** can publish older pages, because it doesn't
build them again.

## Take the picture of the README

```sh
bash scripts/ci/install/install-npm.sh web
(cd web && npx playwright install chromium)
node web/acceptance/readme-screenshots.mjs "$BASE_URL" docs/guide/images "$DEMO_QUERY" zh-TW
```

Choose a question that shows cards and a summary, and that isn't in your
[questions for measuring](../guide/reference/quality.md). The script writes
`results.png` and stops if it reaches 300 KB. Look for private data in the picture before you
commit it.

## Record the video

The video on the first page shows one search on our own site, in seven scenes. Record it again
when the pages look different:

```sh
bash scripts/ci/install/install-npm.sh web
(cd web && npx playwright install chromium)
videos=$(mktemp -d)
node web/acceptance/demo-video.mjs "$BASE_URL" "$videos" en &&
  node web/acceptance/demo-video.mjs "$BASE_URL" "$videos" zh-TW &&
  echo "Watch both videos in $videos"
```

Each run takes some minutes. It writes `demo.webm` and the picture that stands there before the
start, `demo.png`, or the same with `.zh-TW` in the name. Both need the fonts Inter and Noto Sans
TC. At the end, the script prints when each caption begins. It fails if the video is longer than one
minute, or a file is too large. If a step fails, `failed.png` shows the page at that moment.

The question and the captions are at the beginning of the script. Another question needs a list
with a summary, two datasets with dates, and one without. Watch both videos before you commit
them: is each caption true for what the page shows, and is there no private data?
