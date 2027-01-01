"""Try agents and tools in the way that an operator does it."""

import importlib
import json
import re
import shutil
import sys
from importlib.metadata import packages_distributions
from pathlib import Path

import pytest
import tomllib
import yaml

from depositarai.api.conversation import flow, message, show_flow
from depositarai.api.conversation.agents import answer, ask
from depositarai.api.conversation.agents.load import DEFAULT
from depositarai.operations.agents import cli, trial
from depositarai.operations.shared.paths import repository_root
from tests.support.answer_model import answering

SITE_FLOW = repository_root() / "tests/fixtures/site_flow"
HOURS_FLOW = """
message:
- entry: {message: hours, edit: hours}
- {id: hours, class: hours.Hours, next: {answered: end}}
"""
SETTINGS = """
tools:
  measure: {class: my_code.Measure}
  today: {class: my_code.Today}
agents:
  counter:
    title: {zh: 計數, en: Counter}
    when: Somebody asks for a length.
    prompt: You count.
    tools: [measure, catalog_search]
    class: my_code.Counter
"""


@pytest.fixture
def folder(tmp_path, monkeypatch):
    (tmp_path / "extensions.yaml").write_text(SETTINGS)
    shutil.copy(Path(__file__).with_name("my_code.py"), tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path])
    yield tmp_path
    sys.modules.pop("my_code", None)


@pytest.fixture
def run(folder, capsys):
    def started(command, *arguments):
        file = str(folder / "extensions.yaml")
        code = cli.main([command, file, *arguments])
        return code, capsys.readouterr().out

    return started


@pytest.mark.parametrize("name", ["flows.yaml", "flow.yaml", None])
def test_check_names_the_effective_steps_and_agents(folder, run, name):
    (folder / "extensions.yaml").write_text("{}")
    if name:
        shutil.copy(SITE_FLOW / "hours.py", folder)
        (folder / name).write_text(HOURS_FLOW)
    code, shown = run("check")
    assert code == 0
    assert "extensions.yaml" in shown
    assert "No agents configured" in shown
    assert "summary (built-in)" in shown
    if name == "flow.yaml":
        assert "message (flow.yaml): hours" in shown
        assert "hours: hours.Hours" in shown
        assert "entry.message, entry.edit" in shown
        assert (
            "from depositarai.api.conversation.context import Request" in shown
        )
        assert "answered: TurnResponse -> end" in shown
        assert "LiteralSearch" not in shown
        assert "Missing from message: read, judge, agents" in shown
        assert "Missing from summary" not in shown
    else:
        assert "message (built-in): read" in shown
        assert "literal (built-in): topic, edit, search" in shown
        assert (
            "search: depositarai.api.conversation.execute.search.LiteralSearch"
            in shown
        )
        assert "flows.yaml" not in shown
        assert "Missing from" not in shown


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda f: f.symlink_to("my_code.py"), "is a link"),
        (lambda f: f.mkdir(), "can't go to the site"),
        (lambda f: f.write_bytes(bytes(500_000)), "more than 500000 bytes"),
    ],
)
def test_check_refuses_a_file_that_install_refuses(
    folder, run, change, reason
):
    change(folder / "projects.csv")
    code, out = run("check")
    assert code == 1
    [line] = out.splitlines()
    assert line.startswith("wrong: ") and reason in line


def test_check_looks_at_the_folder_before_it_runs_the_code(folder, run):
    code = folder / "my_code.py"
    code.write_text(code.read_text() + "\nprint('loaded')\n")
    extra = folder / "extra"
    extra.mkdir()
    status, out = run("check")
    assert status == 1
    assert "loaded" not in out and "extra can't go to the site" in out
    extra.rmdir()
    status, out = run("check")
    assert status == 0 and "loaded" in out


@pytest.mark.parametrize("left", [0, -1])
def test_check_counts_the_settings_twice_as_install_does(folder, run, left):
    # The site gets them as YAML and as JSON.
    settings = folder / "extensions.yaml"
    both = settings.stat().st_size + len(
        json.dumps(yaml.safe_load(settings.read_bytes()))
    )
    others = sum(
        path.stat().st_size for path in folder.iterdir() if path != settings
    )
    data = folder / "data.csv"
    data.write_bytes(bytes(500_000 - both - others - left))
    status, out = run("check")
    assert status == (left < 0), out
    assert ("more than 500000 bytes" in out) == (left < 0)


