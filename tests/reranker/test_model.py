"""Exercise Ranker startup and scoring through CPU-only dependency stubs."""

import runpy
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from depositarai.reranker import contract, model


@pytest.fixture
def dependencies(monkeypatch):
    torch = SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 1,
            OutOfMemoryError=MemoryError,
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

    with pytest.raises(RuntimeError, match="model is not fully on cuda:0"):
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


@pytest.fixture
def on_cpu(dependencies, monkeypatch, tmp_path):
    """Return a function that starts the ranker of a container without a card.

    The text of a passage says how many seconds it takes.
    """
    torch, transformers = dependencies
    torch.cuda.device_count = lambda: 0
    factory = transformers.AutoModelForSequenceClassification
    loaded = factory.from_pretrained.return_value
    loaded.eval.return_value = loaded
    loaded.to.return_value = loaded
    loaded.parameters.return_value = [SimpleNamespace(device="cpu")]
    monkeypatch.setattr(model, "DEVICE", "cpu")

    clock = SimpleNamespace(now=0.0, scored=[])
    monkeypatch.setattr(
        model, "time", SimpleNamespace(monotonic=lambda: clock.now)
    )

    def score(_self, _query, documents, _deadline):
        [document] = documents
        clock.scored.append(document)
        clock.now += {"Taipei is in Taiwan.": 500}.get(document) or float(
            document
        )
        return [float(len(clock.scored))]

    monkeypatch.setattr(model.Ranker, "_score_batch", score)

    def start():
        ranker = model.Ranker(tmp_path)
        clock.now = 0.0
        clock.scored.clear()
        return ranker, clock

    return SimpleNamespace(start=start, model=loaded, torch=torch)


def test_the_warm_up_on_the_cpu_may_take_longer_than_a_search(on_cpu):
    # The start probe of the chart waits 600 seconds.
    on_cpu.start()
    on_cpu.model.to.assert_called_once_with("cpu")


@pytest.mark.parametrize(
    ("device", "limit", "threads"),
    [("cpu", "16", 16), ("cpu", None, 8), ("cuda:0", "16", 8)],
)
def test_only_a_ranker_on_the_cpu_uses_the_cores_of_its_container(
    on_cpu, monkeypatch, device, limit, threads
):
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    if limit:
        monkeypatch.setenv("OMP_NUM_THREADS", limit)
    if device != "cpu":
        monkeypatch.setattr(model, "DEVICE", device)
        monkeypatch.setattr(model, "INFERENCE_BUDGET_S", 600)
        on_cpu.torch.cuda.device_count = lambda: 1
        on_cpu.model.parameters.return_value = []
    on_cpu.start()
    on_cpu.torch.set_num_threads.assert_called_once_with(threads)


def test_a_ranker_on_the_cpu_scores_one_passage_at_a_time(on_cpu):
    ranker, clock = on_cpu.start()
    # A long passage at the start doesn't stop a ranking that fits.
    passages = ["3", *["1"] * 19]
    ranked = ranker.rank("query", passages, deadline=60)
    assert clock.scored == passages
    assert ranked == model.rank_scores([float(n) for n in range(1, 21)])


def test_a_cpu_that_is_too_slow_stops_after_one_passage(on_cpu):
    ranker, clock = on_cpu.start()
    with pytest.raises(TimeoutError, match="ranking budget exceeded"):
        ranker.rank("query", ["5"] * 20, deadline=60)
    assert clock.scored == ["5"]
    # That says nothing about the next searches.
    for now in (6, 37, 68, 99):
        clock.now = now
        clock.scored.clear()
        ranker.rank("query", ["1"] * 20, deadline=now + 60)
        assert len(clock.scored) == 20


def test_waiting_for_another_search_counts_as_time(on_cpu):
    ranker, clock = on_cpu.start()

    @contextmanager
    def shared_slot(_deadline):
        yield
        clock.now += 2  # The passage of the other search.

    with pytest.raises(TimeoutError, match="ranking budget exceeded"):
        ranker.rank("q", ["2"] * 20, deadline=60, batch_slot=shared_slot)
    assert len(clock.scored) == 1


def test_the_device_sets_the_limits(monkeypatch):
    program = (
        "from depositarai.api.conversation import file_quotes;"
        "from depositarai.api.retrieval import engine;"
        "print(engine.REQUEST_DEADLINE_S, engine.AFTER_RANKING_S,"
        " file_quotes.MAX_RANKED)"
    )
    for device, expected in (("cuda:0", "8 0 80"), ("cpu", "60 5 20")):
        monkeypatch.setenv("RERANKER_DEVICE", device)
        found = subprocess.check_output(
            [sys.executable, "-B", "-c", program], text=True
        )
        assert found.strip() == expected
    monkeypatch.setenv("RERANKER_DEVICE", "cuda:1")
    with pytest.raises(ValueError, match="expected cpu or cuda:0"):
        runpy.run_path(contract.__file__)
