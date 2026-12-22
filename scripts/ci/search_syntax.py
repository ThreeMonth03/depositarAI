"""Compile the staged search Python sources."""

from pathlib import Path

ROOTS = ("search", "deploy/docker")
SCRIPTS = (
    "scripts/read_env.py",
    "scripts/search_dictionary_permissions.py",
    "scripts/search_model_source.py",
    "scripts/validate_catalog_compose.py",
)


def sources() -> set[Path]:
    files = {Path(script) for script in SCRIPTS}
    missing = [script for script in SCRIPTS if not Path(script).is_file()]
    for root in ROOTS:
        matches = {path for path in Path(root).rglob("*.py") if path.is_file()}
        if not matches:
            missing.append(root)
        files.update(matches)
    if missing:
        raise ValueError(f"No Python source in: {', '.join(missing)}")
    return files


def main():
    try:
        files = sources()
    except ValueError as error:
        raise SystemExit(str(error)) from error
    for path in sorted(files):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    print("Search Python syntax checks passed.")


if __name__ == "__main__":
    main()
