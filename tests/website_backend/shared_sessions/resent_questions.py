"""A small model of a question that is sent, lost, looked up and sent again.

The model has one visitor with two questions, and one more after "New search".
Two of their requests can be under way at the same time. That is small enough
to take every step from every state, so orders of any length are covered. Only
a mistake that depends on something else than this state can escape. Random
examples would leave steps out, and the image of the website, where the tests
with a real Redis run, has no Hypothesis.

A site has to answer as the model does, whatever keeps its searches. If it
answers something else, the first rule below that the answer breaks gives the
error its name.
"""

from collections import Counter, deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import NamedTuple, Protocol

REQUESTS = 2


class World(NamedTuple):
    """What differs between two stores, and between two kinds of visitor."""

    # In Redis, another worker can go on with a search whose worker is lost.
    # A store in memory ends together with its only worker.
    late_workers: bool
    # On the public site, "New search" has to wait for a running question.
    guest: bool
    # In the first search, and after "New search".
    questions: tuple[int, int] = (2, 1)


class Question(NamedTuple):
    # The version of the search that the page knew when it asked.
    version: int
    # The site knows the number of this question and won't start it again.
    fenced: bool = False
    # A language model has read it. What the site answers doesn't depend on
    # this, but a mistake could.
    charged: bool = False


class Request(NamedTuple):
    # None if it belongs to the old search.
    question: int | None
    stage: str = "sent"
    # Its worker has the lease of the search.
    holds: bool = False


class State(NamedTuple):
    search: int = 0
    version: int = 0
    # The page misses the last version if the reply to it got lost.
    page: int = 0
    # The question whose reply the site has kept.
    saved: int | None = None
    questions: tuple[Question, ...] = ()
    requests: tuple[Request, ...] = ()

    @property
    def holder(self):
        for position, request in enumerate(self.requests):
            if request.holds:
                return position
        return None

    def done(self, position: int):
        requests = self.requests[:position] + self.requests[position + 1 :]
        return self._replace(requests=requests)

    def change(self, position: int, **fields: object):
        requests = list(self.requests)
        requests[position] = requests[position]._replace(**fields)
        return self._replace(requests=tuple(requests))

    def mark(self, number: int, **fields: bool):
        questions = list(self.questions)
        questions[number] = questions[number]._replace(**fields)
        return self._replace(questions=tuple(questions))


Outcome = tuple[State, str | None]


def shown(search: int, question: int, version: int):
    """Name the reply to a question, as every site has to show it."""
    return f"reply {question + 1} of search {search + 1}, version {version}"


def _send(state: State, question: int) -> Outcome:
    requests = (*state.requests, Request(question))
    return state._replace(requests=requests), None


def _look_up(state: State) -> Outcome:
    if not state.questions:
        # The page asks for its last question, which has the old search.
        return state, "refused"
    newest = len(state.questions) - 1
    question = state.questions[newest]
    if question.version == state.version:
        if state.holder is not None:
            return state, "busy"
        return state, "failed" if question.fenced else "not_admitted"
    if state.saved != newest:
        return state, "session_changed"
    reply = shown(state.search, newest, state.version)
    return state._replace(page=state.version), reply


def _new_search(world: World, state: State) -> Outcome:
    if world.guest and state.holder is not None:
        return state, "session_busy"
    left = (Request(None, request.stage) for request in state.requests)
    return State(search=1, requests=tuple(left)), "cleared"


def _expire(world: World, state: State, holder: int) -> Outcome:
    if world.late_workers:
        return state.change(holder, holds=False), None
    return state.done(holder), None


def _page_steps(world: World, state: State):
    steps: dict[str, Outcome] = {}
    count = len(state.questions)
    if len(state.requests) < REQUESTS:
        if count < world.questions[state.search]:
            questions = (*state.questions, Question(state.page))
            asked = state._replace(questions=questions)
            steps["send"] = _send(asked, count)
        if count:
            steps["send again"] = _send(state, count - 1)
    if count or state.search:
        steps["look up"] = _look_up(state)
    if state.page == state.version > 0 and state.saved == count - 1:
        steps["lose the reply"] = state._replace(page=state.version - 1), None
    if count and not state.search:
        steps["New search"] = _new_search(world, state)
    if state.holder is not None:
        steps["lease expires"] = _expire(world, state, state.holder)
    return steps


def _claim(state: State, position: int) -> Outcome:
    number = state.requests[position].question
    refused = state.done(position)
    if number is None:
        return refused, "refused"
    question = state.questions[number]
    if question.version != state.version:
        return refused, "session_changed"
    if state.holder is not None:
        return refused, "session_busy"
    if question.fenced:
        return refused, "attempt_failed"
    accepted = state.change(position, stage="accepted", holds=True)
    return accepted.mark(number, fenced=True), "accepted"


