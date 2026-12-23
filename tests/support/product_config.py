"""A complete product configuration for tests that need no host inputs."""

from pathlib import Path

from depositarai.operations.config import GPUConfig, ProductConfig

_GPUS = tuple(
    f"GPU-0000000{index}-0000-4000-8000-000000000001" for index in range(4)
)


def product():
    return ProductConfig(
        2,
        Path("/srv/private/depositar-ai"),
        Path("/srv/models/api"),
        Path("/srv/models/embedding"),
        Path("/srv/models/reranker"),
        GPUConfig(_GPUS[0], _GPUS[1:3], _GPUS[3]),
        catalog_storage="docker-volume",
    )
