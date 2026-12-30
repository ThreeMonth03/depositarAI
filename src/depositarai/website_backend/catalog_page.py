"""Describe the current download without opening the database."""

import base64
import gzip
import hashlib
import json
import os
import stat
import zlib
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from depositarai import site

FILE = Path("/download/catalog.sqlite.gz")
MISSING = """<p lang="zh-TW">更新時，下載可能會收到 404。
請保留現有的檔案，隔日再試。</p>
<p lang="en">The download can return 404 during an update.
Keep your copy and try again tomorrow.</p>"""
QUERY = (
    "SELECT count(DISTINCT dataset_id) FROM files "
    "WHERE canonical_format = 'CSV'"
)


def _metadata(origin: str, size: int, date: str):
    source = site.SITE
    data = {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": f"{source.name['en']} catalog metadata",
        "description": "Cleaned dataset and file descriptions, "
        "selected CSV headers and PDF excerpts.",
        "url": origin + "/catalog",
        "publisher": {"@type": "Organization", "name": source.title},
        "isBasedOn": source.address,
        "dateModified": date,
        "distribution": {
            "@type": "DataDownload",
            "contentUrl": origin + "/" + FILE.name,
            "encodingFormat": "application/gzip",
            "contentSize": f"{size} bytes",
        },
    }
    # A name could contain a closing script tag, even in a JSON string.
    return json.dumps(data, ensure_ascii=False).replace("<", r"\u003c")


def _preview(origin: str, title: str):
    url = escape(origin + "/catalog")
    image = ""
    # The built-in image has the site's name printed on it.
    if site.SITE == site.BUILT_IN:
        image = f"""
<meta property="og:image" content="{escape(origin)}/social-preview.png">
<meta property="og:image:alt" content="{escape(site.SITE.title)}">"""
    description = (
        "下載資料集與檔案說明 · "
        "Download dataset and file descriptions as SQLite (gzip)."
    )
    return f"""<link rel="canonical" href="{url}">
<meta property="og:url" content="{url}">
<meta property="og:type" content="website">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">{image}"""


def _html(origin: str, size: int, date: str, metadata: str):
    zh = escape(site.SITE.name["zh"])
    en = escape(site.SITE.name["en"])
    title = f"{zh} 資料集目錄 · {en} catalog"
    return f"""<!doctype html>
<html lang="zh-TW">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
{_preview(origin, title)}
<script type="application/ld+json">{metadata}</script>
</head>
<body>
<main>
<h1>{zh} 資料集目錄 · <span lang="en">{en} catalog</span></h1>
<p><a href="/">搜尋資料集 · Search datasets</a> ·
<a href="{escape(site.SITE.address)}" target="_blank"
rel="noopener noreferrer">原始資料集目錄 · Source catalog
<span aria-hidden="true">↗</span></a></p>
<p><a rel="item" href="/{FILE.name}">下載 · Download SQLite (gzip)</a>
({size:,} 位元組 / bytes · 檔案建立日期 / File built
<time>{date}</time> UTC)</p>
<p><a href="/skills/ckan-catalog/SKILL.md">英文指南 · English guide</a>
 · <a href="/skills/ckan-catalog/catalog.py" download>
下載查詢程式 · Download the search program</a></p>
<p>這份資料集目錄整理了{zh}的公開資料集和檔案說明，
也收錄部分 CSV 欄名和 PDF 開頭。檔案裡沒有原始檔或 CSV 資料列。</p>
<p lang="en">Cleaned descriptions of public datasets and files from {en},
plus selected CSV headers and PDF excerpts.
No original files or CSV rows.</p>
<p>查詢不分大小寫或全半形。找到欄名就算符合。
找不到時，只有欄名完整才能確定不符合，否則結果不確定。
欄名可能缺漏、縮短或遮蔽。若多個欄名視為相同，
請你在合併前確認原始欄名。</p>
<p lang="en">Search ignores case and letter width. A saved name counts as
a match. A miss is uncertain unless the header is complete.
Names may be missing, shortened or masked. If names match in search,
check the original header before joining.</p>
<p>第 2 版記錄 <code>header_complete</code>
（1 完整、0 不完整、NULL 未知）。</p>
<p lang="en">Version 2 records <code>header_complete</code>
(1 complete, 0 incomplete, NULL unknown).</p>
<p>解壓縮後，你可以用 SQLite 查詢。有多少個資料集的檔案標示為 CSV？</p>
<p lang="en">Unpack and query with SQLite.
How many datasets have a file marked as CSV?</p>
<p><code>{QUERY}</code></p>
<p>例如，甲有兩個 CSV 檔，乙有一個。答案是 2 個資料集。</p>
<p lang="en">A lists two CSV files and B lists one.
The answer is 2 datasets.</p>
<p>你可以用 If-None-Match 送出上次下載的 ETag。
304 表示沒變，200 表示有新檔案。</p>
<p lang="en">Send the last download’s ETag in If-None-Match.
304 means unchanged, 200 means a new file.</p>
<p>公開網站會計算每次下載請求，包含檢查檔案是否更新的請求。
每個 IP 位址每分鐘 2 次，一次可多送 2 次，同時只能下載 1 份。
網站同時只提供少量下載，額滿時請稍後再試。</p>
<p lang="en">On the public site, even a check for updates counts.
Each IP address gets 2 requests per minute, with 2 extra at once.
You can download 1 at a time per IP. The site allows only a few
downloads at a time. If it is full, try again later.</p>
{MISSING}
</main>
</body>
</html>"""


def catalog_page(origin: str):
    """Return the HTML and its CSP, or None while the file is missing."""
    try:
        fd = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode):
                return None
            with gzip.GzipFile(fileobj=source) as archive:
                archive.read(1)
                timestamp = archive.mtime
    except (OSError, EOFError, zlib.error):
        return None
    if not timestamp:
        return None
    date = datetime.fromtimestamp(timestamp, UTC).date().isoformat()
    metadata = _metadata(origin, info.st_size, date)
    digest = base64.b64encode(hashlib.sha256(metadata.encode()).digest())
    policy = (
        f"default-src 'self'; script-src 'sha256-{digest.decode()}'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'none'"
    )
    return _html(origin, info.st_size, date, metadata), policy
