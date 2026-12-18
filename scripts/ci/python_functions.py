"""Locate Python definitions by lexical name independently of line wrapping."""

from __future__ import annotations

import ast
from collections import Counter

Definition = ast.FunctionDef | ast.AsyncFunctionDef


class Functions(ast.NodeVisitor):
    def __init__(self) -> None:
        self.nodes: dict[str, Definition] = {}
        self.parents: list[str] = []
        self.occurrences: Counter[str] = Counter()

    def visit_scope(self, node: Definition | ast.ClassDef) -> None:
        name = "::".join([*self.parents, node.name])
        self.occurrences[name] += 1
        occurrence = self.occurrences[name]
        unique = f"{node.name}#{occurrence}" if occurrence > 1 else node.name
        self.parents.append(unique)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.nodes["::".join(self.parents)] = node
        self.generic_visit(node)
        self.parents.pop()

    visit_FunctionDef = visit_scope
    visit_AsyncFunctionDef = visit_scope
    visit_ClassDef = visit_scope


def functions(source: str, path: str) -> dict[str, Definition]:
    visitor = Functions()
    visitor.visit(ast.parse(source, filename=path))
    return visitor.nodes
