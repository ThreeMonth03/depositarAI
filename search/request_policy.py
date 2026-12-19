"""Validate fixed model requests from source without importing those modules.

The host compares roots bound to committed source maps and API images.
The running API validates its own source before reusing scores.
Prompt text, schemas and other search flow may vary under the same policy.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import re
from functools import lru_cache
from pathlib import Path
from textwrap import dedent

from search.serialization import canonical_json

SOURCE_FILES = (
    "search/model_policy.py",
    "search/scope.py",
    "search/planning/model.py",
    "search/api/worker.py",
    "search/api/conversation/worker.py",
    "search/api/shared/model_transport.py",
    "search/reranker/contract.py",
    "search/api/retrieval/engine.py",
    "search/api/shared/backend.py",
    "search/transport/http.py",
    "search/api/shared/peers.py",
    "search/serialization.py",
)
BACKEND_CONTRACT_SOURCE = "search/api/shared/backend_contract.py"
MODEL_SLOT_SOURCE = "search/api/shared/model_slots.py"
MODEL_FIELDS = (
    "SCOPE_MODEL",
    "SCOPE_MODEL_DIGEST",
    "SCOPE_NUM_CTX",
    "SCOPE_NUM_PREDICT",
    "PLANNER_MODEL",
    "PLANNER_MODEL_DIGEST",
)
RERANKER_FIELDS = {
    "model_id": "MODEL_ID",
    "model_revision": "MODEL_REVISION",
    "max_candidates": "MAX_CANDIDATES",
    "max_passage_chars": "MAX_PASSAGE_CHARS",
    "max_request_bytes": "MAX_REQUEST_BYTES",
    "max_response_bytes": "MAX_RESPONSE_BYTES",
    "request_deadline_seconds": "REQUEST_DEADLINE_S",
    "inference_budget_seconds": "INFERENCE_BUDGET_S",
    "lock_wait_seconds": "LOCK_WAIT_S",
}
WIRE_IMPORTS = {
    "search/api/worker.py": (
        "json",
        "MAX_RESPONSE_BYTES",
        "validate_order",
        "validate_request",
        "service_address",
        "strict_json",
        "BackendBusy",
        "LocalBackend",
        "ModelTransport",
        "HTTPRequest",
        "UrllibTransport",
    ),
    "search/api/retrieval/engine.py": (
        "asyncio",
        "re",
        "time",
        "unicodedata",
        "ValidatedSearch",
        "LOCK_WAIT_S",
        "MAX_CANDIDATES",
        "RELEVANCE_FLOOR",
        "REQUEST_DEADLINE_S",
        "passage",
        "validate_ranking",
        "Busy",
        "BackendBusy",
        "BackendFailure",
        "BackendTimeout",
    ),
    "search/api/shared/backend.py": (
        "asyncio",
        "json",
        "ThreadPoolExecutor",
        "strict_json",
    ),
    "search/api/shared/model_transport.py": (
        "dataclasses",
        "json",
        "urllib.parse",
        "MAX_REQUEST_BYTES",
        "OLLAMA_BASE_URL",
        "strict_json",
        "HTTPResponse",
        "UrllibTransport",
        "service_address",
    ),
    "search/transport/http.py": (
        "dataclass",
        "math",
        "time",
        "Any",
        "Optional",
        "urllib.error",
        "urllib.request",
    ),
    "search/api/shared/peers.py": ("ipaddress", "socket"),
    "search/serialization.py": ("json",),
}
WIRE_NODES = {
    "search/reranker/contract.py": (
        (ast.FunctionDef, "validate_request"),
        (ast.FunctionDef, "_finite"),
        (ast.FunctionDef, "validate_ranking"),
        (ast.FunctionDef, "validate_order"),
    ),
    "search/api/shared/backend.py": (
        (ast.ClassDef, "BackendFailure"),
        (ast.ClassDef, "BackendTimeout"),
        (ast.ClassDef, "BackendBusy"),
        (ast.FunctionDef, "_bounded"),
        (ast.ClassDef, "LocalBackend"),
    ),
    "search/transport/http.py": (
        (ast.ClassDef, "HTTPRequest"),
        (ast.ClassDef, "HTTPResponse"),
        (ast.ClassDef, "_NoRedirect"),
        (ast.ClassDef, "UrllibTransport"),
    ),
    "search/api/shared/peers.py": ((ast.FunctionDef, "service_address"),),
    "search/serialization.py": ((ast.FunctionDef, "strict_json"),),
    # Which query text ranks each passage, how passages split into calls,
    # how separate calls merge, and how often a busy reranker is asked again.
    "search/api/retrieval/engine.py": (
        (ast.FunctionDef, "_chinese"),
        (ast.FunctionDef, "ranking_queries"),
        (ast.FunctionDef, "ranking_calls"),
        (ast.FunctionDef, "merged_ranking"),
        (ast.AsyncFunctionDef, "rank_when_free"),
    ),
}
WIRE_DECLARATIONS = {
    **WIRE_NODES,
    "search/api/worker.py": ((ast.FunctionDef, "run"),),
    "search/api/retrieval/engine.py": (
        *WIRE_NODES["search/api/retrieval/engine.py"],
        (ast.ClassDef, "RetrievalEngine"),
    ),
    "search/api/shared/model_transport.py": (
        (ast.ClassDef, "ModelTransport"),
    ),
}
WIRE_ASSIGNMENTS = {
    "search/reranker/contract.py": (
        *RERANKER_FIELDS.values(),
        "RELEVANCE_FLOOR",
    ),
    "search/api/shared/backend.py": (
        "MAX_WORKER_BYTES",
        "MAX_WORKER_THREADS",
    ),
    "search/api/retrieval/engine.py": (
        "_HAN",
        "_OTHER",
        "RERANK_BUSY_PAUSES_S",
    ),
}
_RETRIEVAL_ENGINE = "search/api/retrieval/engine.py"
_RANK_CACHE_METHODS = (
    (ast.FunctionDef, "__init__"),
    (ast.AsyncFunctionDef, "_rank_group"),
    (ast.AsyncFunctionDef, "_rank_groups"),
)
_SESSION_CACHE_METHODS = (
    (ast.FunctionDef, "_score_cache_identity"),
    (ast.FunctionDef, "_score_session_active"),
    (ast.FunctionDef, "forget_scores"),
    (ast.FunctionDef, "_remember_scores"),
    (ast.FunctionDef, "_cached_scores"),
)
_SESSION_CACHE_IMPORTS = ("Path", "runtime_request_policy_sha256")
_RANK_CACHE_IMPORTS = (
    "OrderedDict",
    "hashlib",
    "MODEL_ID",
    "MODEL_REVISION",
    "validate_request",
)
_RANK_CACHE_SIZE = "RERANK_SCORE_CACHE_SIZE"
_RANK_CLOCK_NAMES = ("start", "deadline")

BINDING_FIELDS = {
    "arg": "arg",
    "FunctionDef": "name",
    "AsyncFunctionDef": "name",
    "ClassDef": "name",
    "ExceptHandler": "name",
    "MatchAs": "name",
    "MatchStar": "name",
    "MatchMapping": "rest",
}


class SharedRequestPolicyError(ValueError):
    """Closed diagnostics without source text, prompts or host paths."""


def _require(condition):
    if not condition:
        raise SharedRequestPolicyError("shared_request_policy_unsupported")


def _one(values):
    values = list(values)
    _require(len(values) == 1)
    return values[0]


def _named(body, kind, name):
    return _one(
        node for node in body if isinstance(node, kind) and node.name == name
    )


def _assignment_node(body, name):
    return _one(
        node
        for node in body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == name
    )


def _assignment(body, name):
    return _assignment_node(body, name).value


def _fields(node):
    _require(isinstance(node, ast.Dict))
    names = [ast.literal_eval(key) for key in node.keys]
    _require(
        all(type(key) is str for key in names)
        and len(set(names)) == len(names)
    )
    return dict(zip(names, node.values))


def _value(node, constants, attributes=None):
    # Only the existing fixed constant references and self attributes resolve.
    # Calls, expressions and arbitrary candidate code are never evaluated.
    if isinstance(node, ast.Name):
        _require(node.id in constants)
        return constants[node.id]
    if isinstance(node, ast.Attribute):
        attributes = {} if attributes is None else attributes
        _require(
            isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr in attributes
        )
        return attributes[node.attr]
    return ast.literal_eval(node)


def _request(node, constants, attributes=None):
    fields = _fields(node)
    _require(
        set(fields)
        in (
            {
                "model",
                "messages",
                "stream",
                "think",
                "format",
                "options",
                "keep_alive",
            },
            {
                "model",
                "messages",
                "stream",
                "think",
                "truncate",
                "shift",
                "format",
                "options",
                "keep_alive",
            },
        )
    )
    values = {
        key: _value(value, constants, attributes)
        for key, value in fields.items()
        if key not in {"messages", "format", "options"}
    }
    options = fields["options"]
    values["options"] = (
        {
            key: _value(value, constants, attributes)
            for key, value in _fields(options).items()
        }
        if isinstance(options, ast.Dict)
        else _value(options, constants)
    )
    return values


def _transport(call, role):
    _require(
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "ModelTransport"
        and len(call.args) == 1
        and ast.literal_eval(call.args[0]) == role
        and len(call.keywords) == 1
        and call.keywords[0].arg == "keep_alive"
    )
    value = ast.literal_eval(call.keywords[0].value)
    _require(type(value) is int and value == -1)
    return value


def _wire_integer(node, *, allow_product=False):
    # The existing byte cap is written as two fixed integer literals.
    # Keep that representation without evaluating general source expressions.
    if isinstance(node, ast.BinOp):
        _require(allow_product and isinstance(node.op, ast.Mult))
        left, right = ast.literal_eval(node.left), ast.literal_eval(node.right)
        _require(
            type(left) is int
            and type(right) is int
            and 0 < left <= 2**31
            and 0 < right <= 2**31
        )
        value = left * right
    else:
        value = ast.literal_eval(node)
    _require(type(value) is int and 0 < value <= 2**31)
    return value


def _reranker(body):
    values = {}
    for name, constant in RERANKER_FIELDS.items():
        node = _assignment(body, constant)
        values[name] = (
            ast.literal_eval(node)
            if name in {"model_id", "model_revision"}
            else _wire_integer(
                node, allow_product=constant == "MAX_REQUEST_BYTES"
            )
        )
    for name in ("model_id", "model_revision"):
        value = values[name]
        _require(
            type(value) is str
            and 1 <= len(value) <= 256
            and value.isascii()
            and all(33 <= ord(character) <= 126 for character in value)
        )
    _require(
        re.fullmatch(r"[0-9a-f]{40}", values["model_revision"]) is not None
    )
    return values


def _ast_sha256(nodes):
    normalized = copy.deepcopy(nodes)
    for node in normalized:
        for part in ast.walk(node):
            if (
                isinstance(
                    part, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                )
                and part.body
            ):
                first = part.body[0]
                if (
                    isinstance(first, ast.Expr)
                    and isinstance(first.value, ast.Constant)
                    and type(first.value.value) is str
                ):
                    part.body.pop(0)
    return hashlib.sha256(
        canonical_json(
            [ast.dump(node, include_attributes=False) for node in normalized]
        )
    ).hexdigest()


def _wire_imports(tree, names):
    selected, found = [], []
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        aliases = [alias for alias in node.names if alias.name in names]
        if aliases:
            selected.append(
                {
                    "module": getattr(node, "module", None),
                    "level": getattr(node, "level", 0),
                    "names": sorted(
                        (alias.name, alias.asname) for alias in aliases
                    ),
                }
            )
            found.extend(alias.name for alias in aliases)
    _require(sorted(found) == sorted(names))
    return sorted(selected, key=canonical_json)


def _scope_nodes(body):
    pending = list(body)
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pending.extend(node.decorator_list)
            pending.extend(node.args.defaults)
            pending.extend(
                value for value in node.args.kw_defaults if value is not None
            )
        elif isinstance(node, ast.ClassDef):
            pending.extend(node.decorator_list + node.bases + node.keywords)
        else:
            pending.extend(ast.iter_child_nodes(node))


def _stored_name(node):
    if not isinstance(node, (ast.Name, ast.Attribute, ast.Subscript)) or not (
        isinstance(node.ctx, (ast.Store, ast.Del))
    ):
        return None
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _binding_names(node):
    if isinstance(node, ast.alias):
        return [node.asname or node.name.partition(".")[0]]
    field = BINDING_FIELDS.get(type(node).__name__)
    name = getattr(node, field) if field else _stored_name(node)
    return [name] if name else []


def _guard_bindings(body, names, allowed):
    approved = {id(node) for node in allowed}
    for node in _scope_nodes(body):
        for name in _binding_names(node):
            _require(
                name != "*" and (name not in names or id(node) in approved)
            )


def _module_bindings(tree, declarations, imports, assignments):
    allowed = [_named(tree.body, kind, name) for kind, name in declarations]
    allowed.extend(
        _assignment_node(tree.body, name).targets[0] for name in assignments
    )
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            allowed.extend(
                alias for alias in node.names if alias.name in imports
            )
    names = {name for _, name in declarations} | set(assignments)
    names.update(name.partition(".")[0] for name in imports)
    _guard_bindings(tree.body, names, allowed)


def _partial_class_bindings(tree, name, names):
    owner = _named(tree.body, ast.ClassDef, name)
    _require(
        not owner.bases
        and not owner.keywords
        and not owner.decorator_list
        and not getattr(owner, "type_params", [])
    )
    methods = [
        node
        for node in owner.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in names
    ]
    _guard_bindings(owner.body, names, methods)
    return methods


def _rank_clock(search):
    return [_assignment_node(search.body, name) for name in _RANK_CLOCK_NAMES]


def _rank_deadline_parameter(search):
    return [
        (arg, value)
        for arg, value in zip(search.args.kwonlyargs, search.args.kw_defaults)
        if arg.arg == "request_deadline"
    ]


def _engine_bindings(tree, imports, cache_methods):
    methods = _partial_class_bindings(
        tree,
        "RetrievalEngine",
        {"search", "rerank_candidates", *(name for _, name in cache_methods)},
    )
    names = set(imports) | {"call"}
    if cache_methods:
        names.add(_RANK_CACHE_SIZE)
    for method in methods:
        if method.name == "search":
            allowed = [_named(method.body, ast.AsyncFunctionDef, "call")]
            if cache_methods:
                _guard_bindings(
                    [method.args, *method.body],
                    set(_RANK_CLOCK_NAMES) | {"request_deadline"},
                    [node.targets[0] for node in _rank_clock(method)]
                    + [arg for arg, _ in _rank_deadline_parameter(method)],
                )
        elif method.name == "rerank_candidates":
            allowed = [
                _one(arg for arg in method.args.args if arg.arg == "call")
            ]
        else:
            allowed = []
        _guard_bindings([method.args, *method.body], names, allowed)


def _wire_bindings(trees, imports, assignments, cache_methods, declarations):
    # Own only the selected names and their known lexical scopes. This does
    # not interpret source or track dynamic exec/getattr/setattr behavior.
    for relative, names in declarations.items():
        _module_bindings(
            trees[relative],
            names,
            imports.get(relative, ()),
            assignments.get(relative, ()),
        )
    relative = "search/api/worker.py"
    worker_functions = declarations[relative]
    names = set(imports[relative]) | {name for _, name in worker_functions}
    for kind, name in worker_functions:
        function = _named(trees[relative].body, kind, name)
        _guard_bindings([function.args, *function.body], names, [])
    _engine_bindings(
        trees[_RETRIEVAL_ENGINE], imports[_RETRIEVAL_ENGINE], cache_methods
    )
    _partial_class_bindings(
        trees["search/api/shared/model_transport.py"],
        "ModelTransport",
        {"__init__", "send"},
    )


def _worker_operation(tree, operation):
    run = _named(tree.body, ast.FunctionDef, "run")
    branches = (
        node
        for node in run.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "operation"
        and len(node.test.comparators) == 1
        and isinstance(node.test.comparators[0], ast.Constant)
        and node.test.comparators[0].value == operation
    )
    return _one(branches)


def _rerank_call(node):
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "call"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "rerank"
    )


def _stage_link(methods, call, cache_methods):
    owner = _one(method for method in methods if call in ast.walk(method))
    if owner.name == "search":
        return
    search = _named(methods, ast.AsyncFunctionDef, "search")
    link = _one(
        node
        for node in ast.walk(search)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "rerank_candidates"
    )
    arguments = ("request", "result", "found", "call")
    if cache_methods:
        arguments += ("deadline",)
    if (ast.FunctionDef, "_score_cache_identity") in cache_methods:
        arguments += ("session",)
    expected = ast.Assign(
        targets=[ast.Name(id="found", ctx=ast.Store())],
        value=ast.Await(
            value=ast.Call(
                func=ast.Attribute(
                    value=ast.Name(id="self", ctx=ast.Load()),
                    attr="rerank_candidates",
                    ctx=ast.Load(),
                ),
                args=[ast.Name(id=name, ctx=ast.Load()) for name in arguments],
                keywords=[],
            )
        ),
    )
    _require(
        any(
            ast.dump(node) == ast.dump(expected) and link in ast.walk(node)
            for node in search.body
        )
    )


def _engine_rerank(tree, cache_methods):
    engine = _named(tree.body, ast.ClassDef, "RetrievalEngine")
    # The existing stage was extracted from search into a named helper. Bind
    # its actual wire operation, independently of that method boundary.
    methods = [
        node
        for node in engine.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name in {"search", "rerank_candidates"}
    ]
    names = [method.name for method in methods]
    _require(len(names) == len(set(names)))
    call = _one(
        node
        for method in methods
        for node in ast.walk(method)
        if _rerank_call(node)
    )
    _stage_link(methods, call, cache_methods)
    boundary = _one(
        node
        for method in methods
        for node in ast.walk(method)
        if isinstance(node, ast.Try) and call in ast.walk(node)
    )
    search = _named(methods, ast.AsyncFunctionDef, "search")
    return (
        boundary,
        _named(search.body, ast.AsyncFunctionDef, "call"),
        *(_rank_clock(search) if cache_methods else ()),
        *(value for _, value in _rank_deadline_parameter(search)),
        *(_named(engine.body, kind, name) for kind, name in cache_methods),
    )


def _rank_cache_methods(tree):
    engine = _named(tree.body, ast.ClassDef, "RetrievalEngine")
    cache_names = {
        name for _, name in _RANK_CACHE_METHODS if name != "__init__"
    }
    if any(getattr(node, "name", None) in cache_names for node in engine.body):
        if any(
            getattr(node, "name", None) == "_score_cache_identity"
            for node in engine.body
        ):
            return _RANK_CACHE_METHODS + _SESSION_CACHE_METHODS
        return _RANK_CACHE_METHODS
    return ()


def _backend_deadline_nodes(trees, imports, assignments, declarations):
    relative = "search/api/shared/backend.py"
    body = trees[relative].body
    name = "CallDeadline"
    if not any(getattr(node, "name", None) == name for node in body):
        return ()
    imports[relative] += ("ContextVar", "Event", "time")
    assignments[relative] += ("current_deadline",)
    declarations[relative] += ((ast.ClassDef, name),)
    return (
        _named(body, ast.ClassDef, name),
        _assignment(body, "current_deadline"),
    )


def _reranker_deadline_nodes(trees, imports, assignments, declarations):
    worker = "search/api/worker.py"
    contract = "search/reranker/contract.py"
    header = "DEADLINE_HEADER"
    if not any(
        isinstance(node, ast.Assign)
        and _stored_name(node.targets[0]) == header
        for node in trees[contract].body
    ):
        return ()
    imports[worker] += (
        header,
        "REQUEST_DEADLINE_S",
        "BackendTimeout",
        "CallDeadline",
        "current_deadline",
    )
    imports["search/transport/http.py"] += ("socket",)
    assignments[contract] += (header,)
    declarations[worker] += ((ast.FunctionDef, "_rerank_reply"),)
    return (
        _assignment(trees[contract].body, header),
        _named(trees[worker].body, ast.FunctionDef, "_rerank_reply"),
    )


def _absolute_deadline_nodes(trees, imports, assignments, declarations):
    backend = "search/api/shared/backend.py"
    http = "search/transport/http.py"
    imports[_RETRIEVAL_ENGINE] += ("before_rerank_deadline",)
    imports[backend] += ("contextmanager", "SHUT_RDWR", "Lock")
    imports[http] += ("partial", "HTTPConnection")
    assignments[backend] += ("rerank_deadline",)
    additions = {
        backend: ((ast.FunctionDef, "before_rerank_deadline"),),
        http: (
            (ast.ClassDef, "_BoundConnection"),
            (ast.ClassDef, "_BoundHTTP"),
        ),
    }
    for relative, names in additions.items():
        declarations[relative] += names
    return (
        _assignment(trees[backend].body, "rerank_deadline"),
        *(
            _named(trees[relative].body, kind, name)
            for relative, names in additions.items()
            for kind, name in names
        ),
    )


def _project_deadline_statements(node, current, legacy):
    expected = [ast.dump(part) for part in ast.parse(dedent(current)).body]
    statements, start, end = _one(_statement_matches(node, expected))
    statements[start:end] = ast.parse(dedent(legacy)).body


def _project_deadline_adapter(trees):
    backend = trees["search/api/shared/backend.py"].body
    deadline = _named(backend, ast.ClassDef, "CallDeadline")
    implementation = {
        "__init__": """
            def __init__(self, timeout):
                self.expires = time.monotonic() + timeout
                self.stopped = Event()
        """,
        "bind_socket": "",
        "cancel": "",
    }
    _project_deadline_methods(deadline, implementation)
    adapter = _named(backend, ast.ClassDef, "LocalBackend")
    call = _named(adapter.body, ast.AsyncFunctionDef, "call")
    _project_deadline_statements(
        call,
        """
        expires = rerank_deadline.get() if operation == "rerank" else None
        deadline = CallDeadline(timeout, expires=expires)
        """,
        "deadline = CallDeadline(timeout)",
    )
    _project_deadline_statements(
        call, "deadline.cancel()", "deadline.stopped.set()"
    )


def _project_deadline_methods(owner, replacements):
    for name, body in replacements.items():
        method = _named(owner.body, ast.FunctionDef, name)
        index = owner.body.index(method)
        owner.body[index : index + 1] = ast.parse(dedent(body)).body


def _project_deadline_wire(trees):
    # Preserve the reviewed wire identity for replay. The full projection
    # also binds the live deadline and cancellation implementation.
    projected = copy.deepcopy(trees)
    _project_deadline_adapter(projected)
    engine = projected[_RETRIEVAL_ENGINE].body
    _project_deadline_statements(
        _named(engine, ast.AsyncFunctionDef, "rank_when_free"),
        """
        with before_rerank_deadline(deadline):
            return await attempt(left)
        """,
        "return await attempt(left)",
    )
    worker = _worker_operation(projected["search/api/worker.py"], "rerank")
    constructor = _one(
        node
        for node in ast.walk(worker)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "UrllibTransport"
    )
    constructor.keywords = []
    http = projected["search/transport/http.py"].body
    _project_deadline_methods(
        _named(http, ast.ClassDef, "UrllibTransport"),
        {
            "__init__": """
                def __init__(self) -> None:
                    self._opener = urllib.request.build_opener(
                        urllib.request.ProxyHandler({}), _NoRedirect()
                    )
            """,
        },
    )
    return projected


# Project the reviewed diagnostics onto the pre-capture wire AST. Match exact
# statement sequences so changes inside a request, deadline or cache path
# still affect the policy. The old AST remains valid for existing providers.
_RERANKER_DIAGNOSTICS = {
    "model_metrics": (
        ("tick = time.perf_counter()", ""),
        ("_record_rerank_metrics(response, url, tick)", ""),
    ),
    "worker": (
        (
            """
            digests = reranker_digests(response.headers)
            if digests is not None:
                value["_reranker_digests"] = digests
            return value
            """,
            "return value",
        ),
    ),
    "boundary": (
        (
            # Both forms leave rank validation to validate_ranking.
            (
                'digests = value.pop("_reranker_digests", None)',
                'digests = value.pop("_reranker_digests", None)'
                " if value is not None else None",
            ),
            "",
        ),
        (
            "return order, scores, tuple(digests) if digests else None",
            "return order, scores",
        ),
        (
            """
            parts, learned = await self._rank_groups(
                request, found.rows, rank, remaining, identity, reuse,
                result["_rerank_capture"],
            )
            """,
            """
            parts, learned = await self._rank_groups(
                request, found.rows, rank, remaining, identity, reuse,
                result.get("_rerank_inputs"),
            )
            """,
        ),
    ),
    "_rank_groups": (
        (
            """
            order, scores, sent, versions = await self._rank_group(
                payload, rank, learned, identity, reuse
            )
            if inputs is not None:
                _record_rank_group(inputs, rows, group, payload, sent)
                inputs["versions"].update(versions)
            """,
            """
            order, scores = await self._rank_group(
                payload, rank, learned, identity, reuse
            )
            if inputs is not None:
                for i, document in zip(
                    group, payload["passages"], strict=True
                ):
                    dataset_id = rows[i]["dataset_id"]
                    inputs[dataset_id] = (text, text_sha256(document))
            """,
        ),
    ),
    "_rank_group": (
        (
            """
            if identity is None:
                order, scores, version = await rank(payload)
                return (
                    order, scores, range(len(payload["passages"])), {version}
                )
            """,
            """
            if identity is None:
                return await rank(payload)
            """,
        ),
        (
            "scores, missing, versions = self._cached_scores(keys, reuse)",
            "scores, missing = self._cached_scores(keys, reuse)",
        ),
        (
            """
            order, fresh, version = await rank(
                {"query": text, "passages": [passages[i] for i in missing]}
            )
            versions.add(version)
            """,
            """
            order, fresh = await rank(
                {"query": text, "passages": [passages[i] for i in missing]}
            )
            """,
        ),
        ("return order, None, missing, versions", "return order, None"),
        (
            "learned[keys[i]] = score, version\nscores[i] = score",
            "scores[i] = learned[keys[i]] = score",
        ),
        (
            """
            return (sorted(range(len(scores)), key=lambda i: (-scores[i], i)),
                    scores, missing, versions)
            """,
            """
            return sorted(range(len(scores)), key=lambda i: (-scores[i], i)
            ), scores
            """,
        ),
    ),
    "_cached_scores": (
        ("versions = set()", ""),
        (
            "scores[i], version = hit[0]\nversions.add(version)",
            "scores[i] = hit[0]",
        ),
        (
            """
            return scores, [
                i for i, score in enumerate(scores) if score is None
            ], versions
            """,
            """
            return scores, [
                i for i, score in enumerate(scores) if score is None
            ]
            """,
        ),
    ),
}


def _statement_matches(node, expected):
    for child in ast.walk(node):
        for name in ("body", "orelse", "finalbody"):
            statements = getattr(child, name, None)
            if not isinstance(statements, list):
                continue
            dumps = [ast.dump(statement) for statement in statements]
            for start in range(len(dumps) - len(expected) + 1):
                end = start + len(expected)
                if dumps[start:end] == expected:
                    yield statements, start, end


def _without_reranker_diagnostics(node, name):
    changes = _RERANKER_DIAGNOSTICS.get(name)
    if changes is None:
        return node
    projected = copy.deepcopy(node)
    for current, legacy in changes:
        forms = (current,) if isinstance(current, str) else current
        matches = []
        for form in forms:
            expected = [
                ast.dump(part) for part in ast.parse(dedent(form)).body
            ]
            matches.extend(_statement_matches(projected, expected))
        if len(matches) != 1:
            return node
        statements, start, end = matches[0]
        statements[start:end] = ast.parse(dedent(legacy)).body
    return projected


def _reranker_wire_operations(trees, tree, cache_methods):
    worker = _worker_operation(trees["search/api/worker.py"], "rerank")
    worker = _without_reranker_diagnostics(worker, "model_metrics")
    boundary, *methods = _engine_rerank(tree, cache_methods)
    return (
        _without_reranker_diagnostics(worker, "worker"),
        _without_reranker_diagnostics(boundary, "boundary"),
        *(
            _without_reranker_diagnostics(node, getattr(node, "name", None))
            for node in methods
        ),
    )


def _reranker_wire(trees, *, absolute_deadline=False):
    tree = trees[_RETRIEVAL_ENGINE]
    cache_methods = _rank_cache_methods(tree)
    imports, assignments = WIRE_IMPORTS.copy(), WIRE_ASSIGNMENTS.copy()
    declarations = WIRE_DECLARATIONS.copy()
    if cache_methods:
        # Bind the code that selects misses and reconstructs rankings along
        # with the HTTP call. Older reviewed sources retain their digest.
        imports[_RETRIEVAL_ENGINE] += _RANK_CACHE_IMPORTS
        assignments[_RETRIEVAL_ENGINE] += (_RANK_CACHE_SIZE,)
    if (ast.FunctionDef, "_score_cache_identity") in cache_methods:
        imports[_RETRIEVAL_ENGINE] += _SESSION_CACHE_IMPORTS
    deadlines = _backend_deadline_nodes(
        trees, imports, assignments, declarations
    )
    deadlines += _reranker_deadline_nodes(
        trees, imports, assignments, declarations
    )
    if absolute_deadline:
        deadlines += _absolute_deadline_nodes(
            trees, imports, assignments, declarations
        )
    _wire_bindings(trees, imports, assignments, cache_methods, declarations)
    nodes = [
        *_reranker_wire_operations(trees, tree, cache_methods),
        *deadlines,
        _assignment(
            trees["search/api/shared/backend.py"].body, "MAX_WORKER_BYTES"
        ),
        _assignment(
            trees["search/reranker/contract.py"].body, "RELEVANCE_FLOOR"
        ),
        *(
            _assignment(tree.body, name)
            for name in assignments[_RETRIEVAL_ENGINE]
        ),
    ]
    for relative, names in WIRE_NODES.items():
        nodes.extend(
            _named(trees[relative].body, kind, name) for kind, name in names
        )
    imports = {
        relative: _wire_imports(trees[relative], names)
        for relative, names in imports.items()
    }
    return hashlib.sha256(
        canonical_json({"ast_sha256": _ast_sha256(nodes), "imports": imports})
    ).hexdigest()


def _reranker_wire_policies(trees):
    backend = trees["search/api/shared/backend.py"].body
    if not any(
        getattr(node, "name", None) == "before_rerank_deadline"
        for node in backend
    ):
        return {"reranker_wire_sha256": _reranker_wire(trees)}
    return {
        "reranker_wire_sha256": _reranker_wire(_project_deadline_wire(trees)),
        "reranker_deadline_sha256": _reranker_wire(
            trees, absolute_deadline=True
        ),
    }


def _source_ast(path):
    _require(not path.is_symlink())
    with path.open("rb") as stream:
        raw = stream.read(512 * 1024 + 1)
    _require(len(raw) <= 512 * 1024)
    return ast.parse(raw)


def _relocated_import(tree, module, level, names):
    expected = sorted((name, None) for name in names)
    return _one(
        node
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.module == module
        and node.level == level
        and sorted((alias.name, alias.asname) for alias in node.names)
        == expected
    )


def _project_local_backend(root, trees):
    """Read the relocated adapter using the reviewed wire representation."""
    backend = trees["search/api/shared/backend.py"]
    worker = trees["search/api/worker.py"]
    engine = trees[_RETRIEVAL_ENGINE]
    contract = _source_ast(root / BACKEND_CONTRACT_SOURCE)
    errors = ("BackendBusy", "BackendFailure", "BackendTimeout")
    backend_names = (*errors, "CallDeadline", "rerank_deadline")
    worker_names = (
        "BackendBusy",
        "BackendTimeout",
        "CallDeadline",
        "current_deadline",
    )
    engine_names = (*errors, "before_rerank_deadline")
    contract_import = _relocated_import(
        backend, "backend_contract", 1, backend_names
    )
    worker_import = _relocated_import(
        worker, "shared.backend", 1, ("LocalBackend",)
    )
    worker_contract = _relocated_import(
        worker, "shared.backend_contract", 1, worker_names
    )
    settings = _relocated_import(worker, "shared.config", 1, ("Settings",))
    _relocated_import(
        engine, "shared.backend_contract", 2, engine_names
    ).module = "shared.backend"
    _module_bindings(backend, (), backend_names, ())
    _module_bindings(
        worker,
        ((ast.ClassDef, "APIBackend"),),
        ("LocalBackend", "Settings", *worker_names),
        (),
    )

    composition = _named(worker.body, ast.ClassDef, "APIBackend")
    expected = ast.parse(
        "class APIBackend(LocalBackend):\n"
        "    def dispatch(self, operation, payload):\n"
        "        return run(operation, payload, Settings.from_environment())"
    )
    _require(_ast_sha256([composition]) == _ast_sha256(expected.body))
    worker.body.remove(composition)
    worker.body.remove(settings)
    worker.body.remove(worker_contract)
    worker_import.names.extend(worker_contract.names)

    adapter = _named(backend.body, ast.ClassDef, "LocalBackend")
    dispatch = _named(adapter.body, ast.FunctionDef, "dispatch")
    _project_deadline_statements(
        dispatch,
        "raise NotImplementedError",
        "from search.api.worker import run\n"
        "from search.api.shared.config import Settings\n"
        "return run(operation, payload, Settings.from_environment())",
    )
    backend.body.remove(contract_import)

    # The adapter and contract both import the same context manager.
    manager = _relocated_import(contract, "contextlib", 0, ("contextmanager",))
    _relocated_import(backend, "contextlib", 0, ("contextmanager",))
    _module_bindings(contract, (), ("contextmanager",), ())
    backend.body.extend(node for node in contract.body if node is not manager)


def _model_slot_policy(root, worker, *, relocated):
    if not any(
        isinstance(node, ast.ImportFrom)
        and node.module == "shared.model_slots"
        and any(alias.name == "send_model" for alias in node.names)
        for node in worker.body
    ):
        return {}
    _require(
        _wire_imports(worker, ("send_model",))
        == [
            {
                "module": "shared.model_slots",
                "level": 1,
                "names": [("send_model", None)],
            }
        ]
    )
    _module_bindings(worker, (), ("send_model",), ())
    slots = _source_ast(root / MODEL_SLOT_SOURCE)
    if relocated:
        _relocated_import(
            slots,
            "backend_contract",
            1,
            ("BackendBusy", "BackendTimeout", "current_deadline"),
        ).module = "backend"
        for name, module in (("logging", "heapq"), ("time", "threading")):
            statement = _one(
                node
                for node in slots.body
                if isinstance(node, ast.Import)
                and [(item.name, item.asname) for item in node.names]
                == [(name, None)]
            )
            previous = _one(
                node
                for node in slots.body
                if isinstance(node, ast.ImportFrom) and node.module == module
            )
            slots.body.remove(statement)
            slots.body.insert(slots.body.index(previous) + 1, statement)
    return {"model_slots_sha256": _ast_sha256([slots])}


def _planner_chat(call, generate):
    """Recognize the pinned planner's fixed final-channel framing."""
    _require(len(call.func.value.args) == 1 and not call.func.value.keywords)
    options = [(kw.arg, ast.literal_eval(kw.value)) for kw in call.keywords]
    modes = {
        argument.arg: default
        for argument, default in zip(
            generate.args.kwonlyargs, generate.args.kw_defaults
        )
    }
    _require(options[:1] == [("think", "low")])
    if "constrain_final" not in modes:
        _require(len(options) == 1)
        return
    _require(
        len(options) == 2
        and options[1][0] == "constrain_final"
        and options[1][1] is True
        and ast.literal_eval(modes["constrain_final"]) is False
    )
    framing = _one(
        node
        for node in generate.body
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "constrain_final"
    )
    expected = ast.parse(
        "if constrain_final:\n"
        '    body["messages"].append({"role": "assistant", "content": " "})'
    ).body[0]
    _require(ast.dump(framing) == ast.dump(expected))


