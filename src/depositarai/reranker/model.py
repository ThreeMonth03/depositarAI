"""Pinned NVIDIA cross-encoder, on exactly one GPU or on the CPU."""

import hashlib
import os
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from importlib import import_module
from math import ceil
from pathlib import Path
from time import perf_counter_ns
from typing import Protocol, Self, TypedDict, Unpack, runtime_checkable

from .contract import (
    DEVICE,
    INFERENCE_BUDGET_S,
    MODEL_SHA256,
    PRECISION,
    prompt,
    rank_scores,
)

INFERENCE_BATCH_SIZE = 4
BATCH_TIMING_WINDOW = 32
BATCH_TIMING_MAX_AGE_S = 120
BATCH_COLD_START_S = 0.75
BATCH_MIN_ESTIMATE_S = 0.05
BATCH_MAX_ESTIMATE_S = 3.0
REQUEST_PROBE_INTERVAL_S = 30
_CPUS = Path("/sys/devices/system/cpu")
batch_metrics: ContextVar[list[list[int]] | None] = ContextVar(
    "reranker_batch_metrics", default=None
)

MODEL_HASHES = {
    "model.safetensors": MODEL_SHA256,
    "llama_bidirectional_model.py": (
        "f0911d5b1ff55fed248a0f10a9a5dea5af3e61425b0d00617404688a3b4b3196"
    ),
    "config.json": (
        "34d45f095f896f950db008c19e2bb4c935fc2866f71212c0cd26022eb1167d7b"
    ),
    "tokenizer_config.json": (
        "c201a1b5b69f8692cb614d087de6b5f40f691d06a2033f9ee78dc58e6f391080"
    ),
    "tokenizer.json": (
        "79e3e522635f3171300913bb421464a87de6222182a0570b9b2ccba2a964b2b4"
    ),
    "special_tokens_map.json": (
        "03d62862d41de30db9e05cb4865de4f36c48ab3032327139fcdfacc5798a4828"
    ),
}


class _Tensor(Protocol):
    @property
    def device(self) -> object: ...
    def to(self, device: str) -> Self: ...
    def view(self, size: int) -> Self: ...
    def sum(self) -> Self: ...
    def item(self) -> object: ...
    def cpu(self) -> Self: ...
    def tolist(self) -> list[float]: ...


class _CUDA(Protocol):
    OutOfMemoryError: type[RuntimeError]

    def is_available(self) -> bool: ...
    def device_count(self) -> int: ...


@runtime_checkable
class _Torch(Protocol):
    cuda: _CUDA

    def set_num_threads(self, count: int) -> None: ...
    def set_num_interop_threads(self, count: int) -> None: ...
    def inference_mode(self) -> AbstractContextManager[object]: ...


_Encoded = Mapping[str, list[list[int]]]


class _Tokenizer(Protocol):
    pad_token: str | None
    eos_token: str | None
    pad_token_id: int | None

    def __call__(
        self,
        texts: list[str],
        *,
        padding: bool,
        truncation: bool,
        max_length: int,
    ) -> _Encoded: ...

    def pad(
        self,
        encoded: _Encoded,
        /,
        *,
        padding: bool,
        padding_side: str,
        return_tensors: str,
    ) -> Mapping[str, _Tensor]: ...


class _ModelConfig(Protocol):
    use_cache: bool
    pad_token_id: int | None


class _ModelOutput(Protocol):
    logits: _Tensor


class _Model(Protocol):
    config: _ModelConfig

    def eval(self) -> Self: ...
    def to(self, device: str) -> Self: ...
    def parameters(self) -> Iterable[_Tensor]: ...
    def __call__(
        self, *, use_cache: bool, **batch: _Tensor
    ) -> _ModelOutput: ...


class _TokenizerLoadOptions(TypedDict):
    local_files_only: bool


class _ModelLoadOptions(_TokenizerLoadOptions):
    trust_remote_code: bool
    dtype: object
    attn_implementation: str
    use_safetensors: bool


@runtime_checkable
class _TokenizerFactory(Protocol):
    def from_pretrained(
        self, directory: str | Path, **_options: Unpack[_TokenizerLoadOptions]
    ) -> _Tokenizer: ...


@runtime_checkable
class _ModelFactory(Protocol):
    def from_pretrained(
        self, directory: str | Path, **_options: Unpack[_ModelLoadOptions]
    ) -> _Model: ...


