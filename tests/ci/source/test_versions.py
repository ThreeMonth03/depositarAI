"""Check that each version has one home, and compare the needed copies."""

import json
import re
import subprocess
from collections import Counter
from pathlib import PurePosixPath

import pytest
import tomllib
import yaml

from depositarai.operations import dockerfile
from depositarai.operations.shared.paths import repository_root
from tests.support.tool_versions import tool_versions

ROOT = repository_root()
TOOLS = "scripts/ci/install/tools.env"
PYTHON_VERSIONS = "dependencies/pyproject.toml"
ECOSYSTEMS = {
    "Dockerfile": "docker",
    "action.yml": "github-actions",
    "action.yaml": "github-actions",
    "package-lock.json": "npm",
}


def git_files(*patterns):
    listing = ["git", "ls-files", "--", *patterns]
    return subprocess.check_output(listing, cwd=ROOT, text=True).splitlines()


def tracked(pattern):
    return git_files(f":(glob)**/{pattern}")


def repeated(text, tools):
    """Name the tools whose version or hash a text contains."""
    versions = {
        name: value
        for name, value in tools.items()
        if name.endswith(("_version", "_sha256"))
    }
    return [
        name
        for name, value in versions.items()
        if re.search(rf"(?<![\d.]){re.escape(value)}(?!\d|\.\d)", text)
    ]


def test_only_tools_env_names_the_version_of_a_tool():
    tools = tool_versions()
    scope = (".github", "scripts/ci", "deploy/docker/ci", "Makefile")
    paths = git_files(*scope, f":!{TOOLS}", ":!*-allowlist.json")
    text = {path: (ROOT / path).read_text(errors="replace") for path in paths}
    assert not {p: r for p, t in text.items() if (r := repeated(t, tools))}
    assert repeated("uv 0.1.2, not 50.1.2.3", {"uv_version": "0.1.2"})
    assert not repeated("uv 50.1.2, 0.1.2.3", {"uv_version": "0.1.2"})
    for name in ("python", "node"):
        assert re.fullmatch(r"\d+\.\d+\.\d+", tools[f"{name}_version"])


def test_only_the_lock_names_the_version_of_a_python_package():
    lock = tomllib.loads((ROOT / "dependencies/uv.lock").read_text())
    locked = Counter(package["name"] for package in lock["package"])
    assert not [name for name, count in locked.items() if count > 1]
    tools = {name.partition("_version")[0] for name in tool_versions()}
    assert not {name.replace("_", "-") for name in tools} & locked.keys()
    for path in {*tracked("pyproject.toml")} - {PYTHON_VERSIONS}:
        assert "==" not in (ROOT / path).read_text(), path


def package_list_errors(text, profile, sign):
    """Check one section of a list in scripts/ci/install/os-packages/."""
    body = text.partition(f"[{profile}]\n")[2].partition("\n[")[0]
    lines = [line for line in body.splitlines() if line and line[0] != "#"]
    if profile == "ci" and not re.fullmatch(
        r"snapshot=\d{8}T\d{6}Z", lines.pop(0)
    ):
        yield "no snapshot date"
    pattern = rf"([a-z0-9][a-z0-9_.+-]*){sign}\d[\w.+:~-]*"
    found = [re.fullmatch(pattern, line) for line in lines]
    names = [match[1] for match in found if match]
    if not names or None in found:
        yield f"not every line is name{sign}version"
    if len({*names}) < len(names):
        yield "a package is there twice"
    if profile == "ci" and "ca-certificates" not in names:
        yield "the installer needs ca-certificates for HTTPS"


@pytest.mark.parametrize(
    ("name", "profile", "sign"),
    [
        ("alpine", "redis", ">="),
        ("alpine", "nginx", ">="),
        ("bookworm", "runtime", ">="),
        ("noble", "ci", "="),
        ("noble", "runtime", ">="),
    ],
)
def test_system_packages_have_a_version(name, profile, sign):
    path = f"scripts/ci/install/os-packages/{name}.packages"
    text = (ROOT / path).read_text()
    assert not list(package_list_errors(text, profile, sign))


def test_a_system_package_without_a_version_or_twice_is_an_error():
    lines = "ca-certificates=2026\ncurl=8.5\n"
    good = f"[ci]\nsnapshot={'20261217'}T000000Z\n{lines}"
    assert not list(package_list_errors(good, "ci", "="))
    for old, new in (
        ("curl=8.5", "curl"),
        ("curl=8.5", "curl=8.5\ncurl=8.6"),
        ("ca-certificates=2026\n", ""),
        ("T000000Z", ""),
    ):
        changed = good.replace(old, new)
        assert len(list(package_list_errors(changed, "ci", "="))) == 1


