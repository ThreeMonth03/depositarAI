"""Track commands and child processes in isolated website CI tests."""

#!
import json
import os
import sys
from pathlib import Path

root = Path(os.environ["DEPOSITAR_WEB_CI_TEST_ROOT"])
mode = os.environ["DEPOSITAR_WEB_CI_TEST_MODE"]
suite = os.environ["DEPOSITAR_WEB_CI_TEST_SUITE"]
arguments = sys.argv[1:]


def record(kind):
    with (root / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps([kind, arguments]) + "\n")
