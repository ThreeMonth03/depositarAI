"""Download the models of a trial, and check every file."""

from depositarai.catalog import embedding
from depositarai.model_policy import SCOPE_WEIGHTS_DIGEST
from depositarai.operations.deployment.trial import commands
from depositarai.operations.deployment.trial.commands import TrialError
from depositarai.operations.models import preparation
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

FOLDER = "models"
MANIFEST = repository_root() / "deploy/models/serving-manifest.json"
DOWNLOADER = repository_root() / "scripts/ci/install/install-common.sh"


def _scope_file(folder):
    return folder / FOLDER / "ministral-r16-q4_k_m.gguf"


def _stored(store, digest):
    """Tell whether a store of Ollama has the weights."""
    return (store / "blobs" / f"sha256-{digest}").exists()


def problems(folder):
    """Say what can't be downloaded."""
    if not (
        preparation.SCOPE_WEIGHTS_URL
        or _scope_file(folder).exists()
        or _stored(folder / FOLDER / "api", SCOPE_WEIGHTS_DIGEST)
    ):
        yield (
            "We haven't published the model yet that decides what a question "
            f"is about. If you have its file, put a copy at "
            f"{_scope_file(folder)}"
        )


def _file(url, digest, path):
    """Download a file, unless it is there already."""
    if not path.exists():
        # The program gives the file its name only after it checked the digest.
        commands.run(
            "bash",
            DOWNLOADER,
            url,
            digest,
            path,
            env={"DOWNLOAD_MAX_SECONDS": str(preparation.BLOB_TIMEOUT)},
            timeout=None,
        )
        return
    try:
        preparation.checked_file(path, digest)
    except ValueError as error:
        raise TrialError(
            f"{path}: {error}. Delete the file and start again."
        ) from None


def download(folder):
    """Fill the folders of the search API, the embedding and the reranker."""
    root = folder / FOLDER
    for path in (root, root / "api", root / "embedding", root / "reranker"):
        path.mkdir(mode=0o700, exist_ok=True)
    rows = strict_json(MANIFEST.read_bytes())

    [address] = [
        row["upstream_source"]
        for row in rows
        if row["digest"] == embedding.MODEL_DIGEST
    ]
    weights = root / "embedding.gguf"
    if not _stored(root / "embedding", embedding.WEIGHTS_DIGEST):
        _file(
            address.replace("/blob/", "/resolve/"),
            embedding.WEIGHTS_DIGEST,
            weights,
        )
    preparation.import_embedding(weights, root / "embedding")
    weights.unlink(missing_ok=True)

    [reranker] = [row for row in rows if row["role"] == "reranker"]
    address = reranker["upstream_source"].replace("/tree/", "/resolve/")
    for row in reranker["model_files"]:
        _file(
            f"{address}/{row['name']}",
            row["sha256"],
            root / "reranker" / row["name"],
        )

    weights = _scope_file(folder)
    if not _stored(root / "api", SCOPE_WEIGHTS_DIGEST):
        _file(preparation.SCOPE_WEIGHTS_URL, SCOPE_WEIGHTS_DIGEST, weights)
    preparation.fetch(root / "api", source=weights)
    weights.unlink(missing_ok=True)
