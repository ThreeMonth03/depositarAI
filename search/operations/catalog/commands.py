"""Run catalog commands with the existing text and private-output policy.

Callers retain command selection and authority checks. This runner inherits the
operator environment after removing catalog source and Compose overrides; its
stdout-only bound is separate from the binary runtime Docker client contract.
"""

from __future__ import annotations

import os
import subprocess


MAX_OUTPUT_BYTES = 4 * 1024**2


class BackendError(ValueError):
    """An invariant failed; never start the preserved preparation slot."""


def default_runner(repo_root):
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("SEARCH_", "COMPOSE_", "SOURCE_REVISION"))
    }

    def execute(argv, *, timeout, input_text=None):
        # Git outputs source blobs. Decode them without universal newlines.
        git = argv[0] == "git"
        result = subprocess.run(
            argv,
            cwd=repo_root,
            env=environment,
            timeout=timeout,
            check=False,
            text=not git,
            capture_output=True,
            input=input_text,
            stdin=subprocess.DEVNULL if input_text is None else None,
            umask=0o077,
        )
        if git:
            result.stdout = result.stdout.decode("utf-8")
            result.stderr = result.stderr.decode("utf-8", errors="replace")
        return result

    return execute


def command_output(runner, argv, *, timeout=30, input_text=None):
    options = {} if input_text is None else {"input_text": input_text}
    result = runner(argv, timeout=timeout, **options)
    if (
        result.returncode != 0
        or type(result.stdout) is not str
        or len(result.stdout.encode("utf-8")) > MAX_OUTPUT_BYTES
    ):
        raise BackendError(
            "catalog preparation command failed; inspect private evidence"
        )
    return result.stdout
