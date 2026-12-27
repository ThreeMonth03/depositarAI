"""Give the translation the names of rivers, lakes and islands."""

import re
import string
from functools import lru_cache
from pathlib import Path

_TABLE = Path(__file__).parents[3] / "catalog/region_data/features.tsv"
# Each character keeps its position, so that a match fits the original text.
_FOLD = str.maketrans(
    string.ascii_uppercase + "’台溼", string.ascii_lowercase + "'臺濕"
)
# A longer name can begin with a shorter one: Turtle Island Creek, 大甲溪山.
_ENGLISH_END = (
    r"(?![\w]|[’'-]\w|[ -](?:river|creek|stream|xi|lake|pond|"
    r"reservoir|islands?|islet|bay|wetlands?|peninsula|plain|"
    r"mountains?|range|national park)\b)"
)
_CHINESE_END = r"(?!溪|河|川|湖|潭|水庫|島|嶼|灣|山|國家公園)"


@lru_cache(maxsize=2)
def _names(to_chinese: bool):
    """Map every spelling in one language to the name in the other."""
    names: dict[str, str] = {}
    for line in _TABLE.read_text(encoding="utf-8").splitlines():
        _, _, zh, en, zh_aliases, en_aliases = line.split("\t")
        name, spellings = (
            (zh, [en, *en_aliases.split("|")])
            if to_chinese
            else (en, [zh, *zh_aliases.split("|")])
        )
        names.update((s.translate(_FOLD), name) for s in spellings if s)
    # The longest name wins at each position.
    options = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    return names, re.compile(
        rf"(?<!\w)(?:{options}){_ENGLISH_END}"
        if to_chinese
        else rf"(?:{options}){_CHINESE_END}"
    )


def feature_names(topic: str, to_chinese: bool) -> dict[str, str]:
    """Return each known name in a topic with its name after translation."""
    names, pattern = _names(to_chinese)
    return {
        topic[hit.start() : hit.end()]: names[hit[0]]
        for hit in pattern.finditer(topic.translate(_FOLD))
    }
