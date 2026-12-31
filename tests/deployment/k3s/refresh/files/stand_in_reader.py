"""A site with files, and a program that reads them in place of the real one.

The source, the reader and the cluster are stand-ins. The refresh, the build
of the catalog and the index code are the real ones.
"""

import gzip
import hashlib
import json
import subprocess
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path

from depositarai.operations.catalog import chunks
from depositarai.operations.deployment.refresh import (
    reader,
    record,
)
from depositarai.operations.documents import pending_extraction
from depositarai.operations.metadata_sync import (
    evidence,
    storage,
    sync,
    transport,
)
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from depositarai.site import SITE
from tests.deployment.k3s.refresh.stand_in_site import RefreshFixture
from tests.metadata_sync.fixtures import Response
from tests.metadata_sync.sync_fixture import dataset
from tests.support.extraction import csv_result

READER_IP = "192.0.2.12"
ROBOTS = SITE.address + "/robots.txt"
IMAGE = "example/resource-extractor@sha256:" + "e" * 64


# Version 4 of the reader has written these two to files.json.
TOO_SLOW_FOR_VERSION_4 = {
    f"00000000-0000-4000-8000-00000000000{number}": {
        "attempts": 3,
        "day": "2026-12-09",
        "encoding": "utf-8",
        "fingerprint": fingerprint,
        "guessed": False,
        "reader_version": 4,
        "reason": "reader-timeout",
        "reread": False,
        "status": "failed",
        "tries": 3,
    }
    for number, fingerprint in (
        (
            1,
            "1426a05fc5424fd5ca4e26ef602f2bbb720d49343a515f4a8478446b0942ac08",
        ),
        (
            2,
            "ce5a7ee1b4e187244aeabcf322d63b6d5dd07ddfcd1bf71bcbb7d460bea4b613",
        ),
    )
}


class KilledError(BaseException):
    """Stands for a signal that ends the refresh at once."""


def file_entry(number, **changes):
    """Describe a file as the source does."""
    identifier = f"00000000-0000-4000-8000-{number:012x}"
    file_format = changes.get("format", "PDF")
    return {
        "id": identifier,
        "name": f"File {number}",
        "format": file_format,
        "url": f"{SITE.address}/dataset/d/resource/{identifier}/download/"
        f"{number}.{file_format.lower()}",
        "size": 1000,
        "last_modified": f"2026-12-14T00:00:00.{number:06d}",
        **changes,
    }


def report_of(raw, text="", columns=(), **changes):
    """Answer as the program in the reader does."""
    pdf = {"detected_mime": "application/pdf", "rows_observed": None}
    report = csv_result(
        input_sha256=hashlib.sha256(raw).hexdigest(),
        columns=list(columns),
        text=text,
    )
    return report | ({} if columns else pdf) | changes


def received_body(content, deadline, limit, received):
    """Receive the content as from a server that names no size."""
    raw = bytearray() if received is None else received
    answer = Response(content, [])
    return transport.response_body(answer, deadline, None, limit, raw)


