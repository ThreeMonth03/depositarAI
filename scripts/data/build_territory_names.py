"""Write the names of the territories in three languages into the package.

Run it from the repository root, with Debian's iso-codes installed:

uv run --no-project --with Babel==2.19.0 scripts/data/build_territory_names.py
"""

import argparse
import importlib
import json
from pathlib import Path
from unicodedata import east_asian_width

TARGET = Path("src/depositarai/words")
CODES = Path("/usr/share/iso-codes/json/iso_3166-1.json")
START = "# ISO 3166-1 labels\n"
END = "# Alternate spellings, cities, and continents\n"


def width(text):
    return sum(2 if east_asian_width(c) in "FW" else 1 for c in text)


def wrapped(names):
    rows = [""]
    for name in names:
        if width(rows[-1]) + width(name) + 1 > 79:
            rows.append("")
        rows[-1] = f"{rows[-1]}|{name}" if rows[-1] else name
    return "\n".join(rows)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    babel = importlib.import_module("babel")
    entries = json.loads(CODES.read_text())["3166-1"]
    codes = sorted(row["alpha_2"] for row in entries)
    for folder, locales in (("en", ("en",)), ("zh-TW", ("zh_TW", "zh_CN"))):
        labels = [babel.Locale.parse(loc).territories for loc in locales]
        names = dict.fromkeys(t[c] for c in codes if c != "TW" for t in labels)
        path = TARGET / folder / "territories.txt"
        head, start, tail = path.read_text(encoding="utf-8").partition(START)
        end = tail[tail.index(END) :]
        path.write_text(
            head + start + wrapped(names) + "\n" + end, encoding="utf-8"
        )


if __name__ == "__main__":
    main()
