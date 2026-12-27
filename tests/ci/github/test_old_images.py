"""Keep every published image that the site or CI may pull again."""

import json
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from scripts.ci.github import old_images
from scripts.ci.runner import ci_image

NOW = datetime(2026, 12, 22, tzinfo=timezone.utc)


def record(commit, days):
    return {"sha": commit, "created_at": stamp(days)}


def stamp(days):
    return (NOW - timedelta(days=days)).isoformat()


def version(number, days, *tags):
    return {
        "id": number,
        "name": f"digest-{number}",
        "created_at": stamp(days),
        "metadata": {"container": {"tags": list(tags)}},
    }


@pytest.mark.parametrize(
    ("records", "kept"),
    [
        # "b" was still live when the 30 days began.
        ([("a", 90), ("b", 60), ("c", 20), ("d", 1)], ["d", "c", "b"]),
        # Without a recent release, the site can still go back by one.
        ([("a", 90), ("b", 60), ("c", 50)], ["c", "b"]),
        # A rollback is a release too.
        ([("a", 50), ("b", 40), ("a", 35)], ["a", "b"]),
        ([("a", 50)], ["a"]),
    ],
)
def test_the_site_may_use_every_release_of_the_period(records, kept):
    rows = [record(*row) for row in records]
    assert old_images.releases_in_use(rows, NOW) == kept


def test_keep_recent_required_and_untagged_images():
    versions = [version(n, 18 - n, f"tag{n}") for n in range(12)]
    versions[1] = version(1, 17)
    old = old_images.removable_versions(versions, {"tag3"}, NOW)
    # The newest five are 7 to 11, and 5 and 6 are younger than 14 days.
    assert [row["id"] for row in old] == [4, 2, 0]


def test_the_signature_of_an_image_stays_and_goes_with_it():
    versions = [version(n, 18 - n, f"tag{n}") for n in range(8)]
    signatures = [version(10 + n, 18 - n, f"sha256-{n}") for n in range(8)]
    for row in versions:
        row["name"] = f"sha256:{row['id']}"
    old = old_images.removable_versions(
        [*signatures, *versions], {"tag1"}, NOW
    )
    # Signatures don't count among the newest five.
    assert [row["id"] for row in old] == [12, 2, 10, 0]


def test_recipes_cover_each_commit_since_the_oldest_release(tmp_path):
    def git(*arguments):
        identity = ("-c", "user.name=a", "-c", "user.email=a@example.test")
        return subprocess.run(
            ["git", *identity, *arguments],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "--quiet")
    module = tmp_path / "search/operations/recipe_hash.py"
    module.parent.mkdir(parents=True)
    # Without these files, the installed package would win.
    (tmp_path / "search/__init__.py").touch()
    (module.parent / "__init__.py").touch()
    ci = tmp_path / "scripts/ci/runner/ci_image.py"
    ci.parent.mkdir(parents=True)
    ci.write_text("def image_key(root): return 'ci-key'\n")
    commits = []
    for recipe in ("old", "released", "between", "newest"):
        if recipe == "between":
            # The package got its present name after this release.
            (tmp_path / "src").mkdir()
            git("mv", "search", "src/depositarai")
            module = tmp_path / "src/depositarai/operations/recipe_hash.py"
        module.write_text(
            f"def published_recipes():\n    return {{'web': '{recipe}'}}\n"
        )
        git("add", ".")
        git("commit", "--quiet", "-m", recipe)
        commits.append(git("rev-parse", "HEAD"))
    recipes = old_images.recipes_since([commits[3], commits[1]], tmp_path)
    assert recipes == {"web": {"released", "between", "newest"}}
    # Only a public tag keeps the oldest recipe, even with an annotated tag.
    git("tag", "-a", "v0.1.0", "-m", "release", commits[0])
    git("tag", "v0.2.0", commits[1])
    recipes = old_images.recipes_since([commits[3]], tmp_path)
    assert recipes["web"] == {"old", "released", "newest"}
    assert recipes["ci"] == {"ci-key"}
    versions = [version(n, 90 - n, f"tag{n}") for n in range(8)]
    versions[0] = version(0, 90, "old")
    versions[1] = version(1, 89, "v0.1.0")
    old = old_images.removable_versions(versions, recipes["web"], NOW)
    assert [v["id"] for v in old] == [2]
    # A record of a commit outside main stops the run.
    with pytest.raises(ValueError, match="is not in list"):
        old_images.recipes_since(["f" * 40], tmp_path)


@pytest.fixture
def github(monkeypatch):
    calls = []
    answers = {"deployments": [record("a" * 40, 1)]}

    def run(*command, **_):
        calls.append(command)
        if "DELETE" in command:
            return ""
        path = command[2]
        rows = answers["deployments"]
        if "/packages/" in path:
            tags = [f"tag{n}" for n in range(7)]
            if "depositarai-ci/" in path:
                tags[0] = ci_image.image_key(old_images.ROOT)
            rows = [version(n, 99 - n, tag) for n, tag in enumerate(tags)]
        return json.dumps([rows])

    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/name")
    monkeypatch.delenv("DELETE_OLD_IMAGES", raising=False)
    monkeypatch.setattr(old_images, "run", run)
    needed = {"web": {"tag1"}, "public-edge": {"tag1"}, "ci": set()}
    monkeypatch.setattr(old_images, "recipes_since", lambda _: needed)
    return calls, answers


def deleted(calls):
    return [command[-1] for command in calls if "DELETE" in command]


def test_it_deletes_only_when_it_is_told_to(github, monkeypatch, capsys):
    calls, _ = github
    old_images.main()
    assert deleted(calls) == []
    listed = capsys.readouterr().out
    assert "depositarai-web: 1 of 7 versions are old\n" in listed
    assert "digest-0" in listed
    monkeypatch.setenv("DELETE_OLD_IMAGES", "true")
    old_images.main()
    paths = deleted(calls)
    packages = "users/threemonth03/packages/container/depositarai-"
    assert f"{packages}web/versions/0" in paths
    assert f"{packages}ci/versions/1" in paths
    assert not any("public-edge" in path for path in paths)


def test_without_a_recorded_release_every_image_stays(github, monkeypatch):
    calls, answers = github
    answers["deployments"] = []
    monkeypatch.setenv("DELETE_OLD_IMAGES", "true")
    old_images.main()
    assert len(calls) == 1
