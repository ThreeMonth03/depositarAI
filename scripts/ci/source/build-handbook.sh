#!/usr/bin/env bash
# Build the handbook website into a new folder, first in English and then in
# Chinese. A warning of MkDocs fails the build.
set -euo pipefail
site=${1:?Usage: build-handbook.sh NEW_FOLDER}
# In /tmp, a folder or a link that is already there can belong to somebody else.
# mkdir refuses both. Then only this account can write into the folder.
umask 022
mkdir -- "$site"

scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
# jieba, which splits Chinese text for the search, loads its cache from here
# without a check.
export TMPDIR=$scratch
HANDBOOK_CHINESE=$scratch/pages
HANDBOOK_TRANSLATED=" "
export HANDBOOK_CHINESE HANDBOOK_TRANSLATED

# The Chinese site has the same pages: x.zh-TW.md in the place of x.md, or the
# English x.md under a note until somebody translates it. The notes are front matter,
# so a page can't have front matter of its own.
cp -r docs/guide "$HANDBOOK_CHINESE"
pushd "$HANDBOOK_CHINESE" > /dev/null
pages=$(find . -name '*.md' ! -name '*.zh-TW.md' -printf '%P\n')
while read -r page; do
  chinese=${page%.md}.zh-TW.md
  if [[ ! -f $chinese ]]; then
    sed -i '1i ---\nuntranslated: true\nsearch: {boost: 0.5}\n---\n' "$page"
    continue
  fi
  HANDBOOK_TRANSLATED+="$page "
  # The last line of a translation names the English text that it was made from.
  english="<!-- English: $(git hash-object --no-filters "$page" | cut -c1-12) -->"
  mv -- "$chinese" "$page"
  last=$(tail -n 1 -- "$page")
  if [[ $last != "$english" ]]; then
    echo "::warning file=docs/guide/$chinese::The English page has changed. Translate the change, and then make this the last line: $english"
    sed -i '1i ---\nenglish_changed: true\n---\n' "$page"
  fi
done <<< "$pages"
find . -name '*.md' -exec sed -Ei 's/(\]\([^) ]*)\.zh-TW\.md/\1.md/g' {} +
popd > /dev/null

build() {
  python3 -m mkdocs build --strict "$@"
}
build --site-dir "$site"
build --config-file mkdocs.zh-TW.yml --site-dir "$site/zh-TW"

# These pages had other addresses until December 2026.
while read -r old new; do
  mkdir -p "$site/$old"
  printf '<!doctype html><meta charset="utf-8"><title>depositar AI</title><meta http-equiv="refresh" content="0; url=%s"><a href="%s">%s</a>\n' \
    "$new" "$new" "$new" > "$site/$old/index.html"
done << 'PAGES'
architecture.zh-TW ../zh-TW/architecture/
reading-the-code.zh-TW ../zh-TW/reading-the-code/
operations/daily.zh-TW ../../zh-TW/operations/
operations/office-entry https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md
zh-TW/operations/office-entry https://github.com/ThreeMonth03/depositarAI/blob/main/docs/development/OUR_SITE.md
PAGES