def _load_dependencies() -> tuple[_Torch, _TokenizerFactory, _ModelFactory]:
    # These packages belong to the pinned GPU image. Check its entry points
    # when starting the ranker, leaving host-side tools free of CUDA imports.
    torch = import_module("torch")
    transformers = import_module("transformers")
    tokenizer = getattr(transformers, "TokenizersBackend", None)
    model = getattr(transformers, "AutoModelForSequenceClassification", None)
    if (
        not isinstance(torch, _Torch)
        or not isinstance(tokenizer, _TokenizerFactory)
        or not isinstance(model, _ModelFactory)
    ):
        raise TypeError("incompatible reranker dependencies")
    return torch, tokenizer, model


def verify_model(directory: str | Path):
    for name, expected in MODEL_HASHES.items():
        with (Path(directory) / name).open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256")
        if digest.hexdigest() != expected:
            raise ValueError("model identity mismatch")


def _count_cores() -> int:
    """Count a core once, even if this process may use two of its threads."""
    cores: set[str | int] = set()
    for cpu in os.sched_getaffinity(0):
        siblings = _CPUS / f"cpu{cpu}/topology/core_cpus_list"
        try:
            cores.add(siblings.read_text())
        except OSError:
            cores.add(cpu)
    return len(cores)


def _require_time(deadline: float):
    if time.monotonic() >= deadline:
        raise TimeoutError("ranking budget exceeded")


