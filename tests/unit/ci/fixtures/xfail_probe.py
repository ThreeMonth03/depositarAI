"""Exercise an unexpected pass under the repository's pytest config."""

import pytest


@pytest.mark.xfail(reason="intentional strict-xfail probe")
def test_unexpected_pass():
    pass