def _projection(root):
    root = Path(root)
    trees = {
        relative: _source_ast(root / relative) for relative in SOURCE_FILES
    }
    relocated = (root / BACKEND_CONTRACT_SOURCE).exists()
    if relocated:
        _project_local_backend(root, trees)
    policy = trees[SOURCE_FILES[0]]
    constants = {
        name: ast.literal_eval(_assignment(policy.body, name))
        for name in MODEL_FIELDS
    }
    classifier = _named(
        trees[SOURCE_FILES[1]].body, ast.ClassDef, "OllamaScopeClassifier"
    )
    attributes = {
        name: _value(_assignment(classifier.body, name), constants)
        for name in (
            "model",
            "model_digest",
            "num_ctx",
            "num_predict",
            "thinking",
        )
    }
    complete = _named(classifier.body, ast.FunctionDef, "_complete")
    scope = _request(
        _assignment(complete.body, "payload"), constants, attributes
    )
    scope["model_digest"] = attributes["model_digest"]
    _require(
        scope["stream"] is False
        and scope["think"] is False
        and scope["truncate"] is False
        and scope["shift"] is False
    )

    planner_module = trees[SOURCE_FILES[2]]
    constants["OPTIONS"] = ast.literal_eval(
        _assignment(planner_module.body, "OPTIONS")
    )
    planner_class = _named(planner_module.body, ast.ClassDef, "LocalPlanner")
    generate = _named(planner_class.body, ast.FunctionDef, "generate")
    # The production call below verifies this value.
    constants["think"] = "low"
    planner = _request(_assignment(generate.body, "body"), constants)
    planner["model_digest"] = constants["PLANNER_MODEL_DIGEST"]
    _require(planner["stream"] is False)

    scope_calls = (
        node
        for node in ast.walk(trees[SOURCE_FILES[3]])
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "ModelTransport"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "scope"
    )
    scope["production_keep_alive"] = _transport(_one(scope_calls), "scope")
    planner_calls = (
        (node, node.func.value)
        for node in ast.walk(trees[SOURCE_FILES[4]])
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "generate"
        and isinstance(node.func.value, ast.Call)
        and isinstance(node.func.value.func, ast.Name)
        and node.func.value.func.id == "LocalPlanner"
    )
    call, constructor = _one(planner_calls)
    _planner_chat(call, generate)
    planner["production_keep_alive"] = _transport(
        constructor.args[0], "answer"
    )
    transport = _named(
        trees[SOURCE_FILES[5]].body, ast.ClassDef, "ModelTransport"
    )
    methods = [
        _named(transport.body, ast.FunctionDef, name)
        for name in ("__init__", "send")
    ]
    return {
        "scope": scope,
        "planner": planner,
        "reranker": _reranker(trees[SOURCE_FILES[6]].body),
        "transport_sha256": _ast_sha256(methods),
        **_reranker_wire_policies(trees),
        **_model_slot_policy(
            root, trees["search/api/worker.py"], relocated=relocated
        ),
    }


