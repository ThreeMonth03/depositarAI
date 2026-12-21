"""Check CI tool pins and the remaining hosted runtime setup steps."""

import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path
from string import Template

import tomllib
import yaml

from scripts.ci import install_policy, pin_policy

MANIFEST = Path("scripts/ci/tools.env")
PYTHON_PROJECT = Path("dependencies/pyproject.toml")
PYTHON_LOCK = Path("dependencies/uv.lock")
OBSERVABILITY_VALUES = Path("deploy/charts/observability/values.yaml")
OBSERVABILITY_VALIDATORS = {
    "alloy": "Alloy",
    "loki": "Loki",
    "prometheus": "promtool",
}
PIN_SCOPE = (".github", "scripts/ci", "deploy/docker/ci", "Makefile")
VERSIONS = ("node", "python")
VERSION_STEP = "bash scripts/ci/github-env.sh versions"
EXACT_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
DOWNLOAD = re.compile(r"\b(?:curl|wget|gh\s+release\s+download)\b")
DOCKER_RUNTIME = re.compile(
    r"(?im)^\s*FROM\s+(?:--platform=\S+\s+)?"
    r"(?:[^/\s]+/)*(python|node|uv)(?=[:@\s]|$)([^\s]*)"
)
REQUIREMENT_NAME = re.compile(r"^([a-zA-Z0-9_.-]+)\s*(?:\[[^]]*\])?")


def read_manifest(source):
    pins = {}
    for line in source.splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, value = line.split("=", 1)
            pins[name] = Template(value.strip('"')).substitute(pins)
    return pins


def duplicate_pins(source, pins):
    for key, pin in pins.items():
        if key.endswith("_sha256") and pin.lower() in source.lower():
            yield key
        if key.endswith("_version") and re.search(
            rf"(?<!\d)(?<!\d\.){re.escape(pin)}(?!\d|\.\d)", source
        ):
            yield key


def normalized_package_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def project_package_pins(project):
    metadata = project.get("project", {})
    uv = project.get("tool", {}).get("uv", {})
    requirements = (
        metadata.get("dependencies", ()),
        *metadata.get("optional-dependencies", {}).values(),
        *project.get("dependency-groups", {}).values(),
        project.get("build-system", {}).get("requires", ()),
        uv.get("constraint-dependencies", ()),
        uv.get("build-constraint-dependencies", ()),
        uv.get("override-dependencies", ()),
    )
    for group in requirements:
        for requirement in group:
            if not isinstance(requirement, str):
                # Included groups are already checked in their own entries.
                continue
            requirement = requirement.strip()
            name = REQUIREMENT_NAME.match(requirement)
            if name is None:
                continue
            specifiers = requirement[name.end() :].partition(";")[0].strip()
            if specifiers.startswith("@"):
                continue
            if any(
                re.fullmatch(r"={2,3}\s*[^*\s]+", specifier.strip())
                for specifier in specifiers.strip("()").split(",")
            ):
                yield normalized_package_name(name[1])


def python_pin_errors(pins, project, lock):
    declared = set(project_package_pins(project))
    locked = {
        normalized_package_name(package["name"])
        for package in lock.get("package", ())
    }
    for key in pins:
        if not key.endswith("_version"):
            continue
        name = normalized_package_name(key.removesuffix("_version"))
        sources = [
            str(path)
            for path, names in (
                (PYTHON_PROJECT, declared),
                (PYTHON_LOCK, locked),
            )
            if name in names
        ]
        if sources:
            yield (
                f"{MANIFEST}: {key} duplicates a Python package pin in "
                f"{', '.join(sources)}. Keep the Python dependency pin there."
            )


def workflow_steps(path, source):
    if path.suffix not in {".yml", ".yaml"}:
        return
    if path.parent == Path(".github/workflows"):
        for job in yaml.safe_load(source)["jobs"].values():
            yield job.get("steps", [])
    elif (
        path.parent.is_relative_to(".github/actions") and path.stem == "action"
    ):
        action = yaml.safe_load(source)["runs"]
        if action["using"] == "composite":
            yield action["steps"]


def exact_version(value):
    return (
        isinstance(value, str) and EXACT_VERSION.fullmatch(value) is not None
    )


def manifest_runtime_errors(pins):
    for tool in VERSIONS:
        key = f"{tool}_version"
        if not exact_version(pins.get(key)):
            yield f"{MANIFEST}: {key} must be X.Y.Z"


def runtime_inputs(step, versions_available, *, allow_literal):
    inputs = step.get("with", {})
    for tool in VERSIONS:
        key = f"{tool}-version"
        expression = f"${{{{ steps.ci-tools.outputs.{tool} }}}}"
        setup = step.get("uses", "").startswith(f"actions/setup-{tool}@")
        if not setup and key not in inputs:
            continue
        value = inputs.get(key)
        if versions_available and value == expression:
            continue
        if allow_literal:
            if not exact_version(value):
                yield f"{key} must be X.Y.Z or use a manifest step output"
        else:
            yield f"{key} must use {expression} from the manifest step"


