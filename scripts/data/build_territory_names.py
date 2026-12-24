"""Write the names of the territories in three languages into the package.

Run it from the repository root, with Debian's iso-codes installed:

uv run --no-project --with Babel==2.19.0 scripts/data/build_territory_names.py
"""

import argparse
import importlib
import json
from pathlib import Path
from unicodedata import east_asian_width

TARGET = Path("src/depositarai/api/conversation/places/territory_names.py")
CODES = Path("/usr/share/iso-codes/json/iso_3166-1.json")
QUOTES = '"' * 3
START = f"TERRITORY_NAMES = {QUOTES}\\\n"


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
    labels = [
        babel.Locale.parse(loc).territories for loc in ("en", "zh_TW", "zh_CN")
    ]
    names = dict.fromkeys(t[c] for c in codes if c != "TW" for t in labels)
    head, start, tail = TARGET.read_text(encoding="utf-8").partition(START)
    end = tail[tail.index(f"\n{QUOTES}") :]
    TARGET.write_text(head + start + wrapped(names) + end, encoding="utf-8")


if __name__ == "__main__":
    main()
