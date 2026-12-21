"""Exercise an unexpected pass under the repository's pytest config."""

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.xfail(reason="intentional strict-xfail probe")
def test_unexpected_pass():
    pass
