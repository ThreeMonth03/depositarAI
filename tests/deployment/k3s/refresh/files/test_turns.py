"""Which file a night reads next, and which saved text it keeps."""

import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from depositarai.catalog.resources import canonical_dataset_url
from depositarai.operations.documents import file_turns
from depositarai.operations.documents import pending_extraction as queue
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from tests.support.private_files import private_text

from .stand_in_reader import (
    TOO_SLOW_FOR_VERSION_4,
    entries,
    file_entry,
    names,
    report_of,
)


def _download(url, night, turns, bulk):
    if bulk:
        return b"text"
    number = int(url.rsplit("/", 1)[1].split(".")[0])
    turns.setdefault(number, []).append(night)
    if 2 <= night <= 11:
        raise MetadataSourceError("", http_status=429)
    if number % 20 == 0 and (number % 40 or night < turns[number][0] + 7):
        raise MetadataSourceError("", http_status=404)
    return b"text"


def _read(step, site, files, texts, night):
    tried = step.memory["tried"]
    due = file_turns.waiting(files, texts, tried, step.today)
    step.counts["waiting"] = len(due)
    try:
        step._read_all(due, site, texts, {k: k for k in files}, "", 30)
    except queue.StoppedError as stop:
        expected = "source_refused" if 2 <= night <= 11 else "many_failures"
        assert str(stop) == expected
    assert step.counts["failed"] <= 6


def _empty_long_ago(number, item):
    return {
        "day": "2025-12-30" if number == 1 else "2025-12-31",
        "status": "empty",
        "tries": 3,
        "reader_version": 1,
        "fingerprint": file_turns.fingerprint(item),
    }


def simulate(monkeypatch, *, bulk=False):
    start = date(2026, 1, 1)
    files = {str(n): {} for n in range(500)}
    tried, texts, turns = {}, {}, {}
    site = SimpleNamespace(
        bytes_left=200 * 1024**2, has_time=lambda size: True
    )
    reader = SimpleNamespace(answers=lambda: True)

    def add(number, day):
        item = file_entry(number, last_modified=day.isoformat() + "T00:00:00")
        dataset = (number - 1) // 10 if bulk else number % 500
        files[str(dataset)][item["id"]] = item
        return item

    def publish(raw, resource, dataset, texts, manifest):
        key = resource["id"]
        tried[key]["status"] = "read"
        texts.setdefault(dataset, []).append({"context": {"resource_id": key}})

    site.get = lambda url, size: _download(url, night, turns, bulk)
    for number in range(1, 5001 if bulk else 41):
        item = add(number, start - timedelta(days=1))
        if not bulk:
            tried[item["id"]] = _empty_long_ago(number, item)

    for night in range(1, 61):
        today = start + timedelta(days=night - 1)
        for number in range(30 * night + 11, 30 * night + 41):
            if not bulk:
                add(number, today)
        step = queue.PendingExtraction(reader, queue.Limits(), ".", "")
        step.today = today
        step.memory = {"tried": tried}
        step.save = lambda: None
        monkeypatch.setattr(step, "_add", publish)
        _read(step, site, files, texts, night)
        if len(texts) == 500:
            return turns, night
    return turns, None


def test_due_files_get_a_turn_with_thirty_arrivals_each_night(monkeypatch):
    turns, _ = simulate(monkeypatch)
    assert turns[60] == [1, 2, 9]
    assert turns[1] == [1]
    assert len(turns[80]) >= 2
    assert all(n in turns for n in range(1, 41))


def test_each_dataset_gets_a_text_before_second_files(monkeypatch):
    assert simulate(monkeypatch, bulk=True)[1] == 17


def test_every_dataset_gets_a_first_turn_across_file_classes():
    today = date(2026, 1, 20)
    unread = list(map(file_entry, (1, 2, 3)))
    retry, reread = file_entry(4), file_entry(5)
    tried = {item["id"]: _empty_long_ago(1, item) for item in (retry, reread)}
    tried[retry["id"]].update(status="failed", tries=1)
    files = entries(unread, [retry], [reread])
    due = file_turns.waiting(files, {}, tried, today)
    site = SimpleNamespace(bytes_left=2**30, has_time=lambda size: True)
    for most in (3, 5):
        ordered = file_turns.night_order(due, today, most, site)
        assert [item[2][2] for item in ordered[:3]] == [
            unread[-1],
            retry,
            reread,
        ]


