"""The tests of the k3s programs never wait for the disk."""

import os
import sqlite3
from unittest.mock import patch

import pytest


def flush(file):
    """Refuse a closed file as fsync does, but don't write anything."""
    os.fstat(file if isinstance(file, int) else file.fileno())


@pytest.fixture(autouse=True)
def quick_disk():
    # No test cuts the power, so no test can see what reached the disk. The
    # tests that check the order of the writes put their own fsync over this.
    connect = sqlite3.connect

    def open_database(*args, **options):
        database = connect(*args, **options)
        database.execute("PRAGMA synchronous = OFF")
        return database

    # With monkeypatch here, the changes that a test makes with it would end
    # after its other fixtures, and could stay in os.environ.
    with (
        patch.object(os, "fsync", flush),
        patch.object(sqlite3, "connect", open_database),
    ):
        yield
