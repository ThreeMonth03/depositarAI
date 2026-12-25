"""Keep every folder of a path open, and notice when one is replaced."""

import os
from contextlib import ExitStack

from depositarai.private_files import DIRECTORY, directory_identity


class PinnedDirectories(ExitStack):
    """Hold the folders from `/` downwards. Raise `changed` for the caller."""

    def __init__(self, changed: Exception):
        super().__init__()
        self.changed = changed
        self.links = []
        self.fds = []
        self._hold(os.open("/", DIRECTORY))

    def _hold(self, fd: int):
        self.callback(os.close, fd)
        self.fds.append(fd)

    def open(self, name: str, parent: int):
        """Open a folder inside a held one, without following a link.

        Return it with its state. The rules of the caller must use this state,
        because `verify` compares it. Call `verify` before or after them.
        """
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
        fd = os.open(name, DIRECTORY, dir_fd=parent)
        self._hold(fd)
        info = os.fstat(fd)
        seen = {directory_identity(before), directory_identity(info)}
        self.links.append((parent, name, fd, seen))
        return fd, info

    def verify(self):
        """Check that each name always led to the folder that is held."""
        for parent, name, fd, seen in self.links:
            opened = os.fstat(fd)
            named = os.stat(name, dir_fd=parent, follow_symlinks=False)
            now = {directory_identity(opened), directory_identity(named)}
            if len(seen | now) != 1:
                raise self.changed
