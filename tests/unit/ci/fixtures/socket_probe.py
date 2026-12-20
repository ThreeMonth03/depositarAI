"""Report the socket families and environment that a command receives."""

import errno
import os
import socket
import sys

for family in sys.argv[1:]:
    try:
        socket.socket(getattr(socket, family)).close()
    except OSError as error:
        print(family, errno.errorcode[error.errno])
    else:
        print(family, "allowed")
print("marker", os.environ.get("OFFLINE_PROBE_MARKER", "unset"))