def test_check_compares_only_the_replaced_list_by_id(folder, run):
    rows = yaml.safe_load(DEFAULT.read_bytes())["message"]
    message = [row for row in rows if row.get("id") != "count"]
    plan = next(row for row in message if row.get("id") == "plan")
    del plan["next"]["count"]
    (folder / "flow.yaml").write_text(yaml.safe_dump({"message": message}))
    status, shown = run("check")
    assert status == 0
    assert [line for line in shown.splitlines() if "Missing from" in line] == [
        "Missing from message: count"
    ]
    assert "message.plan differs from built-in (next)" in shown
    assert "message.count differs" not in shown
    assert "literal." not in shown


def test_check_names_the_steps_of_an_unchanged_copy(folder, run):
    (folder / "flow.yaml").write_bytes(DEFAULT.read_bytes())
    status, shown = run("check")
    assert status == 0
    assert "message (flow.yaml): read, judge, agents, plan" in shown
    assert "summary (flow.yaml): collect, write, check" in shown


def test_check_shows_the_arrows_to_and_from_a_site_step(folder, run):
    plan = yaml.safe_load(DEFAULT.read_bytes())["message"]
    count = next(row for row in plan if row.get("id") == "count")
    count["id"] = "total"
    planner = next(row for row in plan if row.get("id") == "plan")
    planner["next"]["count"] = "total"
    (folder / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))

    code, shown = run("check")
    assert code == 0
    assert "message (flow.yaml): plan, total, search, plain" in shown
    assert "plan.count" in shown
    assert "from depositarai.api.conversation.catalog_counts" in shown
    assert "import PlannerDecision" in shown
    assert "count: PlannerDecision -> total" in shown
    assert "answered: TurnResponse -> end" in shown
    assert "list_matches: PlannedSearch -> search" in shown
    assert "no_count: NoPlan -> plain" in shown
    assert "search: PlannerDecision -> unused" in shown
    assert "search_words: NoPlan -> unused" in shown
    assert "total.no_count" in shown
    assert "ApplyPlan" not in shown


def test_check_compares_classes_and_routes_but_not_key_order(folder, run):
    shutil.copy(SITE_FLOW / "judge.py", folder)
    plan = yaml.safe_load(DEFAULT.read_bytes())["message"]
    plan[2]["class"] = "judge.Refuse"
    del plan[2]["next"]["agents"]
    del plan[3]
    (folder / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    try:
        code, shown = run("check")
    finally:
        sys.modules.pop("judge", None)
    assert code == 0
    assert "message.judge differs from built-in (class, next)" in shown
    assert "message.plan differs" not in shown
    assert "read.read" in shown
    assert "judge.judged" in shown
    assert "refused: TurnResponse -> end" in shown


def test_check_shows_all_paths_to_a_replaced_search(folder, run):
    plan = yaml.safe_load(DEFAULT.read_bytes())["message"]
    search = next(row for row in plan if row.get("id") == "search")
    search["class"] = search["class"].replace(".Search", ".LiteralSearch")
    (folder / "flow.yaml").write_text(yaml.safe_dump({"message": plan}))
    code, shown = run("check")
    assert code == 0
    assert "message.search differs from built-in (class)" in shown
    assert "count.list_matches, apply.committed, edit.edited" in shown
    assert (
        "from depositarai.api.conversation.commit import PlannedSearch"
        in shown
    )
    assert "reply: TurnResponse -> end" in shown
    assert "PlainSearch" not in shown


def test_check_shows_the_summary_entry_and_its_reply(folder, run):
    shutil.copy(SITE_FLOW / "no_summary.py", folder)
    (folder / "flow.yaml").write_text(
        "summary:\n- {id: skip, class: no_summary.Skip, next: {reply: end}}\n"
    )
    try:
        code, shown = run("check")
    finally:
        sys.modules.pop("no_summary", None)
    assert code == 0
    assert "skip: no_summary.Skip <- summary" in shown
    assert "from depositarai.api.conversation.wire.public_replies" in shown
    assert "import OverviewRequest" in shown
    assert "reply: SummaryReply -> end" in shown
    assert "Missing from summary: collect, write, check" in shown


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        ("absent_site.steps", "missing module absent_site"),
        ("site_package.absent", "missing module site_package.absent"),
        ("site_steps", "imports a missing dependency site_steps_extra"),
    ],
)
def test_check_distinguishes_missing_modules_and_imports(
    folder, run, monkeypatch, tmp_path_factory, module, expected
):
    monkeypatch.delitem(sys.modules, "site_steps", raising=False)
    monkeypatch.delitem(sys.modules, "site_package", raising=False)
    # The site takes no package inside the folder.
    package = tmp_path_factory.mktemp("packages") / "site_package"
    package.mkdir()
    (package / "__init__.py").touch()
    monkeypatch.syspath_prepend(package.parent)
    (folder / "site_steps.py").write_text("import site_steps_extra\n")
    (folder / "flow.yaml").write_text(
        HOURS_FLOW.replace("hours.Hours", f"{module}.Hours")
    )
    settings = SETTINGS.replace("my_code.Counter", f"{module}.Counter")
    (folder / "extensions.yaml").write_text(settings)
    status, shown = run("check")
    assert status == 1
    assert f"flow.yaml: message: row 2: class: {expected}" in shown
    assert f"agents.counter: {expected}" in shown


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("class Hours: pass", "site_steps.py has no class Ours"),
        (
            "from depositarai.extension import Ours",
            "ImportError: cannot import name 'Ours'",
        ),
        ("Ours = 1 / 0", "ZeroDivisionError: division by zero"),
        ("class Ours: pass", "site_steps.Ours is no subclass of Piece"),
    ],
)
def test_check_says_why_a_step_has_no_class(folder, run, code, expected):
    (folder / "site_steps.py").write_text(code)
    (folder / "flow.yaml").write_text(
        HOURS_FLOW.replace("hours.Hours", "site_steps.Ours")
    )
    try:
        status, shown = run("check")
    finally:
        sys.modules.pop("site_steps", None)
    assert status == 1
    assert f"flow.yaml: message: row 2: class: {expected}" in shown