def test_a_dataset_with_two_classes_gets_one_turn_in_the_first_round():
    today = date(2026, 1, 20)
    retry, old, other = map(file_entry, (1, 2, 3))
    tried = {item["id"]: _empty_long_ago(1, item) for item in (retry, old)}
    tried[retry["id"]].update(status="failed", tries=1)
    files = entries([retry, old], [other], [file_entry(4)])
    due = file_turns.waiting(files, {}, tried, today)
    site = SimpleNamespace(bytes_left=2**30, has_time=lambda size: True)
    ordered = file_turns.night_order(due, today, 3, site)
    assert {item[2][1] for item in ordered[:3]} == set(files)


def test_a_changed_file_does_not_take_the_turn_of_a_retry():
    today = date(2026, 1, 20)
    items = [file_entry(number) for number in range(1, 41)]
    changed, failed = items[0], items[1]
    tried = {
        item["id"]: {
            "day": "2026-01-01",
            "status": "failed",
            "tries": 1,
            "reader_version": file_turns.READER_VERSION,
            "fingerprint": fingerprint,
        }
        for item, fingerprint in (
            (changed, "before the change"),
            (failed, file_turns.fingerprint(failed)),
        )
    }
    files = {str(n): {item["id"]: item} for n, item in enumerate(items)}
    due = file_turns.waiting(files, {}, tried, today)
    site = SimpleNamespace(bytes_left=2**30, has_time=lambda size: True)
    first = file_turns.night_order(due, today, 2, site)[:2]
    assert failed in [file[2] for _, _, file in first]
    assert [item[2][2] for item in due[-2:]] == [changed, failed]
    assert file_turns.night_order(due, today, 40, site)[0][2][2] == items[-1]


def test_files_that_were_tried_count_as_turns_of_their_dataset():
    today = date(2026, 1, 20)
    tried_one, waiting_one, other = (file_entry(n) for n in (1, 3, 2))
    tried = {
        tried_one["id"]: {
            "day": "2026-01-19",
            "status": "empty",
            "tries": 1,
            "reader_version": file_turns.READER_VERSION,
            "fingerprint": file_turns.fingerprint(tried_one),
        }
    }
    files = {
        "served": {item["id"]: item for item in (tried_one, waiting_one)},
        "never served": {other["id"]: other},
    }
    due = file_turns.waiting(files, {}, tried, today)
    # By its date alone, the newer file of the other dataset would be first.
    assert due[0][2][1] == "never served"
    tried_one["hash"] = "changed"
    assert file_turns.waiting(files, {}, tried, today)[0][2][1] == "served"


def test_one_slot_rotates_between_new_files_retries_and_rereads():
    today = date(2026, 1, 20)
    unread, retry, reread = map(file_entry, (1, 2, 3))
    files = entries([unread], [retry], [reread])
    tried = {item["id"]: _empty_long_ago(3, item) for item in (reread, retry)}
    tried[retry["id"]].update(status="failed", tries=1)
    site = SimpleNamespace(bytes_left=2**30, has_time=lambda size: True)
    due = file_turns.waiting(files, {}, tried, today)
    first = [
        file_turns.night_order(due, today + timedelta(days=n), 1, site)[0][2][
            2
        ]
        for n in range(3)
    ]
    assert all(item in first for item in (unread, retry, reread))
    disabled = file_turns.waiting(files, {}, tried, today, reread=False)
    assert [item[2][2] for item in disabled] == [unread, retry]


