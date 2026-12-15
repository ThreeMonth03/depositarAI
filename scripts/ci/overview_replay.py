"""Emit overview parity transcripts from fixtures and saved model replies.

Run this script against each checkout with that checkout on PYTHONPATH.
Compare its stdout byte for byte. Keep transcripts containing saved
captures private. An optional JSONL file supplies records with payload,
documents, conditions (by dataset ID), languages (by dataset ID), and
model_reply (the planner's result dict). An optional input_sha256 binds
the record to the original JSON sent to the model.
"""

import argparse
import asyncio
from contextlib import redirect_stdout
from hashlib import sha256
from itertools import count
import json
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.api.conversation import overview
from search.api.conversation.contract import OverviewRequest
from search.api.shared.stages import capture_stages
from search.tests import test_overview, test_web_overview
from search.tests.asgi_client import ASGITestClient

_ELAPSED = {"overview_metadata", "overview_check", "total"}


def _without_elapsed(value):
    if "timing_ms" in value:
        value = {
            **value,
            "timing_ms": {
                name: "<elapsed>" if name in _ELAPSED else ms
                for name, ms in value["timing_ms"].items()
            },
        }
    return value


def _fixture_transcript():
    events = []
    generate = overview.generate
    check = overview.checked_sentences
    request = ASGITestClient.request

    def generate_fixture(*args, **kwargs):
        try:
            result = generate(*args, **kwargs)
        except ValueError as error:
            events.append({"error": type(error).__name__, "text": str(error)})
            raise
        events.append({"worker": _without_elapsed(result)})
        return result

    def check_fixture(*args, **kwargs):
        result = check(*args, **kwargs)
        events.append({"checked": result})
        return result

    def request_fixture(client, method, path, **kwargs):
        response = request(client, method, path, **kwargs)
        if path in {"/api/overview", "/v1/overview"}:
            events.append(
                {
                    "route": path,
                    "http": response.status_code,
                    "body": _without_elapsed(response.json()),
                }
            )
        elif path == "/api/turn" and response.status_code == 200:
            result = response.json()["result"]
            events.append(
                {key: val for key, val in result.items() if "notice" in key}
            )
        return response

    suite = unittest.TestSuite(
        unittest.defaultTestLoader.loadTestsFromModule(module)
        for module in (test_overview, test_web_overview)
    )
    request_ids = count(1)
    audit_secrets = SimpleNamespace(
        token_hex=lambda n: f"{next(request_ids):0{2 * n}x}",
        token_bytes=secrets.token_bytes,
    )
    with (
        redirect_stdout(sys.stderr),
        patch("search.http.abuse.secrets", audit_secrets),
        patch.object(overview, "generate", generate_fixture),
        patch.object(overview, "checked_sentences", check_fixture),
        patch.object(ASGITestClient, "request", request_fixture),
    ):
        result = unittest.TextTestRunner(stream=sys.stderr).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    return events


def _capture_transcript(case, root):
    payload = case["payload"]
    bundle = SimpleNamespace(
        documents=case["documents"], condition_metadata=case["conditions"]
    )
    settings = SimpleNamespace(
        revision="a" * 40,
        manifest_sha256=payload["catalog_manifest_sha256"],
        bundle_path=root,
        eligibility_root=root,
    )
    model_request = {}

    def generate(prompt, data, schema, *, think):
        model_request.update(
            prompt=prompt, data=data, schema=schema, think=think
        )
        digest = case.get("input_sha256")
        if digest and sha256(data.encode()).hexdigest() != digest:
            raise RuntimeError("model input differs from recorded input")
        return case["model_reply"]

    worker = {}

    async def call(operation, request, timeout):
        worker.update(operation=operation, payload=request, timeout=timeout)
        result = overview.generate(
            request, SimpleNamespace(generate=generate), settings
        )
        worker["result"] = _without_elapsed(result)
        return result

    engine = overview.OverviewEngine(settings, SimpleNamespace(call=call))
    with (
        patch.object(overview, "sealed_bundle", return_value=bundle),
        patch.object(
            overview, "catalog_languages", return_value=case["languages"]
        ) as languages,
        capture_stages(True, metrics=True) as trace,
    ):
        reply = asyncio.run(
            engine.overview(OverviewRequest.model_validate(payload), "a" * 32)
        )
    return {
        "model_request": model_request,
        "worker": worker,
        "reply": _without_elapsed(reply.model_dump()),
        "validation": _without_elapsed(
            trace.overview_data(
                payload["dataset_ids"], reply.status, reply.timing_ms
            )
        ),
        "language_lookups": languages.call_count,
    }


def _emit(value):
    print(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", nargs="?", type=Path)
    args = parser.parse_args()
    _emit({"prompt": overview.PROMPT})
    for event in _fixture_transcript():
        _emit({"fixture": event})
    if args.captures:
        with (
            args.captures.open(encoding="utf-8") as rows,
            TemporaryDirectory() as root,
        ):
            for line in rows:
                _emit(
                    {
                        "capture": _capture_transcript(
                            json.loads(line), Path(root)
                        )
                    }
                )


if __name__ == "__main__":
    main()