def test_check_names_the_file_class_and_missing_argument(folder, run):
    broken = Path(__file__).parent / "broken/arguments.py"
    shutil.copy(broken, folder / "my_code.py")
    status, shown = run("check")
    assert status == 1
    tool, constructor, agent = shown.splitlines()
    assert "my_code.py" in tool and "Measure.run(request)" in tool
    assert "locale" in tool
    assert "my_code.py" in constructor and "Today()" in constructor
    assert "clock" in constructor
    assert "my_code.py" in agent and "Counter.answer(turn)" in agent
    assert "region" in agent


def test_check_names_the_argument_of_a_step(folder, run):
    (folder / "my_code.py").write_text(
        "from depositarai.api.conversation.flow import Piece\n"
        "class Stop(Piece):\n"
        "    async def run(self, turn, value, clock): pass\n"
    )
    (folder / "extensions.yaml").write_text("{}")
    (folder / "flow.yaml").write_text(
        "message: [{}, {id: stop, class: my_code.Stop, next: {}}]"
    )
    status, shown = run("check")
    assert status == 1
    assert "flow.yaml: message: row 2" in shown
    assert "my_code.py" in shown and "Stop.run(turn, value)" in shown
    assert "clock" in shown


def test_constructor_errors_name_the_class_and_row(folder, run):
    shutil.copy(Path(__file__).parent / "broken/my_code.py", folder)
    agents = SETTINGS[SETTINGS.index("agents:") :]
    (folder / "extensions.yaml").write_text(agents.replace("measure, ", ""))
    (folder / "flow.yaml").write_text(
        "message: [{}, {id: stop, class: my_code.Stop, next: {}}]"
    )
    code, shown = run("check")
    assert code == 1
    assert "agents.counter" in shown and "wrong setting" in shown
    assert "flow.yaml: message: row 2: class:" in shown
    assert "my_code.Stop" in shown and "missing file" in shown
    assert "without arguments" not in shown


@pytest.mark.parametrize(
    ("method", "shown"),
    [("answer", "answer"), ("after_tool", "nothing")],
)
def test_check_names_the_methods_that_a_class_replaces(
    folder, run, method, shown
):
    source = folder / "my_code.py"
    source.write_text(
        source.read_text().replace("def answer(", f"def {method}(")
    )
    code, out = run("check")
    assert code == 0
    assert f"   Its class replaces: {shown}\n" in out


def test_check_shows_what_the_file_adds(run):
    code, shown = run("check")
    assert code == 0
    assert "tool measure: Count the letters.\n   The model fills in: word" in (
        shown
    )
    assert "The model fills in: nothing, without Input" in shown
    assert "agent counter: 計數, Counter" in shown
    assert "At most 4 uses per message" in shown
    assert "the model chooses the agent" in shown


