from datetime import date, timedelta
from types import SimpleNamespace

from depositarai.operations.documents import pending_extraction as queue
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from tests.deployment.k3s.test_pending_extraction import file_entry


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
    due = queue.waiting(files, texts, tried, step.today, most=30)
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
        "fingerprint": queue.fingerprint(item),
    }


def simulate(monkeypatch, *, bulk=False):
    start = date(2026, 1, 1)
    files = {str(n): {} for n in range(500)}
    tried, texts, turns = {}, {}, {}
    site = SimpleNamespace(bytes_left=200 * 1024**2, has_time=lambda: True)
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

    site.get = lambda url: _download(url, night, turns, bulk)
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


def test_a_changed_file_does_not_take_the_turn_of_a_retry():
    today = date(2026, 1, 20)
    items = [file_entry(number) for number in range(1, 41)]
    changed, failed = items[0], items[1]
    tried = {
        item["id"]: {
            "day": "2026-01-01",
            "status": "failed",
            "tries": 1,
            "reader_version": queue.READER_VERSION,
            "fingerprint": fingerprint,
        }
        for item, fingerprint in (
            (changed, "before the change"),
            (failed, queue.fingerprint(failed)),
        )
    }
    files = {str(n): {item["id"]: item} for n, item in enumerate(items)}
    due = queue.waiting(files, {}, tried, today, most=2)
    first = queue._night_order(due, tried, today, 2, 2**30)[:2]
    assert failed in [resource for _, resource, _, _ in first]


def test_files_that_were_tried_count_as_turns_of_their_dataset():
    today = date(2026, 1, 20)
    tried_one, waiting_one, other = (file_entry(n) for n in (1, 3, 2))
    tried = {
        tried_one["id"]: {
            "day": "2026-01-19",
            "status": "empty",
            "tries": 1,
            "reader_version": queue.READER_VERSION,
            "fingerprint": queue.fingerprint(tried_one),
        }
    }
    files = {
        "served": {item["id"]: item for item in (tried_one, waiting_one)},
        "never served": {other["id"]: other},
    }
    due = queue.waiting(files, {}, tried, today)
    # By its date alone, the newer file of the other dataset would be first.
    assert due[0][0] == "never served"
