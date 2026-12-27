"""Exercise the offline import with invented records."""

import csv
import subprocess
import sys
from pathlib import Path


def test_build_feature_names(tmp_path: Path):
    source = tmp_path / "wd2.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["item", "zh", "zhalias", "en", "enalias", "classes", "links"]
        )
        for number, (zh, en, alias, links) in enumerate(
            [
                ("青溪", "Blue River", "", 1),
                ("青溪", "Blue River", "Blue Xi|Sky River", 7),
                ("白溪", "White River", "", 8),
                ("白溪", "Other River", "", 1),
                ("長溪", "Long River", "", 6),
                ("東溪", "Long River", "", 1),
                ("小溪", "Small River", "Sky Xi", 1),
                ("新溪", "New River", "", 4),
                ("雙溪", "Twin River", "", 5),
                ("东溪", "Great River", "", 4),
                ("海溪", "Sea River", "Green River", 5),
                ("南溪", "South River", "Green River", 5),
            ],
            start=1,
        ):
            writer.writerow([f"Q{number}", zh, "", en, alias, "Q4022", links])
    (tmp_path / "names.csv").write_text(
        "PlaceName,CommonPhonetic,ChinesePhonetic,Suggestion,Type\n"
        "青溪,Blue Creek,Qing River,Qing River,自然地理實體\n"
        "新溪,,,New River,行政區域\n"
        "雙溪區,,,Twin District,行政區域\n"
        "南溪,,,Fake River,聚落\n",
        encoding="utf-8",
    )
    output = tmp_path / "features.tsv"
    subprocess.run(
        [
            sys.executable,
            "-I",
            "scripts/data/build_feature_names.py",
            tmp_path,
            output,
        ],
        check=True,
        timeout=30,
    )
    rows = output.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 3
    assert [row.split("\t")[2:4] for row in rows] == [
        ["南溪", "South River"],
        ["海溪", "Sea River"],
        ["青溪", "Qing River"],
    ]
    assert rows[-1].startswith("Q2\triver\t青溪\tQing River\t\tBlue Creek|")
    assert "Blue River" in rows[-1]
    assert "Qing Xi" in rows[-1]
    assert "Qingxi" not in rows[-1]
    assert "Green" not in "\n".join(rows)
    assert "Sky" not in "\n".join(rows)