@pytest.mark.parametrize(
    ("old", "new", "words"),
    [
        (
            "    title: {zh: 計數, en: Counter}\n",
            "",
            "counter.title: Field req",
        ),
        ("    when:", "   when:", "line 8: this is not YAML"),
        ("a length.", "one: a length.", "line 8: this is not YAML"),
        ("    prompt: You count.\n", "", "counter.prompt: Field req"),
        ("agents:\n", "tools: {}\nagents:\n", "line 5: tools stands twice"),
        (
            "my_code.Today",
            "my_code.Tomorrow",
            "tools.today: my_code.py has no class Tomorrow",
        ),
    ],
)
def test_a_mistake_in_the_file_is_one_line(folder, run, old, new, words):
    assert old in SETTINGS
    (folder / "extensions.yaml").write_text(SETTINGS.replace(old, new))
    code, shown = run("check")
    assert code == 1
    assert shown.startswith("wrong: ")
    assert shown.count("\n") == 1
    assert words in shown


def test_check_names_every_mistake_in_a_line_of_its_own(folder, run):
    wrong = SETTINGS.replace("prompt: You count.", "steps: 9")
    (folder / "extensions.yaml").write_text(wrong)
    code, shown = run("check")
    assert code == 1
    assert [line.rsplit(": ", 1)[0] for line in shown.splitlines()] == [
        "wrong: agents.counter.prompt",
        "wrong: agents.counter.steps",
    ]


@pytest.mark.parametrize(
    ("line", "words"),
    [
        ("purpose = 3", "the class has no purpose"),
        ("purpose = ' '", "the class has no purpose"),
        ("Input = RootModel[str]", "Input is a RootModel"),
        ("Input = RootModel[Measure.Input]", "Input is a RootModel"),
        ("def run(self, request): yield 1", "use return instead of yield"),
    ],
)
def test_check_names_a_tool_that_can_not_work(folder, run, line, words):
    source = folder / "my_code.py"
    source.write_text(
        f"{source.read_text()}\n"
        "from pydantic import RootModel\n"
        f"class Broken(Today):\n    {line}\n"
    )
    settings = SETTINGS.replace("my_code.Today", "my_code.Broken")
    (folder / "extensions.yaml").write_text(settings)
    code, shown = run("check")
    assert code == 1
    assert shown.startswith("wrong: tools.today: ")
    assert shown.count("\n") == 1
    assert words in shown


def test_check_names_a_tool_that_an_agent_has_twice(folder, run):
    settings = SETTINGS.replace("[measure, ", "[measure, measure, ")
    (folder / "extensions.yaml").write_text(settings)
    code, shown = run("check")
    assert code == 0
    assert (
        "   Its tools: measure, measure, catalog_search\n"
        "   More than once in this list: measure\n" in shown
    )


@pytest.mark.parametrize("package", ["httpx", "hypothesis"])
def test_the_code_finds_no_package_that_the_image_lacks(folder, run, package):
    code = folder / "my_code.py"
    code.write_text(f"import {package}\n{code.read_text()}")
    module = importlib.import_module(package)
    status, shown = run("check")
    assert status == 1
    assert f"tools.today: imports a missing dependency {package}\n" in shown
    assert sys.modules.get(package) is module


def test_the_command_knows_what_the_image_lacks():
    lock = repository_root() / "dependencies/uv.lock"
    packages = {
        row["name"]: row for row in tomllib.loads(lock.read_text())["package"]
    }
    groups = packages["depositarai-dependencies"]["dev-dependencies"]

    def installed(group):
        found, todo = set(), [row["name"] for row in groups[group]]
        while todo:
            name = todo.pop()
            if name not in found:
                found.add(name)
                rows = packages[name].get("dependencies", [])
                todo += [row["name"] for row in rows]
        return found

    only_here = installed("api-test") - installed("api")
    modules = {
        module
        for module, names in packages_distributions().items()
        if not module.startswith("_")
        and only_here & {re.sub(r"[-_.]+", "-", n).lower() for n in names}
    }
    assert modules == set(cli.NOT_ON_THE_SITE)


def test_check_names_the_services(folder, run):
    (folder / "extensions.yaml").write_text(
        "services: {a: {address: https://a.example, provider: Example}}\n"
        + SETTINGS.replace("Measure}", "Measure, services: [a]}")
    )
    _, shown = run("check")
    assert "service a: https://a.example, run by Example\n" in shown


