"""Exercise cache retention with real directories and Linux file locks."""

import fcntl
import os

import pytest

from scripts.ci import ci_cache, ci_image

pytestmark = pytest.mark.integration


def key(number):
    return f"{number:012x}" + "a" * 52 + "-" + "b" * 64 + "-" + "c" * 64


def environment(cache, number, age):
    path = cache / key(number)
    path.mkdir()
    (path / "inventory.json").write_text("{}")
    path.with_suffix(".lock").touch()
    os.utime(path, (age, age))
    return path


@pytest.mark.parametrize(("setting", "keep"), [(None, 8), ("2", 2)])
def test_evicts_in_lru_order(tmp_path, monkeypatch, capsys, setting, keep):
    if setting is None:
        monkeypatch.delenv("CI_IMAGE_CACHE_KEEP", raising=False)
    else:
        monkeypatch.setenv("CI_IMAGE_CACHE_KEEP", setting)
    current = environment(tmp_path, 0, 1)
    others = [
        environment(tmp_path, number, 100 - number)
        for number in range(9, 0, -1)
    ]
    ci_cache.evict(current)

    evicted = others[: 10 - keep]
    lines = capsys.readouterr().err.splitlines()
    assert [line.split()[2] for line in lines] == [
        p.name[:12] for p in evicted
    ]
    assert current.is_dir()
    assert all(path.is_dir() for path in others[10 - keep :])
    assert all(not path.exists() for path in evicted)
    assert all(not path.with_suffix(".lock").exists() for path in evicted)


def test_evicts_only_unlocked_environment_trees(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CI_IMAGE_CACHE_KEEP", "1")
    current = environment(tmp_path, 1, 101)
    held = environment(tmp_path, 2, 102)
    old = environment(tmp_path, 3, 103)
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    external = downloads / "data"
    external.write_text("keep")
    external.chmod(0o444)
    (tmp_path / key(4)).symlink_to(downloads, target_is_directory=True)
    nested = old / "nested"
    nested.mkdir()
    (nested / "file").write_bytes(b"cached")
    (nested / "target").symlink_to(external)
    ci_image.freeze(old)

    with held.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        ci_cache.evict(current)

    assert f"evicted {old.name[:12]} (" in capsys.readouterr().err
    assert current.is_dir()
    assert held.is_dir()
    assert held.with_suffix(".lock").is_file()
    assert not old.exists()
    assert (tmp_path / key(4)).is_symlink()
    assert external.read_text() == "keep"
    assert external.stat().st_mode & 0o777 == 0o444


def test_eviction_warns_on_symlink_lock(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CI_IMAGE_CACHE_KEEP", "1")
    current = environment(tmp_path, 1, 2)
    old = environment(tmp_path, 2, 1)
    lock = old.with_suffix(".lock")
    lock.unlink()
    lock.symlink_to(current.with_suffix(".lock"))
    ci_cache.evict(current)

    assert f"warning: {old.name[:12]}:" in capsys.readouterr().err
    assert old.is_dir()
    assert lock.is_symlink()


@pytest.mark.parametrize("direct_run", [False, True])
def test_reuse_holds_the_lock_and_refreshes_recency(
    tmp_path, monkeypatch, direct_run
):
    current = environment(tmp_path, 1, 1)
    monkeypatch.setattr(
        ci_image, "environment_key", lambda _root: current.name
    )

    def check_lock(*_args, **_options):
        with (
            current.with_suffix(".lock").open("a") as lock,
            pytest.raises(BlockingIOError),
        ):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return ["true"]

    if direct_run:
        monkeypatch.setattr(ci_image, "run_command", check_lock)
        status = ci_image.run(tmp_path, tmp_path, "image", "lint", ["true"])
        assert status == 0
    else:
        with ci_image.provisioned_environment(tmp_path, tmp_path, "image"):
            check_lock()
    assert current.stat().st_mtime_ns > 10**9
