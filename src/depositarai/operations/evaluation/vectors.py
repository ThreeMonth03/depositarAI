"""Compare the vectors of two images of the embedding.

PYTHONPATH=src python -m depositarai.operations.evaluation.vectors \
    record --address URL --image-digest sha256:DIGEST old.json
PYTHONPATH=src python -m depositarai.operations.evaluation.vectors \
    compare old.json new.json result.json

The texts are invented. Each one is asked alone and with others: questions
as the search asks them, and documents in the parts and groups of the nightly
refresh. compare removes an earlier result first, and writes a new one, which
the release reads, only if all numbers agree.
"""

import argparse
import math
import os
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from itertools import batched
from pathlib import Path
from typing import Any

from pydantic import Field

from depositarai import private_io
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog import embedding
from depositarai.catalog.query import MAX_ALTERNATES, MAX_QUERY_CHARS
from depositarai.operations.catalog.chunks import split
from depositarai.operations.catalog.writer import SlotEmbedding
from depositarai.serialization import compact_json, strict_json
from depositarai.transport.http import UrllibTransport, is_address

MAX_BYTES = 8 * 1024**2
# One search asks for its question, a translation and other English forms.
QUESTIONS_TOGETHER = range(2, 2 + MAX_ALTERNATES)
IMAGE = r"sha256:[0-9a-f]{64}"

_ZH = (
    "本資料集記錄虛構的青石溪流域在每年四月到十月之間的水質與水位。"
    "測站共有十二處，每十分鐘量一次水溫、溶氧、酸鹼值與導電度，並註明儀器編號。"
    "二〇一九年八月的颱風沖毀了第三站，所以這一站缺少九個星期的資料。"
    "檔案為 CSV，欄位依序是測站代碼、日期、時間、數值和單位，缺值寫成 -9999。"
    "引用時請註明「青石溪觀測計畫」與下載日期；若要用於商業用途，請先來信詢問。"
)
_EN = (
    "These invented records follow the birds of Alder Marsh since 1998. "
    "Volunteers walked eleven fixed routes at dawn, twice a month, and wrote "
    "down species, number, distance and behaviour. Route 7 was closed in 2011 "
    "because of a flood; its gaps are marked NA, not zero. Coordinates use "
    "WGS 84 and are rounded to 0.01 degrees to protect the nests. "
)
QUESTIONS = (
    "雨",
    "rain",
    "河川水質",
    "river water quality",
    "哪裡有近十年的潮位資料？",
    "Which datasets describe coastal erosion since 2015?",
    "PM2.5 逐時觀測值",
    "biodiversity 生物多樣性 GBIF",
    "𠮷野川的魚類與藻類",
    "Données océanographiques, Ångström",
    (_ZH * 9)[: MAX_QUERY_CHARS - 1],
    (_EN * 9)[: MAX_QUERY_CHARS - 1],
)
DOCUMENTS = (
    ("青石溪水質監測", "".join(f"第 {n} 年。{_ZH}" for n in range(1, 21))),
    ("Birds of Alder Marsh", "".join(f"Year {n}. {_EN}" for n in range(1, 9))),
    ("", "雪"),
    ("雨量", "每小時的降雨量"),
    ("Rainfall", "Hourly totals in mm"),
    ("古地圖 第3幅", "比例尺 1:20,000，1904 年測圖，TIFF、GeoJSON"),
    ("龘䶂㐂", "罕用字：𪚥𠔻𡘙 ﷽ ✓ № ½"),
    ("Tide tables", "station;date;high;low\nA1;2020-01-01;1.82;-0.14"),
)


class Recording(StrictModel):
    version: str = Field(min_length=1, max_length=64)
    model_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    image_digest: str = Field(pattern=f"^{IMAGE}$")
    texts: list[str]
    vectors: list[list[int | float]]

    def source(self):
        return self.model_dump(exclude={"texts", "vectors"})


def inputs():
    questions = [embedding.query_text(question) for question in QUESTIONS]
    documents: list[str] = []
    for title, content in DOCUMENTS:
        documents += [
            embedding.document_text(title, part) for part in split(content)
        ]
    return questions, documents


def _question_groups(
    questions: Sequence[str],
) -> Iterator[tuple[str, ...]]:
    for size in QUESTIONS_TOGETHER:
        yield from batched(questions, size)


def expected_texts():
    """List each text once alone, and then again with others."""
    questions, documents = inputs()
    together = [t for group in _question_groups(questions) for t in group]
    return questions + documents + together + documents


def _ask_all(
    request: Callable[[str, dict[str, Any] | None], Any], digest: str
):
    index = SlotEmbedding(request, digest)

    def search(texts: Sequence[str]) -> Iterator[list[float]]:
        reply = request("/api/embed", embedding.query_payload(texts))
        yield from embedding.decode(reply, len(texts))

    questions, documents = inputs()
    vectors: list[list[float]] = []
    for text in questions:
        vectors += search([text])
    for text in documents:
        vectors += index([text])
    for group in _question_groups(questions):
        vectors += search(group)
    vectors += index(documents)
    return vectors


