"""Exercise the storage worker with stalled and failing reads."""

import signal

import pytest

from depositarai.operations.shared.bounded_io import bounded_io


def test_a_stuck_or_failing_storage_read_does_not_hang():
    def fail():
        raise OSError("synthetic storage failure")

    with pytest.raises(TimeoutError):
        bounded_io(signal.pause, timeout=0.1)
    with pytest.raises(OSError):
        bounded_io(fail, timeout=5)
