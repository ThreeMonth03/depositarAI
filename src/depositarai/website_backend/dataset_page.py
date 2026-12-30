"""Show how complete the description of a dataset is, without JavaScript."""

import re
from html import escape
from typing import ClassVar
from urllib.parse import quote

from django.http import HttpResponse
from rest_framework.request import Request

from depositarai.api.conversation.wire.types import (
    CheckedEntry,
    CheckedItem,
    DatasetCheck,
    FileColumns,
    FoundFact,
)
from depositarai.api.shared.admission import Busy, ConcurrencyLimit
from depositarai.catalog.choices import Text
from depositarai.ckan_ids import CKAN_UUID
from depositarai.http_server.responses import retry_headers
from depositarai.http_server.views import APIView
from depositarai.site import BUILT_IN, SITE

from .origin import DATASET_FOLDER
from .upstream import Upstream, UpstreamError

# The API has 16 connections, and the searches need them more.
PAGES = 4
_LONG_TITLE = 60
_NO_BREAK = "\u00a0"
_RULES = (
    "https://www.threemonth03.com/depositarAI/{}using-search/"
    "#see-how-complete-a-description-is"
)
_GROUPS: tuple[tuple[Text, tuple[CheckedEntry, ...]], ...] = (
    (
        Text("主題與範圍", "Subject and coverage"),
        ("notes", "tags", "time", "place"),
    ),
    (
        Text("內容與來源", "Content and source"),
        ("language", "data_type", "process", "publisher"),
    ),
    (Text("授權與格式", "Licence and format"), ("licence", "formats")),
)
_NAMES = {
    "notes": Text("描述", "Description"),
    "tags": Text("關鍵字", "Keywords"),
    "time": Text("資料期間", "Period"),
    "place": Text("地區", "Place"),
    "language": Text("語言", "Language"),
    "data_type": Text("資料類型", "Data type"),
    "process": Text("製作過程", "Method"),
    "publisher": Text("發布單位或作者", "Organization or author"),
    "licence": Text("授權", "Licence"),
    "formats": Text("檔案格式", "File format"),
}
_FOUND = {
    "title": Text("由標題判讀", "read from the title"),
    "text": Text("由資料集文字判讀", "read from the text of the record"),
    "files": Text("由檔案判讀", "read from the files"),
    "coordinates": Text("檔案中的座標", "coordinates in the files"),
}
# Where AI found a sentence about a missing entry.
_PLACES = {
    "title": Text("標題", "the title"),
    "notes": Text("描述", "the description"),
    "remarks": Text("備註", "the remarks"),
    "process": Text("製作過程", "the method"),
    "keywords": Text("關鍵字", "the keywords"),
    "file_name": Text("檔名", "a file name"),
    "file_description": Text("{file}的說明", "the description of {file}"),
    "file_text": Text("{file}", "{file}"),
}
_STATES = {
    "stated": Text("已填寫", "Given"),
    "read": Text("本站判讀", "Found by this site"),
    "missing": Text("缺少", "Missing"),
    "unreadable": Text("缺少", "Missing"),
}


def _outside(address: str, text: str):
    """Link to another site. It opens in a new tab, and the arrow says so."""
    arrow = f'{_NO_BREAK}<span aria-hidden="true">↗</span>'
    return (
        f'<a href="{escape(address)}" target="_blank" '
        f'rel="noopener noreferrer">{escape(text)}{arrow}</a>'
    )


