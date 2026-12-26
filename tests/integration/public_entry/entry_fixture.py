"""Materialize the admission renderer's assets in a disposable test project."""

import os
from contextlib import ExitStack, contextmanager
from socket import socket

from depositarai import private_io
from tests.support import public_entry_modes as modes
from tests.support.public_entry_antibot import INGRESS
from tests.support.public_entry_compose import render_public_entry


@contextmanager
def reserve_port():
    """Hold a listener number until a launcher that needs it can bind."""
    with socket() as listener:
        listener.bind(("127.0.0.1", 0))
        yield listener


def stage_entry(config):
    """Write only the assets and state directories used by the fixture."""
    rendered = render_public_entry(config)
    with ExitStack() as stack:
        root = private_io.open_directory(config.state_root)
        stack.callback(os.close, root)
        output = private_io.open_child_directory(
            root, "public-entry", create=True
        )
        stack.callback(os.close, output)
        for name, text in rendered["assets"].items():
            private_io.write_file(
                output, name, text.encode(), max_bytes=256 * 1024
            )
        for name in rendered["state_directories"]:
            os.close(
                private_io.open_child_directory(output, name, create=True)
            )
    if config.tightened_quotas:
        modes.initialize(config.state_root)
    return rendered["compose"]


def isolate_entry(compose):
    """Use only the networks supplied by the disposable project."""
    services = compose["services"]
    services["public-entry"].pop("ports", None)
    services["public-edge"].pop("ports", None)
    services["public-edge"]["networks"].pop(INGRESS, None)
    compose["networks"].pop(INGRESS, None)
    return services


def with_redis_acl_user(script, rule):
    """Add a narrowly scoped test user after the gateway ACL is written."""
    marker = "unset password digest\n"
    if script.count(marker) != 1:
        raise AssertionError("fixture quota Redis ACL initialization changed")
    user = f"printf '{rule}\\n' \"$digest\" >> /tmp/users.acl\n"
    return script.replace(marker, user + marker)
