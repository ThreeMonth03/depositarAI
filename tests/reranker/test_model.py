"""Exercise Ranker startup and scoring through CPU-only dependency stubs."""

import sys
from collections import deque
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from depositarai.reranker import contract, model


@pytest.fixture
def dependencies(monkeypatch):
    torch = SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: True, device_count=lambda: 1
        ),
        float32=object(),
        set_num_threads=Mock(),
        set_num_interop_threads=Mock(),
        inference_mode=nullcontext,
    )
    tokenizer_factory = SimpleNamespace(from_pretrained=Mock())
    model_factory = SimpleNamespace(from_pretrained=Mock())
    transformers = SimpleNamespace(
        TokenizersBackend=tokenizer_factory,
        AutoModelForSequenceClassification=model_factory,
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "transformers", transformers)
    monkeypatch.setattr(model, "MODEL_HASHES", {})
    return torch, transformers


@pytest.mark.parametrize(
    "entry_point", ["TokenizersBackend", "AutoModelForSequenceClassification"]
)
def test_ranker_rejects_missing_transformers_entry_point(
    dependencies, entry_point, tmp_path
):
    _, transformers = dependencies
    broken_factory = getattr(transformers, entry_point)
    delattr(transformers, entry_point)

    with pytest.raises(TypeError, match="incompatible reranker dependencies"):
        model.Ranker(tmp_path)
    broken_factory.from_pretrained.assert_not_called()


@pytest.mark.parametrize("gpu_count", [0, 2])
def test_ranker_requires_one_visible_gpu(dependencies, gpu_count, tmp_path):
    torch, transformers = dependencies
    torch.cuda.device_count = lambda: gpu_count

    with pytest.raises(RuntimeError, match="exactly one GPU required"):
        model.Ranker(tmp_path)
    transformers.TokenizersBackend.from_pretrained.assert_not_called()


def test_ranker_refuses_a_model_parameter_on_the_cpu(dependencies, tmp_path):
    _, transformers = dependencies
    load = transformers.AutoModelForSequenceClassification.from_pretrained
    loaded = load.return_value.eval.return_value.to.return_value
    loaded.parameters.return_value = [
        SimpleNamespace(device="cuda:0"),
        SimpleNamespace(device="cpu"),
    ]

    with pytest.raises(RuntimeError, match="model is not fully on GPU"):
        model.Ranker(tmp_path)


@pytest.mark.parametrize("token_count", [7, 7.0, True])
def test_ranker_warms_up_and_records_only_integer_token_counts(
    dependencies, tmp_path, token_count
):
    torch, transformers = dependencies
    tokenizer = transformers.TokenizersBackend.from_pretrained.return_value
    tokenizer.pad_token = None
    tokenizer.eos_token = "</s>"
    tokenizer.pad_token_id = 42

    mask = Mock()
    mask.sum.return_value.item.return_value = token_count
    tokenizer.return_value = {"attention_mask": mask}
    factory = transformers.AutoModelForSequenceClassification
    loaded = factory.from_pretrained.return_value
    loaded.eval.return_value = loaded
    loaded.to.return_value = loaded
    loaded.parameters.return_value = [SimpleNamespace(device=f"cuda:{0}")]
    logits = loaded.return_value.logits
    logits.view.return_value.cpu.return_value.tolist.return_value = [0.25]

    ranker = model.Ranker(tmp_path)
    torch.set_num_threads.assert_called_once_with(8)
    factory.from_pretrained.assert_called_once_with(
        tmp_path,
        local_files_only=True,
        trust_remote_code=True,
        dtype=torch.float32,
        attn_implementation="eager",
        use_safetensors=True,
    )
    assert tokenizer.pad_token == tokenizer.eos_token
    assert loaded.config.pad_token_id == 42
    assert loaded.config.use_cache is False
    assert ranker._batch_times == {}
    loaded.assert_called_once_with(
        attention_mask=mask.to.return_value, use_cache=False
    )

    metrics = []
    context_token = model.batch_metrics.set(metrics)
    try:
        assert ranker.rank("query", ["document"]) == model.rank_scores([0.25])
    finally:
        model.batch_metrics.reset(context_token)

    assert tokenizer.call_args.kwargs["padding_side"] == "right"
    assert tokenizer.call_args.kwargs["max_length"] == 512
    if type(token_count) is int:
        [(count, elapsed)] = metrics
        assert count == token_count
        assert elapsed >= 0
    else:
        assert metrics == []


def test_request_and_batch_fit_at_the_exact_deadline(monkeypatch):
    ranker = model.Ranker.__new__(model.Ranker)
    ranker._batch_times = {}
    ranker._request_rejected_since = None
    monkeypatch.setattr(model.time, "monotonic", lambda: 0)
    monkeypatch.setattr(ranker, "_score_batch", Mock(return_value=[0.0]))
    assert ranker.rank("rain", ["a"], deadline=0.75)["order"] == [0]
    assert ranker._estimate_request(5, 0) == 0.75 + 0.05
    assert ranker._estimate_request(4, 0) == 0.75


def test_extra_logits_are_refused(monkeypatch):
    ranker = model.Ranker.__new__(model.Ranker)
    ranker._batch_times = {}
    ranker._request_rejected_since = None
    monkeypatch.setattr(ranker, "_score_batch", Mock(return_value=[0.0, 1.0]))
    with pytest.raises(ValueError, match="invalid logits"):
        ranker.rank("rain", ["a"])


def test_estimate_uses_recent_p95_and_clamps_outliers():
    ranker = model.Ranker.__new__(model.Ranker)
    ranker._batch_times = {
        1: deque([(0, 3.0), (1, 0.001)]),
        2: deque([(1, 4.0)]),
        3: deque([(1, 0.1)] * 18 + [(1, 0.7), (1, 1.0)]),
    }
    assert ranker._estimate_batch(1, 120) == 0.05
    assert ranker._estimate_batch(2, 120) == 3.0
    assert ranker._estimate_batch(3, 120) == 0.7


def test_a_deadline_crossed_during_transfer_prevents_forward(monkeypatch):
    ranker = model.Ranker.__new__(model.Ranker)
    ranker.tokenizer = Mock(return_value={"attention_mask": Mock()})
    ranker.model = Mock()
    ranker.torch = Mock()
    clock = Mock(side_effect=[0, 1])
    monkeypatch.setattr(model.time, "monotonic", clock)
    with pytest.raises(TimeoutError):
        ranker._score_batch("rain", ["a"], 1)
    ranker.model.assert_not_called()


def test_request_accepts_exact_wire_limits_but_no_nul():
    query = "q" * 512
    passages = ["x" * 8192] * 20
    assert contract.validate_request(
        {"query": query, "passages": passages}
    ) == (query, passages)
    with pytest.raises(ValueError):
        contract.validate_request({"query": query, "passages": ["a\0b"]})
    with pytest.raises(ValueError):
        contract.rank_scores([])
