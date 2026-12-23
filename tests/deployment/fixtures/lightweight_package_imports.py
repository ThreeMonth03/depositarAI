"""Check that package initialization leaves implementation modules unloaded."""

import importlib
import sys


def main():
    root, *packages = sys.argv[1:]
    sys.path.insert(0, root + "/src")
    for name in packages:
        importlib.import_module(name)
    importlib.import_module("depositarai.serialization")
    importlib.import_module("depositarai.secrets")
    source_modules = {
        name for name in sys.modules if name.partition(".")[0] == "depositarai"
    }
    light = {
        "depositarai.private_files",
        "depositarai.secrets",
        "depositarai.serialization",
    }
    allowed = set(packages) | light
    assert set(packages) <= source_modules <= allowed, sorted(source_modules)
    assert "depositarai.operations.config" not in sys.modules
    assert "depositarai.transport.http" not in sys.modules
    assert "depositarai.operations.shared.private_io" not in sys.modules
    heavy = {
        "fastapi",
        "django",
        "rest_framework",
        "adrf",
        "requests",
        "torch",
        "numpy",
        "transformers",
        "huggingface_hub",
        "ollama",
        "pydantic",
        "httpx",
    }
    assert not any(name.partition(".")[0] in heavy for name in sys.modules), (
        "heavy dependency imported"
    )
    print("package imports are lightweight")


if __name__ == "__main__":
    main()