def _release(state: State, position: int) -> Outcome:
    question, stage, holds = state.requests[position]
    after = state.done(position)
    if question is None:
        return after, "refused"
    if holds and stage != "charged":
        after = after.mark(question, fenced=False)
    return after, "busy"


def _commit(state: State, position: int) -> Outcome:
    question, _, holds = state.requests[position]
    after = state.done(position)
    if question is None:
        return after, "refused"
    if not holds:
        return after, "session_changed"
    version = state.version + 1
    # No number of an earlier version can start any more.
    questions = tuple(Question(asked.version) for asked in state.questions)
    after = after._replace(
        version=version, page=version, saved=question, questions=questions
    )
    return after, shown(state.search, question, version)


def _worker_steps(state: State, position: int) -> dict[str, Outcome]:
    number = position + 1
    question, stage, _ = state.requests[position]
    if stage == "sent":
        return {f"claim {number}": _claim(state, position)}
    steps = {f"release {number}": _release(state, position)}
    if stage == "accepted":
        charged = state.change(position, stage="charged")
        if question is not None:
            charged = charged.mark(question, charged=True)
        steps[f"charge {number}"] = charged, None
    else:
        steps[f"commit {number}"] = _commit(state, position)
    return steps


class Graph:
    """Every state of a world, with the steps from it and the way to it.

    "claim 2" is a step of the worker with the second oldest request.
    """

    def __init__(self, world: World):
        start = State()
        self.steps: dict[State, dict[str, Outcome]] = {}
        self.ways: dict[State, tuple[str, ...]] = {start: ()}
        waiting = deque([start])
        while waiting:
            state = waiting.popleft()
            steps = self.steps[state] = _page_steps(world, state)
            for position in range(len(state.requests)):
                steps.update(_worker_steps(state, position))
            for action, (after, _) in steps.items():
                if after not in self.ways:
                    self.ways[after] = (*self.ways[state], action)
                    waiting.append(after)

    def shortest(self) -> Iterator[tuple[str, ...]]:
        """Go to every state on the shortest way, and one step further."""
        for state, steps in self.steps.items():
            for action in steps:
                yield (*self.ways[state], action)

    def runs(self) -> Iterator[list[str]]:
        """Take every step from every state, in few long runs."""
        left = {state: list(steps) for state, steps in self.steps.items()}
        for start, actions in left.items():
            while actions:
                run, state = [], State()
                more = [*self.ways[start], actions[0]]
                while more:
                    for action in more:
                        if action in left[state]:
                            left[state].remove(action)
                        state = self.steps[state][action][0]
                    run += more
                    more = self._new_steps(state, left)
                yield run

    def _new_steps(self, state: State, left: Mapping[State, list[str]]):
        """Return a step that no run has taken, or the way over one state."""
        if left[state]:
            return left[state][:1]
        for action, (after, _) in self.steps[state].items():
            if left[after]:
                return [action, left[after][0]]
        return []


class Step(NamedTuple):
    """One answer of a site, and what was true before it."""

    before: State
    action: str
    answer: str | None
    expected: str | None
    # The question belongs to the old search.
    old: bool
    # How often the question started a language model and cost quota, and
    # whether its reply was saved.
    charged: int
    saved: bool
    # A worker without the lease has given this question up.
    abandoned: bool
    # The worker has the lease.
    holds: bool

    @property
    def held(self):
        """Another worker has the lease."""
        return self.before.holder is not None and not self.holds

    @property
    def starts(self):
        """The question runs, or the page learns that it may send it again."""
        return self.answer in {"accepted", "not_admitted"}

    @property
    def replies(self):
        return self.answer is not None and self.answer.startswith("reply")


def _loss_matters(step: Step):
    if step.answer == "session_store_unavailable":
        # Redis did what it was asked, or can be asked again.
        return True
    looked_up = step.action == "look up" and step.answer != step.expected
    return step.saved and (step.starts or looked_up)


def _interferes(step: Step):
    if step.action.startswith("commit"):
        refused = step.answer == "session_changed"
        return refused if step.holds else step.replies
    if step.held and "busy" in (step.expected or ""):
        return step.answer != step.expected
    return step.abandoned and _starts_again(step)


def _starts_again(step: Step):
    # If the site doesn't know whether a question cost quota, it did.
    ended = step.expected in {"failed", "attempt_failed"}
    return step.charged > 1 or (step.starts and (step.charged > 0 or ended))