def test_a_tool_runs_alone(run):
    code, shown = run("tool", "measure", '{"word": "pond"}')
    assert code == 0
    assert 'The model reads: {"columns": ["letters"], "rows": [["4"]]}' in (
        shown
    )
    assert "page:    4" in shown
    code, shown = run("tool", "today", "{}")
    assert (code, "The page doesn't show it." in shown) == (0, True)


@pytest.mark.parametrize(
    ("name", "given", "words"),
    [
        ("measure", "pond", "wrong: the input is not JSON"),
        ("measure", "{}", "wrong input: word: Field required"),
        (
            "weigh",
            "{}",
            "weigh is none of these: catalog_search, measure, today",
        ),
        ("measure", '{"word": "link"}', "starts with https:// or http://"),
        ("catalog_search", '{"query": "ab"}', "has nothing on this subject"),
    ],
)
def test_a_tool_that_fails_says_why(run, name, given, words):
    code, shown = run("tool", name, given)
    assert (code, words in shown) == (1, True), shown


def test_the_operator_sees_the_failure_and_withdrawal(
    folder, run, monkeypatch
):
    async def dispatch(self, operation, payload, timeout):
        return self.dispatch(operation, payload)

    async def inline(self, function, *args, seconds):
        return function(*args)

    monkeypatch.setattr(cli.Models, "call", dispatch)
    monkeypatch.setattr(
        "depositarai.api.conversation.agents.foreign_code.ForeignCode.run",
        inline,
    )
    code, shown = run("tool", "measure", "{}")
    assert code == 1
    assert '"failure": "wrong_input"' in shown
    replies = """\
- uses:
  - {tool: measure, input: {}}
  - {tool: measure, input: {other: 1}}
  - {tool: measure, input: {word: pond}}
- {answer: I cannot count to 4.}
"""
    code, shown = play(folder, run, replies)
    assert code == 0
    assert shown.count('"failure": "wrong_input"') == 2
    assert "measure is unavailable for this turn." in shown
    assert '"failure": "withdrawn"' in shown


def test_a_search_finds_invented_datasets(run):
    for query, title in (
        ("rainfall in schools", "Rainfall at school weather stations"),
        ("路燈", "各里路燈每月用電量"),
    ):
        given = f'{{"query": "{query}"}}'
        code, shown = run("tool", "catalog_search", given)
        assert (code, title in shown) == (0, True), shown


def play(folder, run, replies, message="How long is pond?"):
    file = folder / "replies.yaml"
    file.write_text(replies)
    options = ("--agent", "counter", "--replies", str(file))
    return run("ask", message, *options)


USE = "- {uses: [{tool: measure, input: {word: pond}}]}\n"


def test_a_date_in_the_trial_is_the_same_text_a_model_sends(folder, run):
    source = folder / "my_code.py"
    source.write_text(
        "from datetime import date\n"
        + source.read_text()
        .replace("word: str", "word: date")
        .replace("len(request.word)", "request.word.day")
    )
    replies = "- uses: [{tool: measure, input: {word: 2026-12-04}}]\n"
    code, shown = play(folder, run, replies + "- {answer: Day 4.}")
    assert code == 0, shown
    assert '"word": "2026-12-04"' in shown
    assert "page:    4" in shown


def test_a_date_in_the_settings_needs_quotes_as_on_the_site(folder, run):
    file = folder / "extensions.yaml"
    text, changed = re.subn("when: .*", "when: 2026-12-25", file.read_text())
    assert changed == 1
    file.write_text(text)
    code, shown = run("check")
    assert code == 1
    assert "when" in shown


def test_a_whole_answer_needs_no_model(folder, run):
    code, shown = play(folder, run, USE + "- {answer: It has 4.}")
    assert code == 0
    assert shown == (
        'model: {"uses": [{"tool": "measure", "input": {"word": "pond"}}]}\n'
        'tool: {"columns": ["letters"], "rows": [["4"]]}\n'
        'model: {"answer": "It has 4."}\n'
        "page: It has 4.\n"
        "page:    letters\n"
        "page:    4\n"
    )


def test_an_agent_answers_a_message_that_names_a_file(folder, run):
    """The site looks such a name up first, and here is no catalog."""
    replies = USE + "- {answer: It has 4.}"
    code, shown = play(folder, run, replies, "pond.csv")
    assert (code, "page: It has 4.\n" in shown) == (0, True), shown


