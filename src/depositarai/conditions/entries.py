"""Name the entries of a description, and write the value of each.

The search API and the website use these words. Keep the imports few, because
the image of the website has only a part of the modules.
"""

from typing import Literal, NamedTuple

from depositarai.catalog.choices import Text

LAST_UPDATED = Text("最後更新", "Last updated")
ENTRY_NAMES = {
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
State = Literal["stated", "read", "missing", "unreadable"]


class Item(NamedTuple):
    state: State
    words: Text = Text("", "")
    # Where this site found it.
    source: Literal["", "title", "text", "files", "coordinates"] = ""

    def value(self, key: str):
        """Say where this site found a value, or why there is none."""
        if self.state == "read":
            source = _FOUND[self.source]
            if key == "time":
                # Two readers could confirm only 2 and 11 of 45 such years.
                source = Text(
                    f"{source.zh}，可能為計畫年份",
                    f"{source.en}, possibly the period of the project",
                )
            return Text(
                f"{self.words.zh}（{source.zh}）",
                f"{self.words.en} ({source.en})",
            )
        if self.words.zh or self.state == "stated":
            return self.words
        if self.state == "unreadable":
            return Text("內容無法讀取", "Can't be read")
        return Text("未填寫", "Not given")