class Ranker:
    def __init__(self, directory: str | Path):
        verify_model(
            directory
        )  # Includes local custom code; before loading it.
        torch, tokenizer_factory, model_factory = _load_dependencies()

        threads = 8
        if DEVICE == "cpu":
            limit = int(os.environ.get("OMP_NUM_THREADS", threads))
            # Two threads on one core were slower than a single one.
            threads = min(limit, _count_cores())
        elif not torch.cuda.is_available() or torch.cuda.device_count() != 1:
            raise RuntimeError(
                "exactly one GPU required, or RERANKER_DEVICE=cpu"
            )
        self.torch = torch
        torch.set_num_threads(threads)
        torch.set_num_interop_threads(1)
        # The snapshot supplies a BPE tokenizer JSON and needs no AutoConfig.
        self.tokenizer = tokenizer_factory.from_pretrained(
            directory, local_files_only=True
        )
        if self.tokenizer.pad_token is None:
            self.tokenizer.pad_token = self.tokenizer.eos_token
        self.model = (
            model_factory.from_pretrained(
                directory,
                local_files_only=True,
                trust_remote_code=True,
                dtype=getattr(torch, PRECISION),
                attn_implementation="eager",
                use_safetensors=True,
            )
            .eval()
            .to(DEVICE)
        )
        self.model.config.use_cache = False
        self.model.config.pad_token_id = self.tokenizer.pad_token_id
        if any(str(p.device) != DEVICE for p in self.model.parameters()):
            raise RuntimeError(f"model is not fully on {DEVICE}")
        self._batch_times: dict[int, deque[tuple[float, float]]] = {}
        self._request_rejected_since: float | None = None
        # Health becomes available only after CUDA/model warm-up has succeeded.
        # On the CPU, only the start probe of the chart limits its time.
        self.rank("Where is Taipei?", ["Taipei is in Taiwan."])
        self._batch_times.clear()

    def _score_batch(
        self, encoded: _Encoded, indices: list[int], deadline: float
    ):
        # The pinned model masks padding in attention and pooling. Right
        # padding preserves each real token's original position.
        batch = self.tokenizer.pad(
            {key: [rows[i] for i in indices] for key, rows in encoded.items()},
            padding=True,
            padding_side="right",
            return_tensors="pt",
        )
        _require_time(deadline)
        metrics = batch_metrics.get()
        mask = batch["attention_mask"] if metrics is not None else None
        batch = {key: value.to(DEVICE) for key, value in batch.items()}
        _require_time(deadline)
        tick = perf_counter_ns() if hasattr(mask, "sum") else None
        try:
            with self.torch.inference_mode():
                return (
                    self.model(**batch, use_cache=False)
                    .logits.view(-1)
                    .cpu()
                    .tolist()
                )
        finally:
            if metrics is not None and tick is not None and mask is not None:
                elapsed = perf_counter_ns() - tick
                count = mask.sum().item()
                if type(count) is int:
                    metrics.append([count, elapsed])

    def _estimate_batch(self, size: int, now: float):
        times = self._batch_times.get(size)
        cutoff = now - BATCH_TIMING_MAX_AGE_S
        while times and times[0][0] <= cutoff:
            times.popleft()
        if not times:
            return BATCH_COLD_START_S
        durations = sorted(elapsed for _, elapsed in times)
        p95 = durations[ceil(0.95 * len(durations)) - 1]
        return min(BATCH_MAX_ESTIMATE_S, max(BATCH_MIN_ESTIMATE_S, p95))

    def _estimate_request(self, count: int, now: float):
        full_batches, tail = divmod(count, INFERENCE_BATCH_SIZE)
        estimate = full_batches * self._estimate_batch(
            INFERENCE_BATCH_SIZE, now
        )
        if tail:
            estimate += self._estimate_batch(tail, now)
        return estimate

    def _admit_request(self, count: int, deadline: float):
        now = time.monotonic()
        deadline = min(deadline, now + INFERENCE_BUDGET_S)
        estimate = self._estimate_request(count, now)
        now = time.monotonic()
        if deadline - now >= estimate:
            self._request_rejected_since = None
            return deadline
        if self._request_rejected_since is None:
            self._request_rejected_since = now
        if now - self._request_rejected_since < REQUEST_PROBE_INTERVAL_S:
            raise TimeoutError("ranking budget exceeded")
        # Sustained rejections starve the estimator of new samples. Allow a
        # probe through the request check while enforcing every batch check.
        self._request_rejected_since = now
        return deadline

    def _score_admitted_batch(
        self, encoded: _Encoded, indices: list[int], deadline: float
    ):
        size = len(indices)
        estimate = self._estimate_batch(size, time.monotonic())
        started = time.monotonic()
        if deadline - started < estimate:
            raise TimeoutError("ranking budget exceeded")
        scores = self._score_batch(encoded, indices, deadline)
        finished = time.monotonic()
        times = self._batch_times.get(size)
        if times is None:
            times = self._batch_times[size] = deque(maxlen=BATCH_TIMING_WINDOW)
        times.append((finished, finished - started))
        return scores

    def _encode(self, query: str, passages: Sequence[str]):
        # The reranker gets 512 tokens for the whole question and passage
        # together. The model card uses 512 in its example and reports tests
        # up to 8192. Before changing the cap, compare retained evidence,
        # GPU memory and batch time. Also change the score cache identity
        # in api/retrieval/rerank.py. The same text can now score differently.
        return self.tokenizer(
            [prompt(query, text) for text in passages],
            padding=False,
            truncation=True,
            max_length=512,
        )

    def _rank_alone(
        self,
        query: str,
        passages: Sequence[str],
        deadline: float,
        batch_slot: Callable[[float], AbstractContextManager[object]],
    ):
        """Score one passage at a time while the rest can still fit."""
        scores: list[float] = []
        started = 0.0
        encoded: _Encoded = {}
        for index in range(len(passages)):
            with batch_slot(deadline):
                now = time.monotonic()
                left = len(passages) - index
                if not index:
                    started = now
                    encoded = self._encode(query, passages)
                elif now + (now - started) / index * left > deadline:
                    raise TimeoutError("ranking budget exceeded")
                value = self._score_batch(encoded, [index], deadline)
                if len(value) != 1:
                    raise ValueError("invalid logits")
                scores.extend(value)
        _require_time(deadline)
        return rank_scores(scores)

    def rank(
        self,
        query: str,
        passages: Sequence[str],
        *,
        deadline: float | None = None,
        batch_slot: Callable[
            [float], AbstractContextManager[object]
        ] = nullcontext,
    ):
        """Score passages within the request's monotonic deadline."""
        deadline = float("inf") if deadline is None else deadline
        if DEVICE == "cpu":
            return self._rank_alone(query, passages, deadline, batch_slot)
        scores = [0.0] * len(passages)
        start, batch_size = 0, INFERENCE_BATCH_SIZE
        encoded: _Encoded = {}
        order: list[int] = []
        while start < len(passages):
            # Yield the slot between forwards, including OOM retries.
            with batch_slot(deadline):
                if not order:
                    deadline = self._admit_request(len(passages), deadline)
                    encoded = self._encode(query, passages)
                    order = sorted(
                        range(len(passages)),
                        key=lambda i: -len(encoded["input_ids"][i]),
                    )
                indices = order[start : start + batch_size]
                try:
                    value = self._score_admitted_batch(
                        encoded, indices, deadline
                    )
                except self.torch.cuda.OutOfMemoryError:
                    if len(indices) == 1:
                        raise
                    # Retry the same tokens under the original deadline.
                    batch_size = 1
                    continue
            if len(value) != len(indices):
                raise ValueError("invalid logits")
            for index, score in zip(indices, value, strict=True):
                scores[index] = score
            start += len(indices)
        _require_time(deadline)
        return rank_scores(scores)