def test_the_trial_keeps_empty_cells_under_their_columns(folder, run):
    source = folder / "my_code.py"
    source.write_text(
        source.read_text().replace(
            'columns=["letters"], rows=[[len(request.word)]]',
            'columns=["name", "area", "deep"], rows=[["Lake", "", "True"]]',
        )
    )
    code, shown = run("tool", "measure", '{"word": "pond"}')
    assert code == 0, shown
    assert "page:    name | area | deep\npage:    Lake |  | True\n" in shown


def test_the_trial_prints_all_results_in_order(folder, run):
    replies = """\
- uses:
  - {tool: measure, input: {word: pond}}
  - {tool: measure, input: {word: puddle}}
- {answer: They have 4 and 6.}
"""
    code, shown = play(folder, run, replies)
    assert code == 0
    assert re.findall(r'^tool: .*"rows": \[\["(.)"', shown, re.M) == ["4", "6"]
    assert re.findall(r"^page:    (\d)$", shown, re.M) == ["4", "6"]


@pytest.mark.parametrize(
    ("replies", "why"),
    [
        (USE, "why: .*the file has no more replies"),
        ("- {answer: Long.}", "why: .*method answer: ValueError: no number"),
        ("- {answer: ''}", "why: .*method answer: ValueError"),
        ("- {uses: [{tool: weigh, input: {}}]}", "the agent has measure"),
        ("- {answr: a}", "expected an answer or a nonempty list of uses"),
        (USE * 3, "no use of a tool is left for this message"),
    ],
)
def test_a_refused_answer_shows_the_reason_and_the_page(
    folder, run, replies, why
):
    code, shown = play(folder, run, replies)
    assert code == 1
    assert re.search(why, shown), shown
    assert "No agent answers, so the site goes on without one:" in shown
    assert "page: " in shown.splitlines()[-1]


@pytest.mark.parametrize(
    ("reply", "why"),
    [("It has PRIVATE.", "the reply is not JSON"), (None, "is cut off")],
)
def test_ask_says_what_is_wrong_with_the_reply_of_the_model(
    run, monkeypatch, reply, why
):
    real = cli.Models.dispatch

    def dispatch(self, operation, payload):
        if operation != ask.STEP:
            return trial._JUDGED[operation]
        with answering(reply):
            return real(self, operation, payload)

    monkeypatch.setattr(cli.Models, "dispatch", dispatch)
    code, shown = run("ask", "How long is pond?", "--agent", "counter")
    assert code == 1
    [line] = [row for row in shown.splitlines() if row.startswith("why: ")]
    assert line.startswith("why: the agent counter: ") and why in line
    assert "PRIVATE" not in shown


def test_an_answer_that_a_comma_has_cut_is_refused(folder, run):
    code, shown = play(folder, run, USE + "- {answer: Open, until 4.}")
    assert code == 1
    assert "reply 2: an answer has nothing beside it" in shown
    assert "page:" not in shown


@pytest.mark.parametrize("command", ["tool", "ask"])
@pytest.mark.parametrize(
    ("path", "works"),
    [
        ('Path(__file__).with_name("words.txt")', True),
        # On the site, the code runs in another folder than its files.
        ('Path("words.txt")', False),
    ],
)
def test_a_file_needs_its_folder_as_on_the_site(
    folder, run, monkeypatch, command, path, works
):
    (folder / "words.txt").write_text("pond")
    code = folder / "my_code.py"
    text = code.read_text().replace("request.word)]", f"{path}.read_text())]")
    code.write_text(
        text.replace('"""\n', '"""\n\nfrom pathlib import Path\n', 1)
    )
    monkeypatch.chdir(folder)
    if command == "tool":
        _, shown = run("tool", "measure", '{"word": "pond"}')
    else:
        _, shown = play(folder, run, USE + "- {answer: It has 4.}")
    assert ("page:    4" in shown) == works, shown
    assert ("FileNotFoundError" in shown) != works
    assert Path.cwd() == folder


def test_the_files_can_be_named_from_their_folder(folder, monkeypatch, capsys):
    (folder / "replies.yaml").write_text(USE + "- {answer: It has 4.}")
    monkeypatch.chdir(folder)
    options = ("--agent", "counter", "--replies", "replies.yaml")
    assert cli.main(["ask", "extensions.yaml", "How long?", *options]) == 0
    assert "page: It has 4." in capsys.readouterr().out


