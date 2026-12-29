"""Reviewed private peers and model HTTP operations, without network access."""

import unittest
from unittest.mock import patch

from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.service_address import (
    reranker_service,
    service_address,
)
from depositarai.model_policy import OLLAMA_BASE_URL
from depositarai.transport.http import HTTPRequest, HTTPResponse


class ModelTransportTests(unittest.TestCase):
    def test_only_the_two_rerankers_can_use_the_ranking_port(self):
        self.assertEqual("reranker", reranker_service.get())
        with patch("socket.getaddrinfo") as resolve:
            for name in ("reranker", "reranker-2"):
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    service_address(name, 8001)
                with self.assertRaisesRegex(ValueError, "unapproved"):
                    service_address(name, 11434)
            with self.assertRaisesRegex(ValueError, "unapproved"):
                service_address("reranker-3", 8001)
            self.assertEqual(2, resolve.call_count)

    def test_dns_only_accepts_one_private_address_of_allowlisted_service(self):
        with patch(
            "socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("172.20.0.2", 11434))],
        ):
            self.assertEqual(
                "http://172.20.0.2:11434",
                service_address("scope-model", 11434),
            )
            with self.assertRaises(ValueError):
                service_address("evil.example", 11434)
        with patch(
            "socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("8.8.8.8", 11434))],
        ):
            with self.assertRaises(ValueError):
                service_address("scope-model", 11434)
        with patch("socket.getaddrinfo") as resolve:
            resolve.return_value = [
                (2, 1, 6, "", (f"10.0.0.{n}", 11434)) for n in (1, 2)
            ]
            with self.assertRaises(ValueError):
                service_address("scope-model", 11434)

    def test_without_a_setting_the_summary_goes_to_our_answer_model(self):
        with patch(
            "depositarai.api.shared.model_transport.service_address",
            return_value="http://172.20.0.2:11434",
        ) as address:
            transport = ModelTransport("summary")
        address.assert_called_once_with("answer-model", 11434)
        # It then also waits in the line of this model.
        self.assertEqual("answer", transport.role)

    def test_transport_cannot_rewrite_arbitrary_urls_or_enable_pull(self):
        with patch(
            "depositarai.api.shared.model_transport.service_address",
            return_value="http://172.20.0.2:11434",
        ):
            transport = ModelTransport("scope")
        for path in (
            "/api/pull",
            "/api/chat?x=1",
            "/api/chat#x",
            "//evil.example",
        ):
            with self.assertRaises(ValueError):
                transport.send(
                    HTTPRequest("POST", OLLAMA_BASE_URL + path, ()),
                    timeout=1,
                    max_bytes=100,
                )
        with patch.object(
            transport.transport,
            "send",
            return_value=HTTPResponse(
                200, (), b"{}", "http://172.20.0.2:11434/api/tags"
            ),
        ) as call:
            result = transport.send(
                HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ()),
                timeout=1,
                max_bytes=100,
            )
            self.assertEqual(OLLAMA_BASE_URL + "/api/tags", result.url)
            self.assertEqual(
                "http://172.20.0.2:11434/api/tags", call.call_args.args[0].url
            )
            call.return_value = HTTPResponse(
                200, (), b"{}", "https://example.test/api/tags"
            )
            with self.assertRaises(ValueError):
                transport.send(
                    HTTPRequest("GET", OLLAMA_BASE_URL + "/api/tags", ()),
                    timeout=1,
                    max_bytes=100,
                )
