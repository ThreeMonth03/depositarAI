"""Start a file extraction as root, whose user and group ID is 0."""

from unittest.mock import Mock, patch

from depositarai.operations.documents import extractor

IDENTITIES = ("getuid", "getgid", "geteuid", "getegid")
ROOT_CASES = (*IDENTITIES, "all")


def root_identity(case: str):
    """Answer 0 for one of the four IDs of the process, or for all."""
    return patch.multiple(
        extractor.os,
        **{
            name: Mock(return_value=0 if case in (name, "all") else 1001)
            for name in IDENTITIES
        },
    )
