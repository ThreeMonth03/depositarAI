"""Compile the staged search Python sources."""

from pathlib import Path


def main():
    roots = (Path("search"), Path("deploy/docker"))
    files = [
        Path("scripts/read_env.py"),
        Path("scripts/search_dictionary_permissions.py"),
        Path("scripts/search_model_source.py"),
        Path("scripts/validate_catalog_compose.py"),
    ]
    for root in roots:
        files.extend(root.rglob("*.py"))
    for path in sorted(set(files)):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    print("Search Python syntax checks passed.")


if __name__ == "__main__":
    main()
