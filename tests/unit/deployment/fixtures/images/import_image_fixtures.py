import builtins
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main():
    sys.path.insert(0, sys.argv[1])

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "fixture import performed filesystem or process IO"
        )

    subprocess.Popen = forbidden
    subprocess.run = forbidden
    tempfile.TemporaryDirectory = forbidden
    tempfile.mkdtemp = forbidden
    builtins.open = forbidden
    io.open = forbidden
    Path.open = forbidden
    Path.mkdir = forbidden
    os.open = forbidden
    os.mkdir = forbidden
    from tests.unit.deployment.images import fixtures as image_fixtures

    assert image_fixtures.ImageStagingFixture.__bases__ == (object,)
    for name in sys.modules:
        assert name != "unittest" and not name.startswith("unittest."), name
        if name.startswith("tests."):
            assert not any(
                part.startswith("test_") for part in name.split(".")
            ), name


if __name__ == "__main__":
    main()
