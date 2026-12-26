"""Describe the current download without opening the database."""

import base64
import hashlib
import json
import stat
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from depositarai import site

FILE = Path("/download/catalog.sqlite.gz")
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


def _html(size: int, date: str, metadata: str):
    zh = escape(site.SITE.name["zh"])
    en = escape(site.SITE.name["en"])
    return f"""<!doctype html>
<html lang="zh-TW">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{zh} 資料集目錄 · {en} catalog</title>
<script type="application/ld+json">{metadata}</script>
</head>
<body>
<main>
<h1>{zh} 資料集目錄 · <span lang="en">{en} catalog</span></h1>
<p><a rel="item" href="/{FILE.name}">下載 · Download SQLite (gzip)</a>
({size:,} 位元組 / bytes · <time>{date}</time> UTC)</p>
<p><a href="/skills/ckan-catalog/SKILL.md">英文指南 · English guide</a>
 · <a href="/skills/ckan-catalog/catalog.py" download>
下載查詢程式 · Download the search program</a></p>
<p>這份資料集目錄整理了{zh}的公開資料集和檔案說明，
也收錄部分 CSV 欄名和 PDF 開頭。檔案裡沒有原始檔或資料值。</p>
<p lang="en">Cleaned descriptions of public datasets and files from {en},
plus selected CSV headers and PDF excerpts.
No original files or data values.</p>
<p>查詢不分大小寫或全半形。找到欄名就算符合。
找不到時，只有欄名完整才能確定不符合，否則結果不確定。
欄名可能缺漏、縮短或遮蔽。若多個欄名視為相同，
請你在合併前確認原始欄名。</p>
<p lang="en">Search ignores case and letter width. A saved name counts as
a match. A miss is uncertain unless the header is complete.
Names may be missing, shortened or masked. If names match in search,
check the original header before joining.</p>
<p>第 3 版記錄 <code>header_complete</code>
（1 完整、0 不完整、NULL 未知）。舊版檔案無法確認，
舊版程式無法讀取第 3 版。</p>
<p lang="en">Version 3 records <code>header_complete</code>
(1 complete, 0 incomplete, NULL unknown).
Older files leave it unknown. Older programs reject version 3.</p>
<p>解壓縮後，你可以用 SQLite 查詢。有多少個資料集列出 CSV 檔？</p>
<p lang="en">Unpack and query with SQLite.
How many datasets list a CSV file?</p>
<p><code>{QUERY}</code></p>
<p>例如，甲有兩個 CSV 檔，乙有一個。答案是 2 個資料集。</p>
<p lang="en">A lists two CSV files and B lists one.
The answer is 2 datasets.</p>
<p>你可以用 If-None-Match 送出上次下載的 ETag。
304 表示沒變，200 表示有新檔案。更新時可能暫時回傳 404。</p>
<p lang="en">Send the last download’s ETag in If-None-Match.
304 means unchanged, 200 means a new file.
Updates can briefly return 404.</p>
</main>
</body>
</html>"""


def catalog_page(origin: str):
    """Return the HTML and its CSP, or None while the file is missing."""
    try:
        info = FILE.stat(follow_symlinks=False)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    date = datetime.fromtimestamp(info.st_mtime, UTC).date().isoformat()
    metadata = _metadata(origin, info.st_size, date)
    digest = base64.b64encode(hashlib.sha256(metadata.encode()).digest())
    policy = (
        f"default-src 'self'; script-src 'sha256-{digest.decode()}'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
        "form-action 'none'"
    )
    return _html(info.st_size, date, metadata), policy
