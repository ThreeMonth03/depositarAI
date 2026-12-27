"""Check mounted nginx files and the headers that survive their includes."""

import shlex
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from shutil import copytree
from unittest.mock import patch

import pytest

from depositarai.operations.deployment import entry_settings, tls
from tests.integration.public_entry.test_front_proxy_path import (
    PUBLIC_ORIGIN,
    local_config,
    render_front_proxy,
)

WEBSITE = Path("deploy/config/web-nginx")
HEADERS = ("add_header", "proxy_set_header")


def test_proxy_config_references_files_inside_the_mount(tmp_path):
    proxy_dir = tmp_path.resolve() / "tls" / "vm"
    proxy_dir.mkdir(parents=True)
    config = local_config(
        proxy_dir, render_front_proxy(proxy_dir, 29443), 18443
    )

    _check_mount(proxy_dir, config)


def _directives(config: str) -> Iterator[list[str]]:
    tokens = shlex.shlex(config, posix=True, punctuation_chars=";{}")
    tokens.whitespace_split = True
    tokens.commenters = ""
    words = []
    for token in tokens:
        if token.startswith("#") and not words:
            comment = tokens.instream.readline().split()
            if token == "#" and comment[:1] == ["drops"]:
                yield comment
        elif token and not token.strip(";{}"):
            for end in token:
                yield [*words, end]
                words.clear()
        else:
            words.append(token)
    assert not words


def _expand(root: Path, config: str, source: str, ancestors=()):
    for words in _directives(config):
        if words[0] not in ("include", "js_import"):
            yield source, words
            continue
        name = words[-2]
        path = Path(name)
        if path.is_absolute() and path.is_relative_to("/etc/nginx"):
            path = path.relative_to("/etc/nginx")
        # The base image supplies mime.types. The chart mounts optional pages.
        if path in (Path("mime.types"), Path("k3s/page-*.conf")):
            continue
        target = (root / path).resolve()
        assert target.is_relative_to(root), name
        assert target.is_file(), name
        if words[0] == "include":
            assert target not in ancestors, name
            yield from _expand(
                root, target.read_text(), path.name, (*ancestors, target)
            )


@dataclass
class Block:
    place: str
    headers: dict[str, dict[str, str]] = field(default_factory=dict)
    drops: dict[str, set[str]] = field(default_factory=dict)
    children: list["Block"] = field(default_factory=list)
    inherit: str = ""

    def check(self, inherited: dict[str, dict[str, str]], mode="on"):
        mode = self.inherit or mode
        effective = inherited.copy()
        if mode == "off":
            self.headers.setdefault("add_header", {})
        for directive, local in self.headers.items():
            parent = inherited.get(directive, {})
            if directive == "add_header" and mode == "merge":
                local = parent | local
            missing = parent.keys() - local.keys()
            allowed = self.drops.get(directive, set())
            lost = sorted(missing - allowed)
            assert not lost, (
                f"{self.place} replaces {directive} and loses "
                + ", ".join(f"{name} from {parent[name]}" for name in lost)
            )
            assert allowed == missing, f"stale drops in {self.place}"
            effective[directive] = local
        for child in self.children:
            child.check(effective, mode)


def _check_mount(root: Path, config: str, source="nginx.conf"):
    stack = [Block(source)]
    for file, words in _expand(root.resolve(), config, source):
        block = stack[-1]
        if words[-1] == "{":
            child = Block(f"{file} {' '.join(words[:-1])}")
            block.children.append(child)
            stack.append(child)
        elif words == ["}"]:
            stack.pop()
        elif words[0] == "add_header_inherit":
            block.inherit = words[1]
        elif words[0] in HEADERS:
            names = block.headers.setdefault(words[0], {})
            names[words[1]] = f"{file} ({block.place})"
        elif words[0] == "drops":
            _, directive, *names = words
            reason = names.index("because")
            assert reason and names[reason + 1 :], block.place
            block.drops.setdefault(directive, set()).update(names[:reason])
    assert len(stack) == 1, stack[-1].place
    stack[0].check({})


def test_packaged_entry_includes_only_mounted_files():
    _check_mount(WEBSITE, (WEBSITE / "nginx.conf").read_text())


def test_rendered_listeners_keep_inherited_headers(tmp_path):
    policy = entry_settings.K3sEntryPolicy(PUBLIC_ORIGIN, tmp_path)
    with patch.object(tls, "certificate_serial", return_value="AA"):
        assets = entry_settings.render(
            policy,
            dns_service_ip="203.0.113.53",
            internal_cidrs=["203.0.113.0/25"],
            front_machine_peer="192.0.2.7",
            client_fingerprints=["a" * 64],
        )
    _check_mount(
        WEBSITE, assets["gatewaySettings"]["active.conf"], "active.conf"
    )
    for section, name in (
        ("entrySettings", "antibot-nginx.conf"),
        ("officeOriginSettings", "nginx.conf"),
    ):
        root = tmp_path / section
        root.mkdir()
        files = assets[section]
        for filename, content in files.items():
            (root / filename).write_text(content)
        _check_mount(root, local_config(root, files[name], 18443), name)


def test_a_missing_nested_include_names_the_file(tmp_path):
    root = tmp_path / "nginx"
    copytree(WEBSITE, root)
    (root / "website-static.conf").unlink()
    with pytest.raises(AssertionError, match=r"website-static\.conf"):
        _check_mount(root, (root / "nginx.conf").read_text())
