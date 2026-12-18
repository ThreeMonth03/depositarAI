import errno
import pathlib
import sys

target = pathlib.Path("/models/nested/model")
assert target.read_text() == sys.argv[1]
try:
    target.chmod(0o600)
except OSError as error:
    assert error.errno == errno.EROFS
else:
    raise AssertionError("writable mount")