def test_an_action_has_the_same_commit_everywhere():
    text = "\n".join(
        (ROOT / path).read_text()
        for name in ("*.yml", "*.yaml")
        for path in {*tracked(name)}
    )
    pattern = r"""uses:\s+["']?([\w.-]+/[\w.-]+)[^@\s]*@(\w+)"""
    used = {*re.findall(pattern, text.lower())}
    assert len(used) > 5
    assert len(used) == len({action for action, _ in used})


def test_the_paths_of_the_python_checks_exist():
    tool = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]
    types = tool["basedpyright"]
    included = tool["coverage"]["report"]["include"]
    for path in (*types["include"], *types["strict"], *included):
        assert git_files(f":(glob){path}"), path


def test_images_and_tools_have_the_same_version():
    tools = tool_versions()
    found = {
        (path, name, version)
        for path in tracked("Dockerfile")
        for name, version in re.findall(
            r"(?m)^FROM \S*\b(python|node|uv):(\d[\d.]*)",
            (ROOT / path).read_text(),
        )
    }
    values = "deploy/charts/observability/values.yaml"
    images = yaml.safe_load((ROOT / values).read_text())["images"]
    for name in ("alloy", "loki", "prometheus"):
        version = re.search(r":v?(\d[\d.]*)", images[name])[1]
        found.add((values, name, version))
    assert {name for _, name, _ in found} >= {"python", "node", "uv"}
    assert found == {
        (path, name, tools[f"{name}_version"]) for path, name, _ in found
    }


def test_ci_uses_the_extractors_jdk():
    def jdk(name):
        return dockerfile.base(
            f"deploy/docker/{name}/Dockerfile", "temurin-base"
        )

    assert jdk("ci") == jdk("extractor")
    major = jdk("extractor").split(":")[1].split("-")[0]
    source = (ROOT / "deploy/docker/extractor/Dockerfile").read_text()
    assert re.findall(r"\bjavac --release (\d+)\b", source) == [major]


def test_playwright_image_matches_the_locked_test_runner():
    image = dockerfile.base("deploy/docker/ci/Dockerfile", "playwright-base")
    repository, _, tag = image.partition(":")
    assert repository == "mcr.microsoft.com/playwright"
    version = re.fullmatch(r"v(\d+\.\d+\.\d+)-noble@sha256:.*", tag)[1]
    project = json.loads((ROOT / "web/package.json").read_text())
    assert project["devDependencies"]["@playwright/test"] == version
    packages = json.loads((ROOT / "web/package-lock.json").read_text())
    for name in ("@playwright/test", "playwright", "playwright-core"):
        entry = packages["packages"][f"node_modules/{name}"]
        assert entry["version"] == version
        assert entry["integrity"].startswith("sha512-")

    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
    assert "playwright" in config["multi-ecosystem-groups"]
    members = {
        item["package-ecosystem"]: item["patterns"]
        for item in config["updates"]
        if item.get("multi-ecosystem-group") == "playwright"
    }
    assert members == {"npm": ["@playwright/test"], "docker": [repository]}


def test_dependabot_updates_every_folder_with_pins():
    config = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
    updated = {
        (update["package-ecosystem"], folder)
        for update in config["updates"]
        for folder in update.get("directories", [update.get("directory")])
    }
    for name, ecosystem in ECOSYSTEMS.items():
        for path in tracked(name):
            folder = str(PurePosixPath("/", path).parent)
            assert (ecosystem, folder) in updated, path


def test_the_model_images_have_update_groups_of_their_own():
    updates = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
    first = {}
    for update in updates["updates"]:
        name, group = next(iter(update["groups"].items()))
        first[name] = set(group["patterns"])
    folders = [
        ROOT / "deploy/docker" / name for name in ("ollama", "reranker")
    ]
    bases = {
        image.split(":")[0]
        for folder in folders
        for image in re.findall(
            r"^FROM (\S+)@", (folder / "Dockerfile").read_text(), re.M
        )
    }
    assert first["models"] == bases - {"ghcr.io/astral-sh/uv"}
    project = tomllib.loads((ROOT / "dependencies/pyproject.toml").read_text())
    packages = {
        name: {
            re.split("[=;]", item)[0] for item in items if type(item) is str
        }
        for name, items in project["dependency-groups"].items()
    }
    alone = packages.pop("reranker") - set().union(*packages.values())
    assert first["reranker"] == alone
