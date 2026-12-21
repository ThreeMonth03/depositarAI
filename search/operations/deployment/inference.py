"""Inventory the pinned model files used by local model volumes."""

from search.operations import doctor
from search.operations.deployment.runtime_docker import InferenceError
from search.operations.models import preparation as prepare_search_models

MAX_MODEL_FILES = 32
MAX_MODEL_BYTES = 64 * 1024**3


def _model_plans(roots):
    from search.reranker.model import MODEL_HASHES

    api = doctor._ollama_files(roots["api"], prepare_search_models.PINS)
    reranker = {}
    for name, expected in MODEL_HASHES.items():
        info = doctor._file_info(roots["reranker"] / name)
        if name != "model.safetensors" and info.st_size > 32 * 1024**2:
            raise InferenceError("inference_reranker_config_limit")
        reranker[name] = {"sha256": expected, "bytes": info.st_size}
    plans = {"api": api, "reranker": reranker}
    if (
        sum(map(len, plans.values())) > MAX_MODEL_FILES
        or sum(
            item["bytes"]
            for files in plans.values()
            for item in files.values()
        )
        > MAX_MODEL_BYTES
    ):
        raise InferenceError("inference_model_inventory_limit")
    return plans