class PendingExtractionFixture(RefreshFixture):
    # Room for 8 datasets a night. One of them changes at the source anyway.
    document_count = 200
    least = 0

    def setUp(self):
        super().setUp()
        self.cfg["files"] = {}
        self.use_patch(pending_extraction, "LEAST", self.least)
        self.robots = b"User-agent: *\nDisallow: /api/\nCrawl-delay: 10\n"
        self.contents = {}
        self.requests = []
        self.reads = []
        self.reader_deadlines = []
        self.reader_scales = []
        self.reader_starts = True
        # So many questions stay without an answer, because it starts again.
        self.reader_is_away = 0
        self.answer = self.read_file
        self.use_patch(transport, "read_page", self.read_page)
        self.use_patch(transport, "time", self.time)
        self.use_patch(sync, "time", self.time)
        self.use_patch(evidence, "time", self.time)
        self.use_patch(pending_extraction, "time", self.time)
        self.use_patch(reader, "time", self.time)
        self.use_patch(pending_extraction, "datetime", self.clock)
        self.clock.now.side_effect = lambda _: self.wall

    def add_files(self, *entries):
        """Publish one dataset with these files, and a content for each."""
        self.rows.append(dataset(1000 + len(self.rows), resources=[*entries]))
        for entry in entries:
            self.contents[entry["url"]] = b"content of " + entry["id"].encode()

    def read_page(self, request, deadline, *, kind, limit, received=None):
        self.assertIsNone(kind)
        if f"//{READER_IP}:" in request.full_url:
            answer = self.ask_reader(request, deadline)
            return received_body(answer, deadline, limit, received)
        self.assertEqual(
            transport.USER_AGENT, request.get_header("User-agent")
        )
        self.assertGreater(deadline, self.tick)
        url = request.full_url
        self.requests.append((url, self.tick))
        content = self.robots if url == ROBOTS else self.contents[url]
        if isinstance(content, Exception):
            raise content
        return received_body(content, deadline, limit, received)

    def ask_reader(self, request, deadline):
        self.assertLessEqual(
            deadline, self.tick + pending_extraction.READ_SECONDS
        )
        if self.reader_is_away:
            self.reader_is_away -= 1
            raise OSError("connection refused")
        if request.full_url.endswith("/healthz"):
            return b"{}"
        self.reads.append(request.full_url.split("/read/")[1])
        self.reader_deadlines.append(deadline)
        answer = self.answer(request.data)
        return answer if type(answer) is bytes else json.dumps(answer).encode()

    def read_file(self, raw):
        return report_of(raw, "這份檔案談水溫。")

    def kube_call(self, verb, kind, *args, **options):
        if verb == "patch" and args[0] == reader.NAME:
            replicas = json.loads(args[-1])["spec"]["replicas"]
            self.reader_scales.append(replicas)
            return None
        if verb == "rollout" and args[0] == "deployment/" + reader.NAME:
            if not self.reader_starts:
                raise subprocess.CalledProcessError(1, "rollout")
            return None
        if kind == "pods" and args[1].endswith("component=" + reader.NAME):
            pod = {
                "metadata": {},
                "spec": {"containers": [{"image": IMAGE}]},
                "status": {"podIP": READER_IP},
            }
            old = {**pod, "metadata": {"deletionTimestamp": "2026-12-15"}}
            return {"items": [old, pod]}
        return super().kube_call(verb, kind, *args, **options)

    def night(self, day=15):
        """Run one night, and return its result and the log of problems."""
        self.set_window(day)
        self.requests.clear()
        self.reads.clear()
        errors = StringIO()
        with redirect_stderr(errors):
            _, result = self.run_cli("--record-scheduled-result")
        return result, errors.getvalue()

    def without_files(self):
        """Build the catalog that tonight has without the step."""
        root = self.root / "without"
        root.mkdir(mode=0o700, exist_ok=True)
        active = (
            self.state()["active"]
            if (self.root / record.STATE).exists()
            else self.cfg["seed"]
        )
        report = self.sync_bundle(
            storage.CatalogTarget(
                root,
                embedding_identity=chunks.embedding_identity(
                    self.cfg["embedding"]
                ),
            ),
            baseline=(active["bundle_path"], active["manifest"]),
            selection=ProfileSelection(carry_profiles=True),
        )
        return report["bundle_id"]

    def saved(self):
        """Return the entries of files in the catalog that the site uses."""
        path = Path(self.state()["active"]["bundle_path"])
        with gzip.open(path / "resource-context.v1.jsonl.gz") as lines:
            return {
                item["context"]["resource_id"]: item
                for line in lines
                for item in json.loads(line)["resources"]
            }

    def texts(self):
        return {key: item["index_text"] for key, item in self.saved().items()}

    def tried(self):
        return json.loads(
            (self.root / pending_extraction.MEMORY).read_bytes()
        )["tried"]

    def last_run(self):
        return json.loads((self.root / "last-run.json").read_bytes())

    def assert_nothing_happened(self, result, expected, stopped_by):
        self.assertEqual("refreshed", result["status"], result)
        self.assertEqual(expected, result["bundle_id"])
        self.assertEqual({}, self.texts())
        self.assertEqual(stopped_by, result["files"].get("stopped_by"))
        self.assertEqual(0, self.reader_scales[-1])


def entries(*files):
    return {
        f"dataset-{number}": {entry["id"]: entry for entry in group}
        for number, group in enumerate(files)
    }


def names(due):
    return [file[2]["name"] for _, _, file in due]
