"""Image recipes as past revisions stored them, with API modules by name."""


def _paths(prefix, names):
    return frozenset(prefix + name for name in names.split())


OS_INSTALLER = "scripts/ci/install-os-packages.sh"
API = _paths("search/listed/", "__init__.py app.py")
API_PATTERNS = ("search/listed/*.py",)

RECIPES = {
    "conversation-api": {
        "dockerfile": "deploy/docker/api/Dockerfile",
        "dockerignore_sha256": "dec7ae2ee42beb1d151773deba60680b"
        "b1a1c3a4edac6dd6a41cd88300d62343",
        "base_stages": (
            ("uv-base", "ghcr.io/astral-sh/uv"),
            ("python-base", "python"),
        ),
        "inputs": API
        | {
            "dependencies/pyproject.toml",
            "dependencies/uv.lock",
            "scripts/ci/install_python_profile.py",
            OS_INSTALLER,
            "scripts/ci/os-packages/bookworm.packages",
        },
        "patterns": API_PATTERNS,
    },
    "web": {
        "dockerfile": "deploy/docker/web/Dockerfile",
        "base_stages": (
            ("uv-base", "ghcr.io/astral-sh/uv"),
            ("web-python-base", "python"),
        ),
    },
    "reranker": {
        "dockerfile": "deploy/docker/reranker/Dockerfile",
        "base_stages": (
            ("uv-base", "ghcr.io/astral-sh/uv"),
            ("runtime-base", "pytorch/pytorch"),
        ),
    },
    "web-nginx": {
        "dockerfile": "deploy/docker/web-nginx/Dockerfile",
        "base_stages": (("node-base", "node"), ("runtime-base", "nginx")),
    },
}
