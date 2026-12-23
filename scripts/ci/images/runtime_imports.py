"""Check role-specific imports and layout in a built image."""

import importlib
import json
import sys
from importlib.metadata import distributions
from pathlib import Path

ROLES = {
    "conversation": (
        "depositarai.api.conversation.app",
        "depositarai.api.conversation.worker",
        "depositarai.api.retrieval.engine",
        "depositarai.api.retrieval.worker",
        "depositarai.api.retrieval.pipeline",
        "depositarai.operations.shared.runtime_probe",
        "depositarai.secrets",
    ),
    "web": (
        "depositarai.website_backend.app",
        "depositarai.website_backend.redis_sessions",
        "depositarai.website_backend.sessions",
        "depositarai.website_backend.upstream",
        "depositarai.trace.worker",
        "depositarai.operations.shared.private_io",
        "depositarai.secrets",
    ),
}
PACKAGE_ROOT = "/app"


def check_common_files(search_root):
    assert search_root.is_dir() and not search_root.is_symlink(), (
        "missing image package"
    )
    for relative in (
        "quality",
        "operations/catalog",
        "operations/documents",
        "operations/metadata_sync",
        "operations/cli.py",
        "catalog/build",
    ):
        path = search_root / relative
        assert not (path.exists() or path.is_symlink()), (
            "offline code in runtime image"
        )


def check_reranker_files(search_root):
    for relative in ("api", "website_backend", "operations", "transport"):
        path = search_root / relative
        assert not (path.exists() or path.is_symlink()), (
            "unrelated code in reranker image"
        )


def check_conversation_files(search_root):
    for relative in ("trace", "website_backend"):
        path = search_root / relative
        assert not (path.exists() or path.is_symlink()), (
            "non-API files in query image"
        )
    operations = search_root / "operations"
    allowed = {
        "__init__.py",
        "shared",
        "shared/__init__.py",
        "shared/runtime_probe.py",
    }
    for path in operations.rglob("*"):
        assert not path.is_symlink(), "linked operator code in query image"
        assert path.relative_to(operations).as_posix() in allowed, (
            "operator code in query image"
        )


def check_web_files(search_root):
    assert not (search_root.parent / "web-dist").exists(), (
        "static assets belong to the frontend image"
    )
    for relative in (
        "model_policy.py",
        "scope.py",
        "api/retrieval/results.py",
        "api/conversation/app.py",
        "api/conversation/worker.py",
    ):
        path = search_root / relative
        assert not (path.exists() or path.is_symlink()), (
            "unrelated code in web image"
        )
    allowed_private_io = {
        "__init__.py",
        "shared",
        "shared/__init__.py",
        "shared/private_io.py",
    }
    for path in (search_root / "operations").rglob("*"):
        assert not path.is_symlink(), "linked operator code in web image"
        assert (
            path.relative_to(search_root / "operations").as_posix()
            in allowed_private_io
        ), "unrelated operator code in web image"
    allowed_traces = {
        "__init__.py",
        "limits.py",
        "contract.py",
        "files.py",
        "store.py",
        "worker.py",
    }
    for path in (search_root / "trace").rglob("*"):
        assert not path.is_symlink(), "linked trace code in web image"
        assert (
            path.relative_to(search_root / "trace").as_posix()
            in allowed_traces
        ), "offline trace code in web image"
    # The website validates reranker scores; it never runs the model.
    for path in (search_root / "reranker").rglob("*"):
        assert not path.is_symlink(), "linked reranker code in web image"
        assert path.relative_to(search_root / "reranker").as_posix() in {
            "__init__.py",
            "contract.py",
        }, "reranker runtime in web image"


def import_runtime(role):
    sys.path.insert(0, PACKAGE_ROOT)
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
        relative = path.relative_to(search_root).as_posix()
        assert not relative.startswith(
            (
                "catalog/build/",
                "operations/catalog/",
                "operations/documents/",
                "operations/metadata_sync/",
            )
        ), "offline implementation loaded: " + name
    return len(loaded)


def main(role):
    search_root = Path(PACKAGE_ROOT) / "depositarai"
    assert not any(Path("/dev").glob("nvidia*")), (
        "GPU exposed to CPU-only import probe"
    )
    check_common_files(search_root)
    {
        "conversation": check_conversation_files,
        "web": check_web_files,
    }[role](search_root)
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
