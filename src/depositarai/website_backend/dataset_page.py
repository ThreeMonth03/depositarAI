"""Show how complete the description of a dataset is, without JavaScript."""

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
    (Text("找得到", "To find it"), ("notes", "tags", "time", "place")),
    (
        Text("看得懂", "To understand it"),
        ("language", "data_type", "process"),
    ),
    (Text("能使用", "To use it"), ("licence", "formats", "publisher")),
)
# The name of an entry, and what happens without it.
_ITEMS = {
    "notes": (
        Text("描述", "Description"),
        Text(
            "讀的人只能從標題猜內容。",
            "Readers can only guess from the title.",
        ),
    ),
    "tags": (
        Text("關鍵字", "Keywords"),
        Text(
            "用別的說法搜尋時，比較不容易找到。",
            "A search in other words finds the dataset less easily.",
        ),
    ),
    "time": (
        Text("時間", "Period"),
        Text(
            "別人不知道資料記錄的是哪段時間，用年份篩選時也無法確認。",
            "Readers can't tell which years the data is about, and neither "
            "can a search for certain years.",
        ),
    ),
    "place": (
        Text("地區", "Place"),
        Text(
            "別人不知道資料記錄的是哪個地方，用地區篩選時也無法確認。",
            "Readers can't tell which place the data is about, and neither "
            "can a search for a certain place.",
        ),
    ),
    "language": (
        Text("語言", "Language"),
        Text(
            "用語言篩選時，無法確認這份資料是否符合。",
            "A search for one language can't tell whether the data fits.",
        ),
    ),
    "data_type": (
        Text("資料類型", "Data type"),
        Text(
            "分不出是表格、文件還是影像。",
            "It could be a table, a document or an image.",
        ),
    ),
    "process": (
        Text("製作過程", "Method"),
        Text(
            "別人無法判斷資料怎麼來、能不能信任。",
            "Readers can't tell how the data was made or whether to trust it.",
        ),
    ),
    "licence": (
        Text("授權", "Licence"),
        Text(
            "別人不知道能不能使用這份資料。",
            "Readers can't tell whether they may use the data.",
        ),
    ),
    "formats": (
        Text("檔案格式", "File format"),
        Text(
            "別人不知道要用什麼軟體打開。",
            "Readers can't tell which program opens the files.",
        ),
    ),
    "publisher": (
        Text("發布單位", "Publisher"),
        Text("有問題時不知道該問誰。", "No contact for questions."),
    ),
}
_FOUND = {
    "title": Text("本站從標題讀到：", "Found in the title: "),
    "text": Text(
        "本站從這筆資料的文字讀到：", "Found in the text of the record: "
    ),
    "files": Text("本站從檔案讀到：", "Found in the files: "),
    "coordinates": Text("檔案裡有座標：", "The files have coordinates: "),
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
    "stated": Text("已填", "Given"),
    "read": Text("本站讀到", "Found by this site"),
    "missing": Text("沒有", "Missing"),
    "unreadable": Text("沒有", "Missing"),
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
<a class="text-action" href="/?lang={lang}">
{self.say("搜尋資料集", "Search datasets")}</a>
<a class="text-action" href="{self.path}?lang={other}" hreflang="{other}">
{self.say("English", "中文")}</a>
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
            "請確認網址是否完整。最近才公開的資料集，可能要隔天才會出現。",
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
        publisher = check.publisher or self.say(
            "未註明發布單位", "No publisher given"
        )
        updated = self.say("最後更新", "Last updated")
        source = self.say(f"在 {self.site} 開啟", f"Open on {self.site}")
        size = ' class="long"' if len(title) > _LONG_TITLE else ""
        return self.html(
            f"{title} · {kind}",
            f"""<p class="kind">{kind}</p>
<h1{size}>{escape(title)}</h1>
<p class="meta">{escape(publisher)}<br>
{updated} {escape(check.modified)}{_NO_BREAK}·
{_outside(check.url, source)}</p>
{self._score(check)}
{"".join(self._group(check, *group) for group in _GROUPS)}
<section><h2>{self.say("檔案裡有什麼", "What the files contain")}</h2>
{self._files(check)}</section>
{self._first(check)}""",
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
                "已填 {} 項",
                "{} given",
            ),
            (
                states.count("read"),
                "本站讀到 {} 項（各算半分）",
                "{} found by this site (half a point each)",
            ),
            (len(check.missing), "還缺 {} 項", "{} missing"),
        )
        legend = self.say("，", ", ").join(
            # A line can end between two counts, but not within one.
            self.say(zh, en).format(count).replace(" ", _NO_BREAK)
            for count, zh, en in counts
            if count
        ) + self.say("。", ".")
        note = self.say(
            "分數只看說明寫得多完整，不代表資料的品質。"
            "所有資料集都用同一套公開規則，發布者不參與評分。",
            "The score is about the description, not the quality of the data. "
            "All datasets are checked by the same public rules. Publishers "
            "have no say in the score.",
        )
        if any(item.found for item in items.values()):
            note += self.say(
                "AI 找到的句子不計分，AI 也可能看錯。",
                " Sentences that AI found don't count towards the score, and "
                "AI can be wrong.",
            )
        address = _RULES.format(self.say("zh-TW/", ""))
        rules = self.say(
            f"評分規則（第{_NO_BREAK}{check.rules}{_NO_BREAK}版）",
            f"Scoring rules (version{_NO_BREAK}{check.rules})",
        )
        return f"""<section class="score">
<p class="number"><strong>{check.score:g}</strong> / 10</p>
<div><div class="strip" aria-hidden="true">{strip}</div>
<p>{legend}</p></div>
<p class="note">{note} {_outside(address, rules)}</p>
</section>"""

    def _first(self, check: DatasetCheck):
        if not check.missing:
            return ""
        key = check.missing[0]
        name = self.of(_ITEMS[key][0])
        title = self.say(f"先補「{name}」", f"Add “{name}” first")
        if key == "formats" and not check.file_count:
            title = self.say("先加上檔案", "Add a file first")
        why = self._value(key, check.items[key], first=True)
        after = f"{check.score + 1:g}"
        gain = self.say(
            f"補上後至少{_NO_BREAK}{after}{_NO_BREAK}分。",
            f" With it, the score is at least {after}.",
        )
        who = self.say(
            f"資料集由發布者在 {self.site} 修改，本站不會更動。",
            f" The publisher changes it on {self.site}. This site never "
            "changes a dataset.",
        )
        heading = self.say("給發布者", "For the publisher")
        return f"""<section class="first"><h2>{heading}{self.say("：", ": ")}{
            title
        }</h2>
<p>{escape(why)}{gain}{escape(who)}</p></section>"""

    def _group(
        self, check: DatasetCheck, name: Text, keys: tuple[CheckedEntry, ...]
    ):
        rows = []
        for key in keys:
            item = check.items[key]
            state = self.of(_STATES[item.state])
            value = self._value(key, item) + self._sentence(item.found)
            rows.append(
                f"""<li class="{item.state}">
<span class="mark" role="img" aria-label="{state}"></span>
<b>{self.of(_ITEMS[key][0])}</b>
<span class="value">{escape(value)}</span></li>"""
            )
        return f"""<section class="group"><h2>{self.of(name)}</h2>
<ul class="items">{"".join(rows)}</ul></section>"""

    def _value(self, key: str, item: CheckedItem, first: bool = False):
        words = self.say(item.words.zh, item.words.en)
        if item.state == "read":
            end = self.say(
                "。發布者還沒確認。", ". The publisher hasn't confirmed it."
            )
            if key == "time":
                # Two readers could confirm only 2 and 11 of 45 such years.
                end = self.say(
                    "。這可能是計畫的年份，不一定是資料記錄的時間。",
                    ". This may be the year of the project, and not the "
                    "time that the data covers.",
                )
            return self.of(_FOUND[item.source]) + words + end
        if words or item.state == "stated":
            # Beside the date of the last update, "time" alone is not clear.
            covers = self.say("資料期間：", "Period of the data: ")
            return covers + words if words and key == "time" else words
        start = self.say("沒有填。", "Not given. ")
        if item.state == "unreadable":
            start = self.say(
                "填寫的內容無法讀取。", "The entry can't be read. "
            )
        elif key == "notes":
            start = self.say(
                "沒有填，或只重複標題。", "None, or only the title. "
            )
        if item.found and not first:
            return start.strip()
        return ("" if first else start) + self.of(_ITEMS[key][1])

    def _sentence(self, found: FoundFact | None):
        """Quote the passage that states a missing entry elsewhere."""
        if not found:
            return ""
        file = self.say("未命名檔案", "an unnamed file")
        if name := found.file:
            file = self.say(f"檔案「{name}」", f"the file “{name}”")
        place = self.of(_PLACES[found.place]).replace("{file}", file)
        return self.say(
            f"AI 在{place}裡找到：「{found.quote}」",
            f" AI found this in {place}: “{found.quote}”",
        )

    def _files(self, check: DatasetCheck):
        if not check.file_count:
            words = self._value("formats", check.items["formats"])
            return f"<p>{escape(words)}</p>"
        rest = check.file_count - sum(len(t.files) for t in check.tables)
        lead = self.say(
            "程式從 CSV 檔讀到的欄位名稱。",
            "Column names that a program read from the CSV files.",
        )
        tables = "".join(map(self._table, check.tables))
        text = f'<p class="note">{lead}</p>{tables}' if tables else ""
        if rest:
            other = self.say("另外 ", "other ") if tables else ""
            files = "file" if rest == 1 else "files"
            line = self.say(
                f"{other}{rest} 個檔案，目前沒有讀出欄位。",
                f"No columns read from {rest} {other}{files} so far.",
            )
            text += f'<p class="rest">{line}</p>'
        return text

    def _table(self, table: FileColumns):
        unnamed = self.say("未命名檔案", "Unnamed file")
        names = self.say("、", ", ").join(n or unnamed for n in table.files)
        columns = [*table.columns]
        if table.count != len(columns):
            columns.append("…")
        row = escape(self.say("、", ", ").join(columns))
        return f"""<div class="file"><h3>{escape(names)}</h3>
{self._header(table)}<p>{row}</p></div>"""

    def _header(self, table: FileColumns):
        if not table.named:
            text = self.say(
                "看起來沒有欄位名稱，這一列像是資料：",
                "This row looks like data, so the columns seem to have no "
                "names:",
            )
            return f'<p class="warning">{text}</p>'
        if table.count is None:
            text = self.say("前幾個欄位", "The first columns")
        else:
            columns = "column" if table.count == 1 else "columns"
            text = self.say(
                f"{table.count} 個欄位", f"{table.count} {columns}"
            )
        if len(table.files) > 1:
            text += self.say(
                "，這些檔案都一樣", ", the same in all these files"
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
