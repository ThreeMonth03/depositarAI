# Website interaction design

See [website branding](SEARCH_WEBSITE_BRANDING.md) for assets and
[the API](guide/reference/api.md#what-the-browser-uses) for the HTTP contract.

## Current interface

- The home page centers on a natural-language search box and suggests four
  topics: river water quality, climate change, land use, and typhoon tracks.
  The public entry verifies the browser to establish a visitor identity.
- In the top right of the home and results pages, the header shows
  “探索 depositar” (Explore depositar), “使用說明” (Help), and “新搜尋” (New search),
  in that order. Help opens `/help` within the app and covers questions and
  results, filters and formats, and search limits. Returning to search restores
  the conversation, draft input, and scroll position.
- “複製連結” (Copy link) below the first question copies `/#q=<question>`. Browsers
  don't send the part behind the `#`, so the question gets into no log. The page puts it
  into the box, at most 512 characters, removes it from the address, and never starts the
  search by itself. If the browser check comes first, the text waits in the tab's session
  storage. The link has no follow-ups and no filters. A question that brings the
  help lines has no such button. The code is in
  [`link.ts`](../web/src/search/link.ts).
- `/privacy` covers stored data, retention, and access. Both pages use
  `TabbedPage` in `web/src/tabbed-page.tsx`. They show one group of sections at
  a time, and each section has its own address.
- By default, search loads up to 10 results. The latest turn shows
  “載入更多結果” (Load more results) at the bottom when it returns 10 results and
  none fall below the relevance threshold. The button also appears when
  relevance was unevaluated and all 10 slots were filled. Loading more reruns
  the search with the applied conditions, displays up to 20 results, and
  counts toward the search quota. Without the button, the latest list ends
  with “清單到這裡結束。” (That’s the end of the list.). The page leaves this
  sentence out if the list may be incomplete: after plain results or a search
  by keyword only, and after a follow-up that failed or was stopped.
- Each card shows the title, original description, provider, formats, and
  dataset link. Readers can expand long descriptions and collapse results
  from earlier turns. The full results stay in page memory. The title names its
  language for screen readers in two cases: a title in Latin letters whose
  dataset is only in English, and a title in Chinese characters, with or without
  Latin letters, whose dataset is in Chinese, or in Chinese and English.
- Indexed CSV columns and PDF excerpts include links to the source files.
  Each dataset still has one card. CSV columns use a native expandable
  section and PDFs show an excerpt. Both are presented as source material.
- The line below the title also names the licence and the number of files, as in
  “CC BY · 3 個檔案”. “沒有標示授權” (No licence listed) looks the same, because
  it is a fact and not a warning. A licence that has no name here stands in the
  publisher's words after “授權：” (Licence:), at most 60 characters.
- When conditions apply, the page groups cards under “符合條件” (Matches
  conditions) and “條件待確認” (Conditions unconfirmed). Each group shows its
  count and preserves the result order. Unconfirmed cards name the condition
  and the information needed to verify it. If no results are confirmed
  matches, the page says so above the list.
- Applied condition chips and notices appear above the list. Readers can
  expand “關於這次結果” (About these results) when a turn has a specific
  explanation. The latest turn's toolbar exports results in CSV or JSON.
- While a search runs, the page shows the actual elapsed seconds and a
  skeleton layout.
- The completion message reflects the number of cards. Card previews use the
  original descriptions. When an AI overview is available, its citation
  numbers link to the corresponding cards.

Search results and the AI overview arrive in separate JSON responses.
