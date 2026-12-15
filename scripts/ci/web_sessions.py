"""Start the website CI shared-session fixture."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

from scripts.ci.registry import pull_images
from search.operations.deployment import runtime_docker, session_store
from search.operations.shared import private_io


def start(root, project):
    # CI runners may lack a login runtime directory. Use the fixture's private
    # directory and keep the deployment owner, mode, and daemon checks.
    session_store.LOCK_ROOT = root / "runtime"
    session_store.LOCK_ROOT.mkdir(mode=0o700)
    (session_store.LOCK_ROOT / str(os.geteuid())).mkdir(mode=0o700)
    client = root / "docker-client"
    client.mkdir(mode=0o700)
    docker = runtime_docker.Docker(client, None)
    status = pull_images(
        (session_store.REDIS_IMAGE,),
        docker_command=docker.prefix,
        environment=docker.environment,
    )
    if status:
        raise SystemExit(status)
    fd = private_io.open_directory(root)
    try:
        store = SimpleNamespace(root=root, fd=fd)
        session_store.ensure(
            store, docker, project=project, pull_missing=False
        )
        session_store.ensure(
            store, docker, project=project, pull_missing=False
        )
    finally:
        os.close(fd)


if __name__ == "__main__":
    start(Path(sys.argv[1]), sys.argv[2])