def workflow_runtime_errors(steps, *, allow_literal=False):
    versions_available = False
    for step in steps:
        yield from runtime_inputs(
            step, versions_available, allow_literal=allow_literal
        )
        if step.get("id") == "ci-tools":
            versions_available = (
                step.get("run", "").strip() == VERSION_STEP
                and step.get("shell", "bash") == "bash"
                and not {"if", "continue-on-error", "working-directory"}
                & step.keys()
            )


def runtime_errors(source, pins):
    for match in DOCKER_RUNTIME.finditer(source):
        tool, image_suffix = match.groups()
        tag = image_suffix.removeprefix(":").split("@")[0]
        version = tag.split("-")[0]
        if version != pins[f"{tool}_version"]:
            yield f"{tool} base version must match {MANIFEST}"


def observability_errors(source, pins):
    images = yaml.safe_load(source)["images"]
    for component, tool in OBSERVABILITY_VALIDATORS.items():
        image = images.get(component, "").split("@", 1)[0]
        tag = image.rsplit("/", 1)[-1].partition(":")[2].removeprefix("v")
        if tag != pins[f"{component}_version"]:
            yield (
                f"{tool} version must match the chart's {component} image tag"
            )


def checks_duplicate_pins(path):
    # Reviewed exception data includes image identifiers with version tags.
    return path != MANIFEST and not (
        path.parent == MANIFEST.parent
        and (
            path.name.endswith("-allowlist.json")
            or path.name == "exception-registry.toml"
        )
    )


def tracked_files(*paths):
    raw = subprocess.check_output(["git", "ls-files", "-z", "--", *paths])
    return (Path(path) for path in raw.decode().split("\0") if path)


def project_location_errors(path, project):
    if path != PYTHON_PROJECT:
        for name in project_package_pins(project):
            yield f"{path}: {name} package pin belongs in {PYTHON_PROJECT}"


def tracked_project_errors():
    for path in tracked_files(":(glob)**/pyproject.toml"):
        yield from project_location_errors(
            path, tomllib.loads(path.read_text(encoding="utf-8"))
        )


def matches_path_parts(parts, pattern):
    """Match whole repository-relative paths, with recursive glob segments."""
    if not pattern:
        return not parts
    if pattern[0] == "**":
        if len(pattern) == 1:
            return bool(parts)
        return any(
            matches_path_parts(parts[index:], pattern[1:])
            for index in range(len(parts) + 1)
        )
    return (
        bool(parts)
        and fnmatchcase(parts[0], pattern[0])
        and matches_path_parts(parts[1:], pattern[1:])
    )


def scope_errors(project, ruff, paths):
    tool = project["tool"]
    typecheck = tool["basedpyright"]
    scopes = {
        "basedpyright.include": typecheck["include"],
        "basedpyright.strict": typecheck["strict"],
        "coverage.include": tool["coverage"]["report"]["include"],
        "ruff.per-file-ignores": ruff["lint"]["per-file-ignores"],
        "ruff.per-file-target-version": ruff["per-file-target-version"],
    }
    for scope, patterns in scopes.items():
        for pattern in patterns:
            parts = Path(pattern).parts
            if not any(
                matches_path_parts(path.parts, parts)
                or matches_path_parts(path.parts, (*parts, "**"))
                for path in paths
            ):
                yield f"{scope}: {pattern!r} matches no tracked file"


def repository_errors():
    yield from install_policy.repository_errors(Path.cwd())
    yield from pin_policy.repository_errors(Path.cwd())
    pins = read_manifest(MANIFEST.read_text())
    yield from manifest_runtime_errors(pins)
    yield from python_pin_errors(
        pins,
        tomllib.loads(PYTHON_PROJECT.read_text(encoding="utf-8")),
        tomllib.loads(PYTHON_LOCK.read_text(encoding="utf-8")),
    )
    yield from tracked_project_errors()
    yield from scope_errors(
        tomllib.loads(Path("pyproject.toml").read_text()),
        tomllib.loads(Path("ruff.toml").read_text()),
        [path for path in tracked_files() if path.is_file()],
    )
    for path in tracked_files(*PIN_SCOPE):
        source = path.read_text(errors="replace")
        if checks_duplicate_pins(path):
            for key in duplicate_pins(source, pins):
                yield f"{path}: duplicate {key}. Keep it in {MANIFEST}."
        for steps in workflow_steps(path, source):
            for error in workflow_runtime_errors(steps):
                yield f"{path}: {error}"
    for path in tracked_files(":(glob)deploy/docker/**/Dockerfile"):
        for error in runtime_errors(path.read_text(), pins):
            yield f"{path}: {error}"

    for error in observability_errors(OBSERVABILITY_VALUES.read_text(), pins):
        yield f"{OBSERVABILITY_VALUES}: {error}"


if __name__ == "__main__":
    errors = list(repository_errors())
    if errors:
        raise SystemExit("\n".join(errors))
