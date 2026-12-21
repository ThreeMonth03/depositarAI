"""Keep elapsed-time assertions out of checkout unit tests."""

import ast

import pytest

from conftest import static_marker_sets
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit

TEST_ROOT = repository_root() / "tests"
CLOCKS = {"monotonic", "perf_counter", "process_time", "thread_time", "time"}
CLOCKS |= {f"{name}_ns" for name in CLOCKS}
EXCEPTIONS = {
    # This socket test exercises a real watchdog.
    "catalog/test_transport.py": {"assert_slow_framing_obeys_deadline"},
}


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

    def elapsed(node):
        return (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Sub)
            and any(
                clock_call(operand, clocks)
                or isinstance(operand, ast.Name)
                and operand.id in samples
                for operand in (node.left, node.right)
            )
        )

    measured = assigned_names(nodes, elapsed)
    for node in nodes:
        if isinstance(node, ast.Assert):
            expression = node.test
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr.startswith("assert")
        ):
            expression = node
        else:
            continue
        if any(
            elapsed(part) or isinstance(part, ast.Name) and part.id in measured
            for part in ast.walk(expression)
        ):
            yield node.lineno


def test_unit_tests_do_not_assert_real_elapsed_time():
    violations = []
    for path in sorted(TEST_ROOT.rglob("test_*.py")):
        if "unit" not in next(static_marker_sets(path)):
            continue
        relative = path.relative_to(TEST_ROOT).as_posix()
        tree = ast.parse(path.read_bytes(), filename=relative)
        clocks = clock_names(tree)
        for function in ast.walk(tree):
            if isinstance(
                function, (ast.FunctionDef, ast.AsyncFunctionDef)
            ) and function.name not in EXCEPTIONS.get(relative, ()):
                violations.extend(
                    f"{relative}:{line}"
                    for line in elapsed_assertions(function, clocks)
                )
    assert not violations, (
        "Use a patched clock or injected deadline for elapsed-time checks.\n"
        + "\n".join(violations)
    )
