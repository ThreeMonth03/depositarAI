"""Upstream visibility answers are definite or unknown, never guessed."""

from __future__ import annotations

import io
import json
import time
import unittest
import urllib.error
import urllib.parse
from email.message import Message
from http.client import BadStatusLine, IncompleteRead
from unittest.mock import Mock, patch

from depositarai.operations.metadata_sync import visibility
from depositarai.operations.metadata_sync.errors import MetadataSourceError

ID = "00000000-0000-4000-8000-00000000000a"


class Response:
    def __init__(self, value, *, content_type="application/json"):
        body = value if type(value) is bytes else json.dumps(value).encode()
        self.status = 200
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = str(len(body))
        self.body = io.BytesIO(body)

    def read1(self, size):
        return self.body.read1(size)

    def __enter__(self):
        return self

    def __exit__(self, *_details):
        return False


def failure(code):
    return urllib.error.HTTPError(
        visibility.ACTIONS, code, "error", Message(), io.BytesIO(b"{}")
    )


class VisibilityTests(unittest.TestCase):
    def answer(self, *outcomes):
        self.requests = []
        outcomes = list(outcomes)

        def open_request(request, timeout):
            self.requests.append((request, timeout))
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        opener = Mock()
        opener.open.side_effect = open_request
        patcher = patch.object(
            visibility.urllib.request, "build_opener", return_value=opener
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def deadline(self):
        return time.monotonic() + 60

    def test_one_anonymous_list_request_names_every_public_dataset(self):
        self.answer(Response({"success": True, "result": ["a", "b"]}))
        self.assertEqual(
            frozenset({"a", "b"}), visibility.public_names(self.deadline())
        )
        request, timeout = self.requests[0]
        self.assertEqual(
            visibility.ACTIONS + "package_list?", request.full_url
        )
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual("identity", request.get_header("Accept-encoding"))
        self.assertLessEqual(timeout, visibility.REQUEST_SECONDS)

    def test_the_limit_applies_before_removing_duplicates(self):
        names = ["a"] * visibility.MAX_NAMES
        self.answer(
            Response({"success": True, "result": names}),
            Response({"success": True, "result": [*names, "b"]}),
        )
        self.assertEqual({"a"}, visibility.public_names(self.deadline()))
        with self.assertRaisesRegex(MetadataSourceError, "100,001"):
            visibility.public_names(self.deadline())

    def test_an_unusable_list_raises_instead_of_returning_part(self):
        for outcome in (
            Response({"success": True, "result": []}),
            Response({"success": True, "result": ["a", 1]}),
            Response({"success": True, "result": {"a": 1}}),
            Response({"success": False, "result": ["a"]}),
            Response({"success": 1, "result": ["a"]}),
            Response(b"not json"),
            Response(
                {"success": True, "result": ["a"]}, content_type="text/html"
            ),
            failure(500),
            OSError("network"),
        ):
            with self.subTest(outcome=outcome):
                self.answer(outcome)
                with self.assertRaises((OSError, ValueError)):
                    visibility.public_names(self.deadline())
        self.answer(Response({"success": True, "result": ["a"]}))
        with self.assertRaises(MetadataSourceError):
            visibility.public_names(time.monotonic() - 1)

    def test_expiry_precedes_opening_a_request(self):
        self.answer(Response({"success": True, "result": ["a"]}))
        with (
            patch.object(time, "monotonic", return_value=5),
            self.assertRaises(MetadataSourceError),
        ):
            visibility.public_names(5)
        self.assertEqual([], self.requests)

    def test_interrupted_http_is_indefinite_for_both_actions(self):
        response = Response(b"")
        response.read1 = Mock(side_effect=IncompleteRead(b"part"))
        self.answer(BadStatusLine("broken"), response)
        with (
            self.subTest(action="list"),
            self.assertRaises(MetadataSourceError),
        ):
            visibility.public_names(self.deadline())
        with self.subTest(action="show"):
            self.assertEqual(
                visibility.UNKNOWN,
                visibility.dataset_state(ID, self.deadline()),
            )

    def test_only_definite_answers_classify_a_dataset(self):
        public = {"id": ID, "private": False, "state": "active"}
        cases = (
            (Response({"success": True, "result": public}), visibility.PUBLIC),
            (
                Response(
                    {"success": True, "result": {**public, "id": ID.upper()}}
                ),
                visibility.PUBLIC,
            ),
            (
                Response(
                    {"success": True, "result": {**public, "private": 0}}
                ),
                visibility.UNKNOWN,
            ),
            (failure(404), visibility.NOT_FOUND),
            (failure(403), visibility.PRIVATE),
            (
                Response(
                    {"success": True, "result": {**public, "private": True}}
                ),
                visibility.PRIVATE,
            ),
            (
                Response(
                    {"success": True, "result": {**public, "state": "deleted"}}
                ),
                visibility.NOT_FOUND,
            ),
            (
                Response(
                    {"success": True, "result": {**public, "state": "draft"}}
                ),
                visibility.UNKNOWN,
            ),
            (
                Response(
                    {
                        "success": True,
                        "result": {**public, "id": ID[:-1] + "2"},
                    }
                ),
                visibility.UNKNOWN,
            ),
            (failure(500), visibility.UNKNOWN),
            (failure(429), visibility.UNKNOWN),
            (TimeoutError("slow"), visibility.UNKNOWN),
            (Response(b"{"), visibility.UNKNOWN),
        )
        for outcome, expected in cases:
            with self.subTest(expected=expected, outcome=outcome):
                self.answer(outcome)
                self.assertEqual(
                    expected, visibility.dataset_state(ID, self.deadline())
                )
                if isinstance(outcome, urllib.error.HTTPError):
                    self.assertTrue(outcome.fp.closed)
                query = urllib.parse.urlsplit(self.requests[0][0].full_url)
                self.assertEqual("/api/3/action/package_show", query.path)
                self.assertEqual(
                    {"id": [ID]}, urllib.parse.parse_qs(query.query)
                )


if __name__ == "__main__":
    unittest.main()