@contextmanager
def _folder(path: Path):
    try:
        folder = private_io.open_directory(path.parent.absolute())
    except ValueError:
        raise ValueError(
            f"The folder of {path.name} must belong to you, with mode 0700."
        ) from None
    try:
        yield folder
    finally:
        os.close(folder)


def _write(folder: int, path: Path, data: dict[str, Any]):
    private_io.write_json(folder, path.name, data, max_bytes=MAX_BYTES)


def _recording(address: str, image: str):
    transport = UrllibTransport()

    def request(route: str, payload: dict[str, Any] | None = None):
        return embedding.json_request(
            transport, address.rstrip("/") + route, payload, timeout=180
        )

    def source():
        return {
            "version": request("/api/version")["version"],
            "model_digest": embedding.model_digest(request("/api/tags")),
            "image_digest": image,
        }

    before = source()
    vectors = _ask_all(request, before["model_digest"])
    if source() != before:
        raise ValueError("the server changed during the recording")
    return Recording(**before, texts=expected_texts(), vectors=vectors)


def record(address: str, image: str, path: Path):
    """Save what the running server answers.

    :param address: where the embedding answers.
    :param image: the digest of its image, which no server can tell.
    :param path: a new file in a folder with mode 0700.
    :raises ValueError: if it isn't our embedding, or if it changed meanwhile.
    """
    # An open folder has to stop the start, not the end.
    with _folder(path) as folder:
        try:
            run = _recording(address, image)
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError(
                f"No recording of {address}: {error}. Check that the "
                "embedding of this site answers there."
            ) from None
        _write(folder, path, run.model_dump())


def _read(path: Path):
    """Refuse a file that isn't a whole recording of these texts."""
    try:
        run = Recording.model_validate(strict_json(path.read_bytes()))
    except (ValueError, RecursionError):
        run = None
    if (
        run is None
        or run.texts != expected_texts()
        or len(run.vectors) != len(run.texts)
        or not all(map(embedding.valid_vector, run.vectors))
    ):
        raise ValueError(
            f"{path.name} isn't a whole recording of the texts of this "
            "commit. Record it again."
        )
    return run


def _cosine(a: Sequence[float], b: Sequence[float]):
    return math.sumprod(a, b) / (math.hypot(*a) * math.hypot(*b))


def _remove_result(path: Path):
    """Leave any other file, because nobody can record an old image again."""
    try:
        earlier = strict_json(path.read_bytes())
    except FileNotFoundError:
        return
    except ValueError:
        earlier = None
    if type(earlier) is not dict or "max_difference" not in earlier:
        raise ValueError(f"{path.name} isn't a result. Name another file.")
    path.unlink()


def compare(old: Path, new: Path, output: Path) -> dict[str, Any]:
    _remove_result(output)
    before, after = _read(old), _read(new)
    if before.image_digest == after.image_digest:
        raise ValueError(
            "Both files name the same image. Record the new image after the "
            "release."
        )
    if before.model_digest != after.model_digest:
        raise ValueError(
            "The two images run different models, so their vectors can't be "
            "the same."
        )
    pairs = list(zip(before.vectors, after.vectors, strict=True))
    largest, number = max(
        (max(abs(x - y) for x, y in zip(a, b, strict=True)), number)
        for number, (a, b) in enumerate(pairs)
    )
    report = {
        "old": before.source(),
        "new": after.source(),
        "max_difference": largest,
        "text": before.texts[number][:80],
        "alone": number < len(QUESTIONS) + len(inputs()[1]),
        "min_cosine": min(_cosine(a, b) for a, b in pairs),
    }
    if largest <= embedding.MAX_DIFFERENCE:
        with _folder(output) as folder:
            _write(folder, output, report)
    return report


def _compare(args: argparse.Namespace):
    report = compare(args.old, args.new, args.result)
    print(compact_json(report).decode())
    if report["max_difference"] > embedding.MAX_DIFFERENCE:
        print(
            "The vectors differ by more than "
            f"{embedding.MAX_DIFFERENCE:.5f}. Go back to the old image, or "
            "make the catalog anew with the new one."
        )
        return 1
    print(f"The vectors are the same. The release needs {args.result}.")
    return 0


def _record(args: argparse.Namespace):
    if not is_address(args.address):
        raise ValueError("--address must look like http://127.0.0.1:11434.")
    if not re.fullmatch(IMAGE, args.image_digest):
        raise ValueError(
            "--image-digest needs sha256: and the 64 digits after it."
        )
    record(args.address, args.image_digest, args.output)
    print(f"Recorded {len(expected_texts())} vectors in {args.output}.")
    return 0


def main(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("record", help="save the vectors")
    command.add_argument("--address", required=True)
    command.add_argument("--image-digest", required=True)
    command.add_argument("output", type=Path)
    command.set_defaults(run=_record)
    command = commands.add_parser("compare", help="compare two recordings")
    for name in ("old", "new", "result"):
        command.add_argument(name, type=Path)
    command.set_defaults(run=_compare)
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except FileExistsError:
        print("This file exists already. Name a new one.", file=sys.stderr)
    except OSError as error:
        reason = error.strerror or type(error).__name__
        print(
            f"{reason}. Check the port-forward and the names of the files.",
            file=sys.stderr,
        )
    except ValueError as error:
        print(error, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
