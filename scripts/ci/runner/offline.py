"""Run an offline fixture step without granting namespace capabilities."""

import ctypes
import errno
import os
import socket
import sys

ALLOW = 0x7FFF0000
DENY = 0x00050000 | errno.EPERM
NOT_EQUAL = 1
USAGE = "usage: python3 -m scripts.ci.runner.offline COMMAND [ARGUMENT...]"


class ArgumentComparison(ctypes.Structure):
    _fields_ = [
        ("argument", ctypes.c_uint),
        ("operator", ctypes.c_int),
        ("value", ctypes.c_uint64),
        ("unused", ctypes.c_uint64),
    ]


def restrict_sockets() -> None:
    # systemd in the CI image already depends on libseccomp2. The filter
    # survives exec and retains Unix sockets used by local fixtures.
    library = ctypes.CDLL("libseccomp.so.2")
    library.seccomp_init.argtypes = [ctypes.c_uint32]
    library.seccomp_init.restype = ctypes.c_void_p
    library.seccomp_release.argtypes = [ctypes.c_void_p]
    library.seccomp_load.argtypes = [ctypes.c_void_p]
    library.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(ArgumentComparison),
    ]
    context = library.seccomp_init(ALLOW)
    if not context:
        raise RuntimeError("Could not initialize the fixture socket filter")
    try:
        number = library.seccomp_syscall_resolve_name(b"socket")
        comparison = ArgumentComparison(0, NOT_EQUAL, socket.AF_UNIX, 0)
        if library.seccomp_rule_add_array(
            context, DENY, number, 1, ctypes.byref(comparison)
        ) or library.seccomp_load(context):
            raise RuntimeError("Could not load the fixture socket filter")
    finally:
        library.seccomp_release(context)


def main(argv: list[str]) -> None:
    """Replace this process with the command after loading the filter."""
    if not argv:
        print(USAGE, file=sys.stderr)
        raise SystemExit(2)
    restrict_sockets()
    try:
        os.execvp(argv[0], argv)
    except OSError as error:
        raise SystemExit(
            f"offline: cannot run {argv[0]}: {error.strerror}"
        ) from None


if __name__ == "__main__":
    main(sys.argv[1:])