Test = Callable[[Step], bool]
RULES: Mapping[str, Test] = {
    "nothing of the old search comes back": lambda step: (
        step.old and step.answer not in {None, "refused"}
    ),
    "a lost reply changes nothing": _loss_matters,
    "only the holder of the lease saves or releases": _interferes,
    "a charged question never starts again": _starts_again,
    "both stores give the same answers": lambda step: (
        step.answer != step.expected
    ),
}
# A rule that nothing tests holds easily. The walks have to meet all of these.
WITNESSES: Mapping[str, Test] = {
    "a charged question that failed was looked up": lambda step: (
        step.charged > 0 and step.answer == "failed"
    ),
    "a charged question that failed was sent again": lambda step: (
        step.charged > 0 and step.answer == "attempt_failed"
    ),
    "a lost reply was found": lambda step: (
        step.replies and step.before.page < step.before.version
    ),
    "a question was sent again after its reply": lambda step: (
        step.saved and step.answer == "session_changed"
    ),
    "a question met a running one": lambda step: (
        step.held and step.answer == "session_busy"
    ),
    "an old question arrived when the new search had a reply": lambda step: (
        step.old
        and step.action.startswith("claim")
        and step.before.saved is not None
    ),
    "a worker of the old search had its reply": lambda step: (
        step.old and step.action.startswith("commit")
    ),
}
LATE_WITNESSES: Mapping[str, Test] = {
    "a late worker had its reply while another one worked": lambda step: (
        step.held and not step.old and step.action.startswith("commit")
    ),
    "a late worker gave up while another one worked": lambda step: (
        step.held and not step.old and step.action.startswith("release")
    ),
}


class BrokenRuleError(AssertionError):
    def __init__(self, rule: str, actions: Sequence[str], step: Step):
        super().__init__(
            f"{rule}: {', '.join(actions)}. "
            f"The answer was {step.answer!r}, and not {step.expected!r}."
        )
        self.rule = rule


# A question: the number of its search, and its own number in that search.
Asked = tuple[int, int]
# What the page learns from a step, and the question that the step is about.
Answer = tuple[str | None, Asked | None]


class Visit(Protocol):
    """A new search on a site. ``resending_site`` has it for the tests."""

    async def take(self, before: State, action: str) -> Answer: ...

    async def leave(self) -> None: ...


class History:
    """What happened to each question, though a site forgets it."""

    def __init__(self):
        self.charged = Counter[Asked | None]()
        self.saved: set[Asked | None] = set()
        self.abandoned: set[Asked | None] = set()

    def step(
        self, before: State, action: str, answer: Answer, expected: str | None
    ):
        text, question = answer
        self.charged[question] += action.startswith("charge")
        number = int(action[-1]) if action[-1].isdigit() else 0
        step = Step(
            before,
            action,
            text,
            expected,
            old=question is not None and question[0] < before.search,
            charged=self.charged[question],
            saved=question in self.saved,
            abandoned=question in self.abandoned,
            holds=number > 0 and before.requests[number - 1].holds,
        )
        if step.replies:
            self.saved.add(question)
        if action.startswith("release") and not step.holds:
            self.abandoned.add(question)
        return step


def _names(tests: Mapping[str, Test], step: Step):
    return [name for name, test in tests.items() if test(step)]


async def play(graph: Graph, visit: Visit, actions: Sequence[str]):
    """Take the steps on a site, and return the witnesses that they met."""
    met: set[str] = set()
    state, history = State(), History()
    try:
        for count, action in enumerate(actions, 1):
            after, expected = graph.steps[state][action]
            answer = await visit.take(state, action)
            step = history.step(state, action, answer, expected)
            broken = _names(RULES, step)
            if broken:
                raise BrokenRuleError(broken[0], actions[:count], step)
            met.update(_names(WITNESSES, step), _names(LATE_WITNESSES, step))
            state = after
    finally:
        await visit.leave()
    return met


async def walk(world: World, visit: Callable[[], Visit]):
    """Take every step from every state, and return the witnesses.

    If a rule breaks, the error has a short order that breaks one.
    """
    graph = Graph(world)
    met: set[str] = set()
    try:
        for actions in graph.runs():
            met |= await play(graph, visit(), actions)
    except BrokenRuleError:
        for actions in graph.shortest():
            await play(graph, visit(), actions)
        raise
    return met


async def rule_broken_at_the_end(
    world: World, visit: Callable[[], Visit], order: str
):
    """Return the rule that only the last step of an order breaks."""
    graph, actions = Graph(world), order.split(", ")
    await play(graph, visit(), actions[:-1])
    try:
        await play(graph, visit(), actions)
    except BrokenRuleError as error:
        return error.rule
    return None