class _Page:
    """Write the page in one language. Only ``escape`` lets in other text."""

    def __init__(self, language: str, path: str):
        self.language, self.path = language, quote(path)
        self.site = self.of(Text(**SITE.name))

    def of(self, text: Text):
        return text.zh if self.language == "zh-TW" else text.en

    def say(self, zh: str, en: str):
        return self.of(Text(zh, en))

    def html(self, title: str, main: str):
        """Put the header and the footer of the site around the content."""
        lang = self.language
        other = self.say("en", "zh-TW")
        brand, home = "", self.say("首頁", "home")
        name = escape(SITE.title)
        # A site with a name of its own can have its own logo, too.
        if SITE == BUILT_IN:
            brand = '<i class="site-symbol"></i>'
            name = 'depositar <span class="brand-accent">AI</span>'
        return f"""<!doctype html>
<html lang="{self.say("zh-Hant-TW", "en")}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{escape(title)}</title>
<link rel="stylesheet" href="/assets/dataset-page.css">
</head>
<body><div class="app-shell">
<header class="site-header">
<a class="brand-mark wordmark" href="/?lang={lang}"
 aria-label="{escape(SITE.title)} {home}">{brand}
<span class="latin-wordmark">{name}</span></a>
<nav class="header-actions">
<a class="pill" href="/?lang={lang}">
{self.say("搜尋資料集", "Search datasets")}</a>
<a class="pill" href="{self.path}?lang={other}" hreflang="{other}"
 lang="{self.say("en", "zh-Hant-TW")}">{self.say("English", "中文")}</a>
</nav>
</header>
<main>
{main}
</main>
<footer class="site-footer">
<a href="/help?lang={lang}">{self.say("使用說明", "Help")}</a>
<span aria-hidden="true">·</span>
<a href="/privacy?lang={lang}">
{self.say("資料與隱私", "Data and privacy")}</a>
<span aria-hidden="true">·</span>
{_outside(SITE.address, f"{self.say('探索', 'Explore')} {self.site}")}
</footer>
</div></body>
</html>""".encode()

    def missing(self):
        title = self.say("找不到這個資料集", "Dataset not found")
        text = self.say(
            "請確認網址是否完整。新公開的資料集可能於隔日才會列入。",
            "Check that the address is complete. A new dataset can take a day "
            "to appear here.",
        )
        return self.html(title, f"<h1>{title}</h1><p>{text}</p>")

    def unavailable(self):
        title = self.say("暫時無法顯示", "Not available right now")
        text = self.say("請稍後再試。", "Please try again later.")
        return self.html(title, f"<h1>{title}</h1><p>{text}</p>")

    def check(self, check: DatasetCheck):
        kind = self.say("完整度說明", "Description check")
        title = check.title or self.say("未命名資料集", "Untitled dataset")
        updated = ""
        if check.modified:
            updated = self.say("最後更新", "Last updated")
            updated += f" {escape(check.modified)}{_NO_BREAK}·\n"
        source = self.say(f"在 {self.site} 開啟", f"Open on {self.site}")
        size = ' class="long"' if len(title) > _LONG_TITLE else ""
        return self.html(
            f"{title} · {kind}",
            f"""<p class="kind">{kind}</p>
<h1{size}>{escape(title)}</h1>
<p class="meta">{updated}{_outside(check.url, source)}</p>
{self._score(check)}
{"".join(self._group(check, *group) for group in _GROUPS)}
{self._files(check)}""",
        )

    def _score(self, check: DatasetCheck):
        items = check.items
        strip = "".join(
            f'<i class="{items[key].state}"></i>'
            for _, keys in _GROUPS
            for key in keys
        )
        states = [item.state for item in items.values()]
        counts = (
            (
                states.count("stated"),
                "已填寫 {} 項",
                "{} given",
            ),
            (len(check.missing), "缺少 {} 項", "{} missing"),
            (
                states.count("read"),
                "本站判讀 {} 項（發布者未確認，各計 0.5 分）",
                "{} found by this site (unconfirmed, half a point each)",
            ),
        )
        legend = self.say("，", ", ").join(
            # A line can end between two words, but not beside a number.
            re.sub(
                r"(?<=\d) | (?=\d)", _NO_BREAK, self.say(zh, en).format(count)
            )
            for count, zh, en in counts
            if count
        ) + self.say("。", ".")
        if any(item.found for item in items.values()):
            legend += "<br>" + self.say(
                "AI 找到的句子不計分，且可能有誤。",
                "Sentences that AI found don't count towards the score, and "
                "AI can be wrong.",
            )
        note = self.say(
            "分數只反映說明的完整程度，不代表資料的品質。",
            "The score is about the description, not the quality of the data.",
        )
        address = _RULES.format(self.say("zh-TW/", ""))
        rules = self.say(
            f"評分規則第{_NO_BREAK}{check.rules}{_NO_BREAK}版",
            f"Scoring rules, version{_NO_BREAK}{check.rules}",
        )
        return f"""<section class="score">
<p class="number"><strong>{check.score:g}</strong> / 10</p>
<div><div class="strip" aria-hidden="true">{strip}</div>
<p>{legend}</p></div>
<p class="note">{note} {_outside(address, rules)}</p>
</section>"""

    def _group(
        self, check: DatasetCheck, name: Text, keys: tuple[CheckedEntry, ...]
    ):
        rows = []
        for key in keys:
            item = check.items[key]
            state = self.of(_STATES[item.state])
            value = escape(self._value(key, item))
            if item.found:
                value += "<br>\n" + escape(self._sentence(item.found))
            rows.append(
                f"""<li class="{item.state}">
<span class="mark" role="img" aria-label="{state}"></span>
<b>{self.of(_NAMES[key])}</b>
<span class="value">{value}</span></li>"""
            )
        return f"""<section class="group"><h2>{self.of(name)}</h2>
<ul class="items" role="list">{"".join(rows)}</ul></section>"""

    def _value(self, key: str, item: CheckedItem):
        words = self.say(item.words.zh, item.words.en)
        if item.state == "read":
            source = self.of(_FOUND[item.source])
            if key == "time":
                # Two readers could confirm only 2 and 11 of 45 such years.
                source += self.say(
                    "，可能為計畫年份", ", possibly the period of the project"
                )
            return self.say(f"{words}（{source}）", f"{words} ({source})")
        if words or item.state == "stated":
            return words
        if item.state == "unreadable":
            return self.say("內容無法讀取", "Can't be read")
        return self.say("未填寫", "Not given")

    def _sentence(self, found: FoundFact):
        """Quote the passage that states a missing entry elsewhere."""
        file = self.say("未命名檔案", "an unnamed file")
        if name := found.file:
            file = self.say(f"檔案「{name}」", f"the file “{name}”")
        place = self.of(_PLACES[found.place]).replace("{file}", file)
        return self.say(
            f"AI 於{place}中找到：「{found.quote}」",
            f"AI found this in {place}: “{found.quote}”",
        )

    def _files(self, check: DatasetCheck):
        if not check.tables:
            return ""
        title = self.say("檔案欄位", "Columns of the files")
        tables = "".join(map(self._table, check.tables))
        return f"<section><h2>{title}</h2>{tables}</section>"

    def _table(self, table: FileColumns):
        unnamed = self.say("未命名檔案", "Unnamed file")
        names = self.say("、", ", ").join(n or unnamed for n in table.files)
        columns = [*table.columns]
        if table.count is not None and table.count != len(columns):
            columns.append("…")
        row = escape(self.say("、", ", ").join(columns))
        return f"""<div class="file"><h3>{escape(names)}</h3>
{self._header(table)}<p>{row}</p></div>"""

    def _header(self, table: FileColumns):
        if not table.named:
            text = self.say(
                "此列疑似為資料，欄位可能沒有名稱：",
                "This row looks like data, so the columns may have no names:",
            )
            return f'<p class="warning">{text}</p>'
        if table.count is not None:
            return ""
        shown = len(table.columns)
        names = "name" if shown == 1 else "names"
        text = self.say(
            f"顯示 {shown} 個欄名", f"{shown} column {names} shown"
        )
        return f"<p>{text}</p>"


def _language(request: Request):
    """Take the language of the link, or else the first of the browser."""
    asked = request.query_params.get("lang")
    if asked in {"en", "zh-TW"}:
        return asked
    first = request.headers.get("Accept-Language", "").split(",")[0].strip()
    return "zh-TW" if first.lower().startswith("zh") else "en"


def dataset_view(upstream: Upstream):
    slots = ConcurrencyLimit(PAGES)

    class DatasetView(APIView):
        http_method_names: ClassVar[list[str]] = ["get", "head"]

        async def get(self, request: Request):
            path = request.scope["path"]
            identifier = path.removeprefix(DATASET_FOLDER).lower()
            page = _Page(_language(request), path)
            check = None
            try:
                if CKAN_UUID.fullmatch(identifier):
                    async with slots.claim():
                        check = await upstream.dataset(identifier)
            except (Busy, UpstreamError):
                return HttpResponse(
                    page.unavailable(), status=503, headers=retry_headers(503)
                )
            if check is None:
                return HttpResponse(page.missing(), status=404)
            return HttpResponse(page.check(check))

        async def head(self, request: Request):
            return await self.get(request)

    return DatasetView
