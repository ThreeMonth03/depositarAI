"""Pure process-start fingerprint shared by authenticated runtime proofs.

Callers own validation of the inspect rows, health, resources and authority.
This digest neither authorizes a runtime nor permits restarting its processes.

A runtime recovery may attest that recorded containers run new processes:
``successors`` then maps exactly that observed set of containers and
process starts to the fingerprint their records sealed. Every other
observation keeps its own fingerprint, so a further restart, another
container or another process start still differs from every record.
"""

from contextlib import contextmanager
import contextvars
import hashlib

from search.operations.shared import private_io


_SUCCESSORS = contextvars.ContextVar("process_successors", default=())


def observed_sha256(by_role):
    """Hash the processes the rows show, ignoring any attested successor."""
    return hashlib.sha256(
        private_io.canonical(
            {
                role: {
                    "pid": row["State"]["Pid"],
                    "started_at": row["State"]["StartedAt"],
                }
                for role, row in sorted(by_role.items())
            }
        )
    ).hexdigest()


def start_identity_sha256(by_role):
    """Hash role-to-inspect rows after the caller has validated them."""
    observed = observed_sha256(by_role)
    for entry in _SUCCESSORS.get():
        if entry["observed_sha256"] != observed:
            continue
        if entry["container_ids"] == {
            role: row["Id"] for role, row in by_role.items()
        }:
            return entry["sealed_sha256"]
    return observed


@contextmanager
def successors(entries):
    """Read attested successor processes as their sealed starts.

    :param entries: dicts with ``container_ids`` (role to container ID),
        ``observed_sha256`` and ``sealed_sha256``; the caller has
        validated them against a completed runtime recovery.
    """
    token = _SUCCESSORS.set(tuple(entries))
    try:
        yield
    finally:
        _SUCCESSORS.reset(token)
