"""Exercise Ranker startup and scoring through CPU-only dependency stubs."""

import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from search.reranker import model

pytestmark = pytest.mark.unit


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
    loaded.parameters.return_value = [SimpleNamespace(device="cpu")]

    with pytest.raises(RuntimeError, match="model is not fully on GPU"):
        model.Ranker(tmp_path)


@pytest.mark.parametrize("token_count", [7, 7.0])
def test_ranker_warms_up_and_records_only_integer_token_counts(
    dependencies, tmp_path, token_count
):
    _, transformers = dependencies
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

    if type(token_count) is int:
        [(count, elapsed)] = metrics
        assert count == token_count
        assert elapsed >= 0
    else:
        assert metrics == []