def test_a_trial_has_the_time_that_the_page_would_send(
    folder, run, monkeypatch
):
    seen = []

    def step_request(request, *given):
        seen.append(ask.visitor_time(request))
        return ask.step_request(request, *given)

    monkeypatch.setattr(answer, "step_request", step_request)
    play(folder, run, "- {answer: It has 4.}")
    pattern = r"[A-Z][a-z]+day 20\d\d-\d\d-\d\d \d\d:\d\d \(Asia/Taipei\)"
    assert re.fullmatch(pattern, *seen)


def test_a_message_that_is_too_long_says_so(folder, run):
    code, shown = play(folder, run, "[]", message="x" * 513)
    assert (code, "512" in shown) == (1, True), shown


def test_choose_counts_the_right_agents(folder, run, monkeypatch):
    def dispatch(_self, _operation, payload):
        asks = "how long" in payload["payload"]["message"]
        return {"agent": "counter" if asks else "search"}

    monkeypatch.setattr(cli.Models, "dispatch", dispatch)
    file = folder / "messages.yaml"
    file.write_text(
        "counter: [how long is pond, count pond]\nsearch: [ponds]\n"
    )
    code, shown = run("choose", str(file))
    assert code == 1
    assert shown == (
        "search gets this, but counter should: count pond\n"
        "counter: 1 right, 1 missed, 0 that belong elsewhere\n"
        "search: 1 right, 0 missed, 1 that belong elsewhere\n"
    )
    file.write_text("search: [ponds]")
    assert run("choose", str(file))[0] == 0


@pytest.mark.parametrize(
    ("messages", "words"),
    [
        ("weigher: [a]", "weigher is none of these: counter, search"),
        ("counter: a", "counter: expected a list of messages"),
        ("- a", "expected names, each with a colon"),
    ],
)
def test_a_wrong_file_of_messages_is_one_line(folder, run, messages, words):
    file = folder / "messages.yaml"
    file.write_text(messages)
    code, shown = run("choose", str(file))
    assert (code, words in shown, shown.count("\n")) == (1, True, 1), shown


def test_without_a_model_choose_names_the_settings(folder, run, monkeypatch):
    def dispatch(*_):
        raise OSError("refused")

    monkeypatch.setattr(cli.Models, "dispatch", dispatch)
    (folder / "messages.yaml").write_text("search: [ponds]")
    code, shown = run("choose", str(folder / "messages.yaml"))
    assert (code, "SEARCH_API_ANSWER_API" in shown) == (1, True)


def test_ask_uses_the_flow_that_check_loaded(folder, run, monkeypatch):
    monkeypatch.delenv("SEARCH_API_EXTENSIONS_FILE", raising=False)
    shutil.copy(SITE_FLOW / "hours.py", folder)
    (folder / "flow.yaml").write_text(HOURS_FLOW)
    try:
        assert run("check")[0] == 0
        assert run("ask", "Opening hours?") == (0, "page: Open\n")
    finally:
        sys.modules.pop("hours", None)


@pytest.mark.parametrize(
    ("filename", "contents", "error"),
    [
        ("flow.yml", "[]", "use flow.yaml"),
        ("flow.yaml", "[]", "use the lists message, literal or summary"),
        (
            "flow.yaml",
            "messages: []",
            "use the lists message, literal or summary",
        ),
        ("flow.yaml", "message:\n- id: x\n  class: x\n class: y", "line 4"),
        (
            "flow.yaml",
            "message: [{}, {id: x, class: a, 1: x}]",
            "use only id, class and next",
        ),
        (
            "flow.yaml",
            "message: [{}, {id: hours, class: builtins.str}]",
            "no subclass of Piece",
        ),
        (
            "flow.yaml",
            "message: [{id: hours, class: a, class: b}]",
            "class stands twice",
        ),
    ],
)
def test_check_reports_flow_mistakes(folder, run, filename, contents, error):
    (folder / filename).write_text(contents)
    code, text = run("check")
    assert code == 1
    assert text.startswith(f"wrong: {filename}:")
    assert error in text


