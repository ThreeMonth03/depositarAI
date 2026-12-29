"""Exercise Ranker startup and scoring through CPU-only dependency stubs."""

import runpy
import subprocess
import sys
from collections import deque
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from depositarai.reranker import contract, model, server


@pytest.fixture
def dependencies(monkeypatch):
    torch = SimpleNamespace(
        cuda=SimpleNamespace(
            is_available=lambda: True,
            device_count=lambda: 1,
            OutOfMemoryError=MemoryError,
        ),
        float16=object(),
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

    with pytest.raises(RuntimeError, match="model is not fully on cuda:0"):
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
    tokenizer.return_value = {"input_ids": [[1]]}
    tokenizer.pad.return_value = {"attention_mask": mask}
    factory = transformers.AutoModelForSequenceClassification
    loaded = factory.from_pretrained.return_value
    loaded.eval.return_value = loaded
    loaded.to.return_value = loaded
    device = Mock()
    device.__str__ = Mock(return_value="cuda:0")
    loaded.parameters.return_value = [SimpleNamespace(device=device)]
    logits = loaded.return_value.logits
    logits.view.return_value.cpu.return_value.tolist.return_value = [0.25]

    ranker = model.Ranker(tmp_path)
    torch.set_num_threads.assert_called_once_with(8)
    factory.from_pretrained.assert_called_once_with(
        tmp_path,
        local_files_only=True,
        trust_remote_code=True,
        dtype=torch.float16,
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

    assert tokenizer.pad.call_args.kwargs["padding_side"] == "right"
    assert tokenizer.call_args.kwargs["max_length"] == 512
    if type(token_count) is int:
        [(count, elapsed)] = metrics
        assert count == token_count
        assert elapsed >= 0
    else:
        assert metrics == []


def one_batch_ranker(monkeypatch, scores):
    ranker = model.Ranker.__new__(model.Ranker)
    ranker._batch_times = {}
    ranker._request_rejected_since = None
    ranker.tokenizer = Mock(return_value={"input_ids": [[1]]})
    monkeypatch.setattr(ranker, "_score_batch", Mock(return_value=scores))
    return ranker


def test_request_and_batch_fit_at_the_exact_deadline(monkeypatch):
    ranker = one_batch_ranker(monkeypatch, [0.0])
    monkeypatch.setattr(model.time, "monotonic", lambda: 0)
    assert ranker.rank("rain", ["a"], deadline=0.75)["order"] == [0]
    assert ranker._estimate_request(5, 0) == 0.75 + 0.05
    assert ranker._estimate_request(4, 0) == 0.75


def test_extra_logits_are_refused(monkeypatch):
    ranker = one_batch_ranker(monkeypatch, [0.0, 1.0])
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
    ranker.tokenizer = Mock()
    ranker.tokenizer.pad.return_value = {"attention_mask": Mock()}
    ranker.model = Mock()
    ranker.torch = Mock()
    clock = Mock(side_effect=[0, 1])
    monkeypatch.setattr(model.time, "monotonic", clock)
    with pytest.raises(TimeoutError):
        ranker._score_batch({"input_ids": [[1]]}, [0], 1)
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
    monkeypatch.setattr(model, "PRECISION", "float32")

    clock = SimpleNamespace(now=0.0, scored=[])
    monkeypatch.setattr(
        model, "time", SimpleNamespace(monotonic=lambda: clock.now)
    )

    tokenizer = transformers.TokenizersBackend.from_pretrained.return_value
    tokenizer.side_effect = lambda texts, **_: {
        "input_ids": [[text.split("passage:")[1]] for text in texts]
    }

    def score(_self, encoded, indices, _deadline):
        [index] = indices
        [document] = encoded["input_ids"][index]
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
        tokenizer.reset_mock()
        return ranker, clock

    return SimpleNamespace(
        start=start, model=loaded, torch=torch, load=factory.from_pretrained
    )


def test_the_warm_up_on_the_cpu_may_take_longer_than_a_search(on_cpu):
    # The start probe of the chart waits 600 seconds.
    on_cpu.start()
    on_cpu.model.to.assert_called_once_with("cpu")
    assert on_cpu.load.call_args.kwargs["dtype"] is on_cpu.torch.float32


@pytest.mark.parametrize(
    ("device", "precision", "same_as_the_file"),
    [("cpu", "float32", True), ("cuda:0", "float16", False)],
)
def test_the_reported_version_tells_16_from_32_bits(
    monkeypatch, device, precision, same_as_the_file
):
    monkeypatch.setenv("RERANKER_DEVICE", device)
    started = runpy.run_path(contract.__file__)
    assert started["PRECISION"] == precision
    reported = started["MODEL_DIGESTS"][precision]
    # Records from before 16 bits have the digest of the file.
    assert (reported == contract.MODEL_SHA256) is same_as_the_file
    monkeypatch.setattr(server, "PRECISION", precision)
    handler = Mock()
    server.Handler.reply(handler, 200, contract.rank_scores([1]), ranking=True)
    handler.send_header.assert_any_call(contract.MODEL_DIGEST_HEADER, reported)


def test_a_busy_slot_cannot_start_a_forward(monkeypatch):
    handler = server.Handler.__new__(server.Handler)
    slot = Mock()
    slot.acquire.return_value = False
    handler.server = SimpleNamespace(inference=slot, lock_wait=2)
    monkeypatch.setattr(handler, "_disconnected", lambda: False)
    with pytest.raises(server.SlotBusyError):
        with handler._claim_batch(float("inf"), first=True):
            pytest.fail("started without a slot")
    slot.release.assert_not_called()


def test_the_watchdog_marks_a_stuck_forward(monkeypatch):
    handler = server.Handler.__new__(server.Handler)
    slot = server.InferenceSlot()
    handler.server = SimpleNamespace(inference=slot, lock_wait=2)
    monkeypatch.setattr(handler, "_disconnected", lambda: False)
    watchdog = Mock()
    monkeypatch.setattr(server.threading, "Timer", watchdog)
    with handler._claim_batch(float("inf"), first=True):
        assert slot.locked()
        watchdog.return_value.start.assert_called_once()
    assert watchdog.call_args.kwargs["args"] == (70,)
    watchdog.return_value.cancel.assert_called_once()
    assert not slot.locked()


@pytest.mark.parametrize(
    ("limit", "cpus", "cores", "threads"),
    [
        # The kernel doesn't tell which CPUs share a core.
        ("16", range(4), None, 4),
        ("2", range(4), 4, 2),
        (None, range(16), 16, 8),
        # Each core has two threads, and CPU 4 is the second one of core 0.
        ("6", range(8), 4, 4),
        ("6", [0, 1, 4], 4, 2),
    ],
)
def test_the_reranker_starts_one_thread_for_each_core_it_may_use(
    on_cpu, monkeypatch, tmp_path, limit, cpus, cores, threads
):
    monkeypatch.setattr(
        model.os,
        "sched_getaffinity",
        lambda pid: set(cpus) if pid == 0 else {0},
    )
    monkeypatch.setattr(model, "_CPUS", tmp_path)
    for cpu in cpus if cores else ():
        topology = tmp_path / f"cpu{cpu}/topology"
        topology.mkdir(parents=True)
        core = cpu % cores
        (topology / "core_cpus_list").write_text(f"{core},{core + cores}\n")
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    if limit:
        monkeypatch.setenv("OMP_NUM_THREADS", limit)
    on_cpu.start()
    on_cpu.torch.set_num_threads.assert_called_once_with(threads)


def test_a_card_gets_eight_threads_on_any_machine(on_cpu, monkeypatch):
    monkeypatch.setattr(model.os, "sched_getaffinity", lambda _: {0})
    monkeypatch.setenv("OMP_NUM_THREADS", "16")
    monkeypatch.setattr(model, "DEVICE", "cuda:0")
    monkeypatch.setattr(model, "INFERENCE_BUDGET_S", 600)
    on_cpu.torch.cuda.device_count = lambda: 1
    on_cpu.model.parameters.return_value = []
    on_cpu.start()
    on_cpu.torch.set_num_threads.assert_called_once_with(8)


def test_a_ranker_on_the_cpu_scores_one_passage_at_a_time(on_cpu):
    ranker, clock = on_cpu.start()
    # A long passage at the start doesn't stop a ranking that fits.
    passages = ["3", *["1"] * 19]
    ranked = ranker.rank("query", passages, deadline=60)
    ranker.tokenizer.assert_called_once_with(
        [model.prompt("query", text) for text in passages],
        padding=False,
        truncation=True,
        max_length=512,
    )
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


def test_the_cpu_cannot_return_a_late_or_incomplete_last_score(
    on_cpu, monkeypatch
):
    ranker, _ = on_cpu.start()
    with pytest.raises(TimeoutError, match="ranking budget exceeded"):
        ranker.rank("q", ["5"], deadline=4)
    monkeypatch.setattr(ranker, "_score_batch", lambda *_: [])
    with pytest.raises(ValueError, match="invalid logits"):
        ranker.rank("q", ["1"], deadline=60)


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
        "from depositarai.api.retrieval import rerank;"
        "print(rerank.REQUEST_DEADLINE_S, rerank.AFTER_RANKING_S,"
        " file_quotes.MAX_RANKED)"
    )
    for device, expected in (("cuda:0", "8 0 80"), ("cpu", "60 5 20")):
        monkeypatch.setenv("RERANKER_DEVICE", device)
        found = subprocess.check_output(
            [sys.executable, "-B", "-c", program], text=True
        )
        assert found.strip() == expected
    monkeypatch.delenv("RERANKER_DEVICE")
    assert (
        subprocess.check_output(
            [sys.executable, "-B", "-c", program], text=True
        ).strip()
        == "8 0 80"
    )
    monkeypatch.setenv("RERANKER_DEVICE", "cuda:1")
    with pytest.raises(ValueError, match="expected cpu or cuda:0"):
        runpy.run_path(contract.__file__)


@pytest.fixture
def scoring_ranker(dependencies, tmp_path):
    _, transformers = dependencies
    tokenizer = transformers.TokenizersBackend.from_pretrained.return_value
    loaded = transformers.AutoModelForSequenceClassification.from_pretrained
    forward = loaded.return_value
    forward.eval.return_value = forward
    forward.to.return_value = forward
    forward.parameters.return_value = []

    def tokenize(texts, *, truncation, max_length, padding):
        assert truncation and max_length == 512 and not padding
        rows = []
        for text in texts:
            if text.startswith("question:Where is Taipei?"):
                rows.append([0])
                continue
            index, length = map(int, text.split("passage:")[1].split())
            rows.append([index] * min(length, max_length))
        return {"input_ids": rows}

    def pad(encoded, *, padding, padding_side, return_tensors):
        assert padding and padding_side == "right" and return_tensors == "pt"
        return {"input_ids": Mock(to=Mock(return_value=encoded["input_ids"]))}

    def score(*, input_ids, use_cache):
        assert not use_cache
        logits = Mock()
        logits.view.return_value.cpu.return_value.tolist.return_value = [
            row[0] / 3 for row in input_ids
        ]
        return SimpleNamespace(logits=logits)

    tokenizer.side_effect = tokenize
    tokenizer.pad.side_effect = pad
    forward.side_effect = score
    ranker = model.Ranker(tmp_path)
    tokenizer.reset_mock()
    forward.reset_mock()
    return ranker


@pytest.mark.parametrize(
    "lengths",
    [
        [2, 19, 3, 9, 700, 6, 520, 8, 1],
        [7] * 8,
        [1],
        [1 + i * 17 % 40 for i in range(40)],
    ],
)
def test_longest_prompts_first_scores_in_input_order(scoring_ranker, lengths):
    ranker = scoring_ranker
    passages = [f"{i} {length}" for i, length in enumerate(lengths)]
    # Ten cold batches would exceed the six-second admission budget.
    ranker.rank("query", passages[:4])
    ranker.tokenizer.reset_mock()
    ranker.model.reset_mock()
    result = ranker.rank("query", passages)
    assert result == model.rank_scores([i / 3 for i in range(len(lengths))])
    batches = [
        [row[0] for row in call.kwargs["input_ids"]]
        for call in ranker.model.call_args_list
    ]
    expected = sorted(range(len(lengths)), key=lambda i: -min(lengths[i], 512))
    assert batches == [expected[i : i + 4] for i in range(0, len(expected), 4)]
    ranker.tokenizer.assert_called_once()
    assert ranker.tokenizer.call_args.args[0] == [
        model.prompt("query", text) for text in passages
    ]


@pytest.mark.parametrize(
    ("lengths", "fail_on", "batches"),
    [
        ([1, 2, 3, 4, 5], 1, [[4, 3, 2, 1], [4], [3], [2], [1], [0]]),
        (
            [3, 7, 4, 6, 5, 7, 3, 6, 4, 2],
            2,
            [[1, 5, 3, 7], [4, 2, 8, 0], [4], [2], [8], [0], [6], [9]],
        ),
    ],
)
def test_oom_retries_same_tokens_in_singletons(
    scoring_ranker, lengths, fail_on, batches
):
    ranker = scoring_ranker
    score = ranker.model.side_effect

    def score_or_fail(*, input_ids, use_cache):
        if ranker.model.call_count == fail_on:
            raise MemoryError
        return score(input_ids=input_ids, use_cache=use_cache)

    ranker.model.side_effect = score_or_fail
    passages = [f"{i} {length}" for i, length in enumerate(lengths)]
    result = ranker.rank("query", passages)
    assert result == model.rank_scores([i / 3 for i in range(len(lengths))])
    ranker.tokenizer.assert_called_once()
    assert [
        [row[0] for row in call.kwargs["input_ids"]]
        for call in ranker.model.call_args_list
    ] == batches


def test_a_singleton_oom_or_an_unrelated_error_ends_ranking(scoring_ranker):
    ranker = scoring_ranker
    for error, passages in (
        (MemoryError(), ["0 1"]),
        (RuntimeError(), ["0 1", "1 2"]),
    ):
        ranker.model.reset_mock()
        ranker.model.side_effect = [error]
        with pytest.raises(type(error)):
            ranker.rank("query", passages)
        ranker.model.assert_called_once()


def test_expiry_during_tokenization_prevents_forward(
    scoring_ranker, monkeypatch
):
    ranker = scoring_ranker
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(model.time, "monotonic", lambda: clock.now)
    tokenize = ranker.tokenizer.side_effect

    def expire(*args, **kwargs):
        clock.now = 102.0
        return tokenize(*args, **kwargs)

    ranker.tokenizer.side_effect = expire
    with pytest.raises(TimeoutError, match="ranking budget exceeded"):
        ranker.rank("query", ["0 1"] * 5, deadline=102.0)
    ranker.model.assert_not_called()


def test_incomplete_logits_do_not_fill_missing_scores(scoring_ranker):
    ranker = scoring_ranker
    score = ranker.model.side_effect
    ranker.model.side_effect = [score(input_ids=[[0]], use_cache=False)]
    with pytest.raises(ValueError, match="invalid logits"):
        ranker.rank("query", ["0 1", "1 2"])


@pytest.mark.parametrize("stop", ["cancel", "deadline", "last_batch"])
def test_interrupted_ranking_discards_scores(
    scoring_ranker, monkeypatch, stop
):
    ranker = scoring_ranker
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(model.time, "monotonic", lambda: clock.now)
    finish = Mock()
    monkeypatch.setattr(model, "rank_scores", finish)

    @contextmanager
    def slot(deadline):
        if ranker.model.call_count and stop == "cancel":
            raise TimeoutError("cancelled")
        yield
        clock.now = deadline

    with pytest.raises(TimeoutError):
        count = 4 if stop == "last_batch" else 8
        ranker.rank("query", ["0 1"] * count, deadline=105, batch_slot=slot)
    ranker.model.assert_called_once()
    finish.assert_not_called()
