"""Read questions with the words of one folder: read_words.py FOLDER QUESTIONS.

QUESTIONS is a JSON list of pairs, a reader below and what it reads. The
readers compile their patterns at import, so each folder needs a process.
"""

import json
import sys
from pathlib import Path

from depositarai.catalog import names

CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}


def main(folder: str, questions: str):
    names.WORDS = Path(folder)
    from depositarai.api.conversation import cues, format_wording
    from depositarai.api.conversation.dates import calendar_eras
    from depositarai.api.conversation.execute import ranking_text
    from depositarai.api.conversation.turn.mentions import read_mentions

    readers = {
        "mentions": lambda text: [
            (m.field, m.values, m.cue) for m in read_mentions(text, CLOCK)
        ],
        "period": lambda text: read_mentions(text, year="2020")[0].values,
        "rank": cues.stated_rank,
        "contents": cues.asks_file_contents,
        "series": lambda text: calendar_eras.series_title_period(text, None),
        "programs": format_wording.omitted_file_formats,
        "area": ranking_text.area_names,
    }
    print(json.dumps([readers[name](x) for name, x in json.loads(questions)]))


if __name__ == "__main__":
    main(*sys.argv[1:])
