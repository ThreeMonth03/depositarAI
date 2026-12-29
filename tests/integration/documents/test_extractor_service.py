"""Check the extractor image and its HTTP service."""

import hashlib
import http.client
import socket
import subprocess
import time
import unittest

import yaml

from depositarai.operations.documents import extractor
from depositarai.serialization import strict_json

from .fixtures import (
    ROOT,
    csv_fixture,
    image,
    packed,
    pdf_fixture,
    scan_of,
    text_pdf,
)


def docker(*arguments):
    return subprocess.run(
        ["docker", *arguments],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout.strip()


def endless_pdf():
    """Return a small PDF whose only page unpacks to three gigabytes."""
    return text_pdf(packed(b"0 " * 2**19, 3000))


# This parser leaves a process behind. A CSV file ends normally, and a PDF file
# only at the time limit.
LEFT_PROCESS = """package org.depositarai.extractor;
class Main { public static void main(String[] words) throws Exception {
    new ProcessBuilder("sleep", "600").start();
    if (words[0].equals("PDF")) Thread.sleep(600_000); } }
"""
COMPILE_AND_START = (
    'printf %s "$1" > /tmp/Main.java && shift && '
    'javac -d /tmp/classes /tmp/Main.java && exec "$@"'
)


def ask(port, method, path, body=None):
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        client.request(method, path, body)
        response = client.getresponse()
        return response.status, response.read()
    except (OSError, http.client.HTTPException):
        return None, b""
    finally:
        client.close()


def start_service(add_cleanup, parser=None):
    """Run the image with the command, user and limits of the chart.

    :param parser: The source of another parser that replaces Main.
    """
    chart = ROOT / "deploy/k3s/chart/workloads.yaml"
    workload = yaml.safe_load(chart.read_text())["resource-extractor"]
    command = workload["command"]
    if parser:
        classes = command.index("-cp") + 1
        command[classes] = "/tmp/classes:" + command[classes]
        shell = ("/bin/bash", "-c", COMPILE_AND_START, "bash")
        command = [*shell, parser, *command]
    program, *arguments = command
    container = docker(
        *("run", "--detach", "--read-only", "--cap-drop=ALL"),
        "--security-opt=no-new-privileges",
        f"--user={workload['uid']}:{workload['uid']}",
        f"--cpus={workload['cpu']}",
        f"--memory={workload['memory'].removesuffix('i').lower()}",
        f"--tmpfs=/tmp:size={workload['tmp'].removesuffix('i').lower()}",
        f"--publish=127.0.0.1::{workload['port']}",
        f"--entrypoint={program}",
        image()["image_id"],
        *arguments,
    )
    add_cleanup(docker, "rm", "--force", container)
    address = docker("port", container, str(workload["port"]))
    port = int(address.rpartition(":")[2])
    deadline = time.monotonic() + 30
    while ask(port, "GET", workload["http"])[0] != 200:
        if time.monotonic() > deadline:
            raise AssertionError(docker("logs", container))
        time.sleep(0.2)
    return container, port


class LeftProcessTests(unittest.TestCase):
    def test_the_container_ends_if_a_file_leaves_a_process_behind(self):
        for path in ("/read/CSV/utf-8/absent", ServiceTests.PDF):
            with self.subTest(path):
                container, port = start_service(self.addCleanup, LEFT_PROCESS)
                self.assertEqual((None, b""), ask(port, "POST", path, b"x"))
                self.assertEqual("1", docker("wait", container))


class ServiceTests(unittest.TestCase):
    PDF = "/read/PDF/utf-8/absent"

    @classmethod
    def setUpClass(cls):
        cls.container, cls.port = start_service(cls.addClassCleanup)

    def ask(self, method, path, body=None):
        return ask(self.port, method, path, body)

    def read(self, raw, path=PDF):
        status, body = self.ask("POST", path, raw)
        self.assertEqual(200, status)
        report = extractor.validate_report(strict_json(body))
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(), report["input_sha256"]
        )
        return report

    def test_files_are_read_with_their_policy(self):
        report = self.read(pdf_fixture("ALPHA BETA"))
        self.assertEqual("ok", report["status"])
        self.assertIn("ALPHA BETA", report["text"])
        raw = csv_fixture(["測站", "數值"], ["臺灣", "7"], "cp950")
        report = self.read(raw, "/read/CSV/cp950/first_record")
        self.assertEqual(["測站", "數值"], report["columns"])
        report = self.read(raw, "/read/CSV/cp950/absent")
        self.assertEqual([], report["columns"])

    def test_a_harmful_file_does_not_stop_the_next_one(self):
        status, body = self.ask("POST", self.PDF, endless_pdf())
        answer = strict_json(body)
        if status == 200:
            report = extractor.validate_report(answer)
            self.assertEqual("parse_error", report["status"])
        else:
            # The parser broke, or it took too long.
            self.assertIn(status, {500, 504})
            self.assertEqual({}, answer)
        self.assertEqual("ok", self.read(pdf_fixture("A"))["status"])
        left = docker("exec", self.container, "ls", "/tmp")
        self.assertNotIn("current-file", left)

    def test_other_requests_are_refused(self):
        for method, path, body, status in (
            ("GET", self.PDF, None, 400),
            ("POST", self.PDF, b"", 400),
            ("POST", "/read/PDF/latin-1/absent", b"x", 400),
            ("POST", "/read/ZIP/utf-8/absent", b"x", 400),
            ("GET", "/etc/passwd", None, 404),
        ):
            with self.subTest(method=method, path=path):
                self.assertEqual(status, self.ask(method, path, body)[0])

    def test_the_largest_files_are_read(self):
        size = extractor.MAX_INPUT_BYTES
        table = b"station,value\n" + b"A,1.50\n" * (size // 7 - 2)
        for raw, path, text in (
            (scan_of(size), self.PDF, "Title"),
            (table.ljust(size, b"7"), "/read/CSV/utf-8/absent", "A 1.50"),
        ):
            with self.subTest(path):
                self.assertEqual(size, len(raw))
                report = self.read(raw, path)
                self.assertEqual("ok", report["status"])
                self.assertIn(text, report["text"])

    def test_too_large_and_unfinished_files_are_refused(self):
        for length, body, status in (
            (extractor.MAX_INPUT_BYTES + 1, b"", 413),
            (2, b"x", 400),
        ):
            with self.subTest(length=length):
                client = http.client.HTTPConnection(
                    "127.0.0.1", self.port, timeout=60
                )
                self.addCleanup(client.close)
                client.putrequest("POST", self.PDF)
                client.putheader("Content-Length", str(length))
                client.endheaders(body)
                client.sock.shutdown(socket.SHUT_WR)
                self.assertEqual(status, client.getresponse().status)
