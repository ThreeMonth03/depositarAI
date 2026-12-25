"""Import what each service of a built image needs.

The .dockerignore beside each Dockerfile decides which files are in it.
"""

import importlib
import json
import sys
from importlib.metadata import distributions
from pathlib import Path

ROLES = {
    "conversation": (
        "depositarai.api.conversation.app",
        "depositarai.api.conversation.conversation_backend",
        "depositarai.api.retrieval.engine",
        "depositarai.api.retrieval.retrieval_backend",
        "depositarai.api.retrieval.pipeline",
        "depositarai.operations.shared.check_models",
        "depositarai.operations.shared.runtime_probe",
        "depositarai.secrets",
    ),
    "web": (
        "depositarai.website_backend.app",
        "depositarai.website_backend.redis_sessions",
        "depositarai.website_backend.sessions",
        "depositarai.website_backend.upstream",
        "depositarai.trace.worker",
        "depositarai.private_io",
        "depositarai.secrets",
    ),
}
PACKAGE_ROOT = "/app"


def import_runtime(role):
    # This program runs isolated inside an image, where nothing installs /app.
    sys.path.insert(0, PACKAGE_ROOT)  # noqa: TID251
    importlib.import_module("depositarai.serialization")
    for name in ROLES[role]:
        importlib.import_module(name)

    installed = {
        distribution.metadata["Name"].lower()
        for distribution in distributions()
    }
    assert {"django", "djangorestframework", "adrf", "asgiref"} <= installed
    assert not {"fastapi", "starlette"} & installed, (
        "retired HTTP framework installed"
    )


def check_loaded_modules(modules, search_root):
    loaded = {
        name: module
        for name, module in modules.items()
        if name == "depositarai" or name.startswith("depositarai.")
    }
    for name, module in loaded.items():
        filename = getattr(module, "__file__", None)
        assert filename is not None, (
            "runtime package initializer missing: " + name
        )
        path = Path(filename).resolve()
        assert path.is_relative_to(search_root), (
            "module outside image source: " + name
        )
    return len(loaded)


def main(role):
    search_root = Path(PACKAGE_ROOT) / "depositarai"
    assert not any(Path("/dev").glob("nvidia*")), (
        "GPU exposed to CPU-only import probe"
    )
    import_runtime(role)
    loaded = check_loaded_modules(sys.modules, search_root)
    print(
        json.dumps(
            {
                "role": role,
                "imports": ROLES[role],
                "loaded_search_modules": loaded,
                "runtime_source": str(search_root),
                "status": "passed",
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main(sys.argv[1])