def _read_scans(*, cut=None, tried=None):
    files = entries([file_entry(1)], [file_entry(2)])
    site = SimpleNamespace(bytes_left=2**30, has_time=lambda size: True)
    site.get = lambda url, _: url.encode()
    reader = SimpleNamespace(
        answers=lambda: True,
        image="sha256:" + "a" * 64,
        read=lambda raw, *_: report_of(
            raw,
            status="empty_text",
            may_require_ocr=True,
            text_truncated=raw == cut,
        ),
    )
    limits = queue.Limits(reread_per_night=1)
    step = queue.PendingExtraction(reader, limits, ".", "")
    step.today = date(2026, 12, 15)
    step.deadline = 1000
    step.save = lambda: None
    step.memory = {"tried": {k: dict(v) for k, v in (tried or {}).items()}}
    due = file_turns.waiting(files, {}, step.memory["tried"], step.today)
    corpus = {
        key: {"dataset_id": key, "url": canonical_dataset_url("water")}
        for key in files
    }
    step._read_all(due, site, {}, corpus, "", 2)
    next_day = step.today + timedelta(days=1)
    waiting = file_turns.waiting(files, {}, step.memory["tried"], next_day)
    return step, [item[2][2] for item in waiting]


def test_reread_limit_defers_the_next_scan():
    step, waiting = _read_scans(tried=TOO_SLOW_FOR_VERSION_4)
    assert step.counts["reread"] == 1
    assert step.counts["empty"] == 1
    assert len(waiting) == 1


def test_a_cut_pdf_without_text_gets_a_retry_but_a_scan_does_not():
    cut = file_entry(2)
    step, waiting = _read_scans(cut=cut["url"].encode())
    assert step.causes == {"reader-timeout": 1}
    assert waiting == [cut]


def test_files_without_a_catalog_resource_id_do_not_take_a_turn():
    local = file_entry(2, id="local-key")
    good = file_entry(1)
    due = file_turns.waiting(
        entries([local], [good]), {}, {}, date(2026, 12, 15)
    )
    assert [item[2][2] for item in due] == [good]


def test_a_shared_id_cannot_stop_the_rest_of_the_night():
    shared = file_entry(3)
    good = file_entry(1)
    files = entries([shared], [dict(shared)], [good])
    due = file_turns.waiting(files, {}, {}, date(2026, 12, 15))
    assert [item[2][2] for item in due] == [good]


def test_newer_file_beats_a_late_rename_of_an_older_file():
    renamed = file_entry(1, metadata_modified="2026-01-01T00:00:00")
    newer = file_entry(2, last_modified="2026-02-01T00:00:00")
    files = entries([renamed, newer])
    due = file_turns.waiting(files, {}, {}, date(2026, 12, 15))
    assert [item[2][2] for item in due] == [renamed, newer]


def test_oldest_retry_gets_the_first_turn_even_with_a_newer_file():
    items = list(map(file_entry, (1, 2)))
    files = entries(items)
    tried = {}
    for n, item in enumerate(items, 1):
        entry = _empty_long_ago(n, item)
        entry.update(day=f"2026-01-0{n}", status="failed", tries=1)
        tried[item["id"]] = entry
    due = file_turns.waiting(files, {}, tried, date(2026, 12, 15))
    assert [item[2][2] for item in due] == items


def test_a_fourth_file_cannot_displace_existing_text():
    items = list(map(file_entry, range(1, 5)))
    files = entries(items)
    texts = {
        "dataset-0": [
            {
                "context": {"resource_id": item["id"], "format": "PDF"},
                "index_text": "x" * 200,
            }
            for item in items[:3]
        ]
    }
    assert not file_turns.waiting(files, texts, {}, date(2026, 12, 15))
    entry = _empty_long_ago(1, items[0])
    entry.update(status="read", may_require_ocr=True)
    tried = {items[0]["id"]: entry}
    due = file_turns.waiting(files, texts, tried, date(2026, 12, 15))
    assert [item[2][2] for item in due] == items[:1]


def test_utf16_big_endian_keeps_its_header():
    assert queue._encoding(b"\xfe\xff\x00A", "CSV") == "utf-16"


