"""Keep upper limits on real elapsed time out of the tests."""

import ast

from depositarai.operations.shared.paths import repository_root

TEST_ROOT = repository_root() / "tests"
CLOCKS = {"monotonic", "perf_counter", "process_time", "thread_time", "time"}
CLOCKS |= {f"{name}_ns" for name in CLOCKS}
UPPER_LIMITS = {"assertLess", "assertLessEqual"}


def import_aliases(node, allowed):
    return {
        alias.asname or alias.name
        for alias in node.names
        if alias.name in allowed
    }


def clock_names(tree):
    modules, names = {"time"}, set(CLOCKS)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(import_aliases(node, {"time"}))
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            names.update(import_aliases(node, CLOCKS))
    return names | {
        f"{module}.{name}" for module in modules for name in CLOCKS
    }


def clock_call(node, clocks):
    return isinstance(node, ast.Call) and ast.unparse(node.func) in clocks


def assigned_names(nodes, match):
    return {
        target.id
        for node in nodes
        if isinstance(node, ast.Assign) and match(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def elapsed_assertions(function, clocks):
    nodes = list(ast.walk(function))
    samples = assigned_names(nodes, lambda node: clock_call(node, clocks))

    def offset(node, operator):
        return (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, operator)
            and any(
                clock_call(operand, clocks)
                or isinstance(operand, ast.Name)
                and operand.id in samples
                for operand in (node.left, node.right)
            )
        )

    def elapsed(node):
        return offset(node, ast.Sub)

    measured = assigned_names(nodes, elapsed)
    deadlines = assigned_names(nodes, lambda node: offset(node, ast.Add))
    for node in nodes:
        if isinstance(node, ast.Assert):
            expression = node.test
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in UPPER_LIMITS
        ):
            expression = node
        else:
            continue
        parts = list(ast.walk(expression))
        names = {part.id for part in parts if isinstance(part, ast.Name)}
        compares_deadline = names & deadlines and any(
            clock_call(part, clocks) for part in parts
        )
        if (
            names & measured
            or compares_deadline
            or any(elapsed(part) for part in parts)
        ):
            yield node.lineno


def violations(source):
    tree = ast.parse(source)
    clocks = clock_names(tree)
    for function in ast.walk(tree):
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield from elapsed_assertions(function, clocks)


def test_no_test_limits_real_elapsed_time():
    found = [
        f"{path.relative_to(TEST_ROOT)}:{line}"
        for path in sorted(TEST_ROOT.rglob("test_*.py"))
        for line in violations(path.read_bytes())
    ]
    assert not found, (
        "A busy machine exceeds any limit on elapsed time. Use an event, a "
        "patched clock or tests/support/growth.py.\n" + "\n".join(found)
    )


def test_an_elapsed_limit_is_reported():
    source = TEST_ROOT / "ci/fixtures/elapsed_time_probe.py"
    assert sorted(violations(source.read_bytes())) == [8, 9, 12]
