import errno
import os
import resource
import sys

limit, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
assert 4096 < limit == hard < 128 * 1024
fd = os.open(sys.argv[1], os.O_WRONLY)
try:
    os.ftruncate(fd, limit)
    try:
        os.ftruncate(fd, limit + 1)
    except OSError as exc:
        assert exc.errno == errno.EFBIG
    else:
        raise AssertionError("missing file limit")
finally:
    os.close(fd)