def test_a_single_column_cannot_replace_a_table_after_a_title():
    def reading(names, line, sep):
        layout = {"certain": False, "separator": sep, "header_line": line}
        return {
            "context": {"columns": names, "csv_layout": layout},
            "index_text": " ".join(names),
        }

    old = reading(["site", "level"], 1, ",")
    assert queue._keep_previous(old, reading(["site"], 2, None))


def test_a_replaced_pdf_loses_its_text_even_if_publication_fails(
    tmp_path, monkeypatch
):
    item = file_entry(1)
    report = report_of(b"pdf", "Water levels")
    manifest = "f" * 64
    _, text = queue._entry(
        report,
        "sha256:" + manifest,
        report["input_sha256"],
        item,
        canonical_dataset_url("water"),
        manifest,
        {},
    )
    assert text["context"]["name"] == item["name"]
    assert text["source_manifest_sha256"] == manifest

    def replace(*args):
        step.memory["catalog"] = manifest
        step._previous(texts, "water", item["id"], "a" * 64)

    texts = {"water": [text]}
    step = queue.PendingExtraction(None, queue.Limits(), tmp_path, manifest)
    monkeypatch.setattr(step, "_read", replace)
    step((None, None), {}, texts, 1000)
    assert not texts
    retry = queue.PendingExtraction(None, queue.Limits(), tmp_path, manifest)
    result = retry((None, None), {}, {}, 1000)
    assert result["stopped_by"] == "last_night_unused"


def test_a_removed_file_no_longer_has_a_saved_attempt(monkeypatch):
    step = queue.PendingExtraction(None, queue.Limits(), ".", "before")
    step.memory = {"tried": dict(TOO_SLOW_FOR_VERSION_4)}
    monkeypatch.setattr(queue.enrichment, "snapshot_resources", lambda *_: {})
    built = {"bundle_path": ".", "manifest_sha256": "after"}
    step._read((None, None), built, {})
    assert not step.memory["tried"]


@pytest.mark.parametrize(
    ("older", "newer", "renamed"),
    [
        ("08:00:00+08:00", "01:00:00Z", None),
        ("00:00:00Z", "00:00:00.1Z", None),
        ("00:00:00", "00:00:00.1Z", "invalid"),
        ("00:00:00Z", "00:00:01Z", "2026-12-14T08:00:00+08:00"),
    ],
)
def test_newest_instant_goes_first(older, newer, renamed):
    first = file_entry(
        1, last_modified="2026-12-14T" + older, metadata_modified=renamed
    )
    second = file_entry(2, last_modified="2026-12-14T" + newer)
    for files in (entries([first, second]), entries([first], [second])):
        due = file_turns.waiting(files, {}, {}, date(2026, 12, 15))
        assert names(due) == ["File 2", "File 1"]


def test_unread_files_precede_retries_without_reader_versions(tmp_path):
    old, newer, fresh, other = map(file_entry, (8, 9, 1, 2))
    files = entries([old, newer, fresh], [other])
    tried = {
        file["id"]: {
            "fingerprint": file_turns.fingerprint(file),
            "day": "2026-12-15",
            "tries": 1,
            "status": "failed",
        }
        for file in (old, newer)
    }
    private_text(tmp_path / "files.json", json.dumps({"tried": tried}))
    with queue._memory(tmp_path) as (memory, _):
        due = file_turns.waiting(
            files, {}, memory["tried"], date(2026, 12, 16)
        )
    assert names(due) == ["File 2", "File 1", "File 9", "File 8"]


def test_each_dataset_gets_its_turn_before_filling_its_room():
    today = date(2026, 12, 15)
    files = entries(
        [file_entry(number) for number in range(1, 6)],
        [file_entry(9), file_entry(6)],
        [file_entry(7, metadata_modified="2026-12-15T00:00:00")],
    )
    texts = {
        "dataset-0": [
            {
                "context": {
                    "resource_id": file_entry(1)["id"],
                    "format": "PDF",
                },
                "index_text": "A" * 200,
            },
        ]
    }
    due = file_turns.waiting(files, texts, {}, today)
    assert names(due) == [
        "File 7",
        "File 9",
        "File 6",
        "File 5",
        "File 4",
        "File 3",
        "File 2",
    ]
