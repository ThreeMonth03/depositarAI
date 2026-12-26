"""Check that the nginx fixture mount contains all VM config dependencies."""

import shlex
from collections.abc import Iterator
from pathlib import Path
from shutil import copytree

import pytest

from tests.integration.public_entry.test_k3s_office import (
    local_config,
    render_front_proxy,
)


def test_vm_config_references_files_inside_the_mount(tmp_path):
    vm_dir = tmp_path.resolve() / "tls" / "vm"
    vm_dir.mkdir(parents=True)
    config = local_config(vm_dir, render_front_proxy(vm_dir, 29443), 18443)

    _check_mount(vm_dir, config)


def _directives(config: str) -> Iterator[tuple[str, str]]:
    tokens = shlex.shlex(config, posix=True, punctuation_chars=";{}")
    tokens.whitespace_split = True
    for token in tokens:
        if token in ("include", "js_import"):
            args = []
            for arg in tokens:
                if arg.startswith(";"):
                    break
                args.append(arg)
            assert args, token
            yield token, args[-1]


def _check_mount(root: Path, config: str, *, packaged: bool = False):
    root = root.resolve()
    pending = list(_directives(config))
    assert pending
    visited = set()
    while pending:
        directive, name = pending.pop()
        path = Path(name)
        if packaged and path.is_absolute():
            path = path.relative_to("/etc/nginx")
        # The pinned nginx base image supplies the first. The chart mounts
        # the others, and nginx accepts a pattern that matches no file.
        if packaged and path in (Path("mime.types"), Path("k3s/page-*.conf")):
            continue
        target = (root / path).resolve()
        assert target.is_relative_to(root), name
        assert target.is_file(), name
        if directive == "include" and target not in visited:
            visited.add(target)
            pending.extend(_directives(target.read_text()))


def test_packaged_entry_includes_only_mounted_files():
    root = Path("deploy/config/web-nginx").resolve()
    _check_mount(root, (root / "nginx.conf").read_text(), packaged=True)


def test_a_missing_nested_include_names_the_file(tmp_path):
    root = tmp_path / "nginx"
    copytree("deploy/config/web-nginx", root)
    (root / "website-static.conf").unlink()
    with pytest.raises(AssertionError, match=r"website-static\.conf"):
        _check_mount(root, (root / "nginx.conf").read_text(), packaged=True)
