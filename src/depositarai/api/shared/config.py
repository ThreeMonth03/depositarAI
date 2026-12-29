"""Small, file-backed configuration. No caller-controlled upstream URLs."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from depositarai.environment import number, number_fault
from depositarai.transport.version import (
    CONVERSATION_CONTRACT_VERSION as CONVERSATION_CONTRACT_VERSION,
)

# The highest value of each number. SEARCH_API_TURN_SLOTS sets turn_slots.
NUMBERS = {
    # Match catalog.query.MAX_TOP_K without loading the catalog at startup.
    "rerank_candidates": 20,
    "turn_slots": 4,
    "scope_slots": 2,
    "answer_slots": 2,
}


def literal_search_enabled():
    literal = os.environ.get("SEARCH_API_LITERAL_SEARCH", "0")
    if literal not in {"0", "1"}:
        raise ValueError("SEARCH_API_LITERAL_SEARCH: expected 0 or 1")
    return literal == "1"


@dataclass(frozen=True)
class Settings:
    revision: str
    manifest_sha256: str
    bundle_path: Path
    key_file: Path
    rerank_enabled: bool = False
    rerank_candidates: int = 10
    # The mounted withdrawal list; None only outside a release.
    eligibility_root: Optional[Path] = None
    # The mounted answers about missing entries of a description.
    found_facts_root: Optional[Path] = None

    turn_slots: int = 1
    scope_slots: int = 1
    answer_slots: int = 1
    literal_search: bool = False

    def __post_init__(self):
        for name, high in NUMBERS.items():
            if fault := number_fault(getattr(self, name), 1, high):
                raise ValueError(f"SEARCH_API_{name.upper()}: {fault}")
        if type(self.rerank_enabled) is not bool:
            raise ValueError("SEARCH_API_RERANK_ENABLED: expected 0 or 1")
        if type(self.literal_search) is not bool:
            raise ValueError("SEARCH_API_LITERAL_SEARCH: expected 0 or 1")
        if self.literal_search and self.rerank_enabled:
            raise ValueError(
                "SEARCH_API_LITERAL_SEARCH requires reranking off"
            )

    @classmethod
    def from_environment(cls):
        # Imported here so the contract version needs only light modules.
        from depositarai.eligibility import CONTAINER_ROOT

        revision = os.environ.get("SOURCE_REVISION", "development")
        if (
            revision != "development"
            and re.fullmatch(r"[0-9a-f]{40}", revision) is None
        ):
            raise ValueError(
                "SOURCE_REVISION: expected development or 40 characters 0-9a-f"
            )
        digest = os.environ.get("SEARCH_API_MANIFEST_SHA256", "")
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError(
                "SEARCH_API_MANIFEST_SHA256: expected 64 characters 0-9a-f"
            )
        bundle = Path(os.environ.get("SEARCH_API_BUNDLE_PATH", "/catalog"))
        enabled = os.environ.get("SEARCH_API_RERANK_ENABLED", "0")
        if enabled not in {"0", "1"}:
            raise ValueError("SEARCH_API_RERANK_ENABLED: expected 0 or 1")
        return cls(
            revision,
            digest,
            bundle,
            Path("/run/secrets/api_key"),
            enabled == "1",
            literal_search=literal_search_enabled(),
            eligibility_root=CONTAINER_ROOT,
            found_facts_root=Path("/run/found-facts"),
            **{
                name: number(os.environ[variable])
                for name in NUMBERS
                if (variable := "SEARCH_API_" + name.upper()) in os.environ
            },
        )