def validate_shared_request_policy(baseline_source, candidate_source):
    """Compare reviewed fixed model requests without importing either source.

    Baseline is the host-verified production source (currently 9701e7b). The
    host separately checks Ollama's queue/parallel settings and the existing
    reranker lock. Matching request context/options and fixed reranker model/
    wire limits avoids incompatible shared requests. This check neither
    schedules requests nor prevents model management traffic.
    """
    try:
        baseline = _projection(baseline_source)
        candidate = (
            baseline
            if baseline_source == candidate_source
            else _projection(candidate_source)
        )
        canonical = canonical_json(baseline)
        if canonical != canonical_json(candidate):
            raise SharedRequestPolicyError("shared_request_policy_changed")
        return {
            "schema_version": 1,
            "status": "compatible",
            "request_policy_sha256": hashlib.sha256(canonical).hexdigest(),
            "policy": baseline,
        }
    except SharedRequestPolicyError:
        raise
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        SyntaxError,
        RecursionError,
    ):
        raise SharedRequestPolicyError(
            "shared_request_policy_unsupported"
        ) from None


@lru_cache(maxsize=1)
def runtime_request_policy_sha256(source_root):
    """Validate the running image's source policy before using its cache."""
    try:
        return validate_shared_request_policy(source_root, source_root)[
            "request_policy_sha256"
        ]
    except SharedRequestPolicyError:
        return None
