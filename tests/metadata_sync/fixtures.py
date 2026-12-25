"""Synthetic CKAN records, pages and responses."""

import json
from email.message import Message


def keyset_page(records, after_id, size):
    items = [row for row in records if row["id"] > (after_id or "")]
    return {"count": len(items), "results": items[:size]}


def dataset(number=1, **changes):
    return {
        "id": f"00000000-0000-4000-8000-{number:012d}",
        "name": f"dataset-{number}",
        "title": f"Dataset {number}",
        "private": False,
        "state": "active",
        "type": "dataset",
        "resources": [],
        **changes,
    }


def wire(result=None, *, success=True):
    result = {"count": 1, "results": []} if result is None else result
    return json.dumps({"success": success, "result": result}).encode()


class Response:
    def __init__(
        self,
        body,
        events,
        *,
        status=200,
        headers=None,
        chunk_size=65536,
        read_error=None,
    ):
        self.body, self.events = body, events
        self.status = status
        self.headers = Message()
        for name, value in {
            "Content-Type": "application/json",
            **(headers or {}),
        }.items():
            if value is not None:
                self.headers[name] = value
        self.chunk_size = chunk_size
        self.read_error = read_error
        self.offset = 0
        self.closed = 0

    def __enter__(self):
        self.events.append(("enter",))
        return self

    def __exit__(self, kind, _error, _traceback):
        self.events.append(("exit", kind.__name__ if kind else None))
        self.closed += 1
        return False

    def read1(self, size):
        self.events.append(("read", size))
        if self.read_error is not None:
            raise self.read_error
        end = self.offset + min(size, self.chunk_size)
        part = self.body[self.offset : end]
        self.offset += len(part)
        return part