@pytest.mark.parametrize(
    ("connection", "reason"),
    [
        ({}, "missing next.read"),
        ({"raed": "judge"}, "raed"),
        ({"read": "判斷"}, '"判斷"'),
        ({"read": "plan"}, '"plan" (row 5) takes Judged'),
        ({"read": "read"}, "must be below"),
        ({"read": []}, "list"),
        ({"read": "end"}, "end takes TurnResponse"),
    ],
)
def test_check_explains_the_broken_arrow(folder, run, connection, reason):
    plan = yaml.safe_load(DEFAULT.read_text())
    plan["message"][1]["next"] = connection
    (folder / "flow.yaml").write_text(yaml.safe_dump(plan))
    code, shown = run("check")
    assert code == 1
    assert 'row "read"' in shown
    assert reason in shown
    if "read" in connection:
        assert "next.read" in shown
        assert "MessageReading" in shown
        assert '"judge"' in shown


@pytest.mark.parametrize(
    ("index", "change", "expected"),
    [
        (2, {"id": "read"}, ("read", "row 2", "row 3")),
        (2, {"private_key": 1}, ("private_key", "only id")),
        (
            4,
            {"next": {"planed": "apply"}},
            ("planed", "planned", "optional count"),
        ),
    ],
)
def test_only_the_operator_sees_wrong_names(
    folder, run, index, change, expected
):
    plan = yaml.safe_load(DEFAULT.read_text())
    plan["message"][index].update(change)
    (folder / "flow.yaml").write_text(yaml.safe_dump(plan))
    code, shown = run("check")
    assert code == 1
    assert all(word in shown for word in expected)


def test_check_explains_the_order_of_matching_steps(folder, run):
    plan = yaml.safe_load(DEFAULT.read_text())
    rows = plan["message"]
    rows[3], rows[4] = rows[4], rows[3]
    (folder / "flow.yaml").write_text(yaml.safe_dump(plan))
    code, shown = run("check")
    assert code == 1
    assert '"plan" (row 4) must be below' in shown
    assert "but" not in shown


def test_a_bad_row_still_reserves_its_name(folder, run):
    plan = yaml.safe_load(DEFAULT.read_text())
    plan["message"][1]["next"] = {}
    plan["message"][2]["id"] = "read"
    (folder / "flow.yaml").write_text(yaml.safe_dump(plan))
    code, shown = run("check")
    assert code == 1
    assert "missing next.read" in shown
    assert 'already used by "read" (row 2)' in shown


def test_a_step_cannot_name_an_empty_usual_outcome(monkeypatch):
    monkeypatch.setattr(message.JudgeMessage, "usual", "")
    rows = yaml.safe_load(DEFAULT.read_text())["message"]
    with pytest.raises(ValueError, match="usual"):
        flow.prepare(rows, flow.MessagePiece)


def test_the_picture_stops_at_an_unconnected_usual_outcome(monkeypatch):
    monkeypatch.setattr(message.JudgeMessage, "usual", "agents")
    rows = yaml.safe_load(DEFAULT.read_text())["message"]
    del rows[2]["next"]["agents"]
    del rows[3]
    steps = flow.prepare(rows, flow.MessagePiece)
    picture = show_flow.picture(steps, {})
    assert "step_read ==> step_judge" in picture
    assert "step_judge ==>" not in picture
    assert "step_judge --> step_plan" in picture


def test_a_site_can_send_its_usual_path_through_an_agent(monkeypatch):
    monkeypatch.setattr(message.JudgeMessage, "usual", "agents")
    rows = yaml.safe_load(DEFAULT.read_text())["message"]
    steps = flow.prepare(rows, flow.MessagePiece)
    picture = show_flow.picture(steps, {})
    assert "step_judge ==> step_agents" in picture
    assert "step_agents ==> step_plan" in picture


def test_the_picture_uses_connected_outcomes_in_declaration_order(monkeypatch):
    read = message.ReadMessage
    monkeypatch.setattr(
        read,
        "Output",
        {
            **read.Output,
            "early": message.TurnResponse,
            "late": message.TurnResponse,
            "optional_judgment": message.Judged,
        },
    )
    monkeypatch.setattr(read, "optional", ("optional_judgment",))
    monkeypatch.setattr(read, "usual", "read")
    rows = yaml.safe_load(DEFAULT.read_text())["message"]
    rows[1]["next"].update(late="end", early="end")
    steps = flow.prepare(rows, flow.MessagePiece)
    picture = show_flow.picture(steps, {})
    assert "step_read -.->" not in picture
    assert picture.index("Can end here: early") < picture.index(
        "Can end here: late"
    )
