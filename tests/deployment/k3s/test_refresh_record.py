"""Let root use the refresh record only with the rights of its owner."""

import os
import runpy
from types import SimpleNamespace

import pytest

from depositarai.operations.deployment.refresh import record as refresh_record

ACCOUNT = SimpleNamespace(
    pw_name="refresh", pw_uid=1000, pw_gid=1000, pw_dir="/home/refresh"
)


def test_settings_without_environment_use_the_fallback_namespace(monkeypatch):
    monkeypatch.delenv("SITE_NAMESPACE", raising=False)
    module = runpy.run_path(refresh_record.__file__)
    assert module["NAMESPACE"] == "depositarai-shadow"


@pytest.mark.parametrize(
    ("restored", "expected"),
    [
        ({}, False),
        ({"rejected": "wrong"}, True),
        ({"rejected": "wrong", "restored_slot": "seed"}, True),
        ({"rejected": "wrong", "restored_slot": "0" * 16}, False),
    ],
)
def test_a_catalog_counts_as_restored_while_its_slot_serves(
    restored, expected
):
    state = {"active": {"slot": "seed"}, **restored}
    assert refresh_record.serves_restored(state) is expected


@pytest.fixture
def process(monkeypatch):
    """Stand in for the kernel, which lets only root change its rights."""
    now = {"uid": 0, "gid": 0, "groups": [0, 4]}

    def change(name):
        def apply(value):
            # Root's user ID has to come back first, and to go last.
            assert now["uid"] == 0 or (name, value) == ("uid", 0)
            now[name] = value

        return apply

    monkeypatch.setattr(os, "geteuid", lambda: now["uid"])
    monkeypatch.setattr(os, "getgroups", lambda: now["groups"])
    monkeypatch.setattr(os, "seteuid", change("uid"))
    monkeypatch.setattr(os, "setegid", change("gid"))
    monkeypatch.setattr(os, "setgroups", change("groups"))
    monkeypatch.setattr(
        os, "initgroups", lambda name, gid: change("groups")([name, gid])
    )
    monkeypatch.setattr(
        refresh_record.pwd, "getpwuid", {os.getuid(): ACCOUNT}.__getitem__
    )
    monkeypatch.setenv("HOME", "/root")
    return now


def test_root_has_only_the_rights_of_the_owner(process, tmp_path):
    before = dict(process)
    with (
        pytest.raises(OSError, match="refused"),
        refresh_record.as_owner(tmp_path),
    ):
        assert process == {
            "uid": 1000,
            "gid": 1000,
            "groups": ["refresh", 1000],
        }
        assert os.environ["HOME"] == "/home/refresh"
        raise OSError("refused")
    assert process == before
    assert os.environ["HOME"] == "/root"


def test_a_link_doesn_t_choose_the_account(process, tmp_path):
    link = tmp_path / "link"
    link.symlink_to("/")
    with refresh_record.as_owner(link):
        assert process["uid"] == 1000


def test_another_user_keeps_its_own_rights(process, tmp_path):
    process["uid"] = 1000
    with refresh_record.as_owner(tmp_path / "missing"):
        assert process["gid"] == 0
