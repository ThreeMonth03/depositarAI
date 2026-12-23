"""Check product module boundaries and the maintainer code map."""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import unquote

from scripts.ci.images.source_imports import (
    dependencies,
    module_context,
    source_dependencies,
)

ROOT = next(
    parent
    for parent in Path(__file__).resolve().parents
    if (parent / "src/depositarai").is_dir() and (parent / "deploy").is_dir()
)
NEUTRAL_SOURCES = (
    "src/depositarai/transport/__init__.py",
    "src/depositarai/transport/http.py",
    "src/depositarai/serialization.py",
    "src/depositarai/private_files.py",
    "src/depositarai/secrets.py",
    "src/depositarai/model_policy.py",
    "src/depositarai/api/shared/admission.py",
)
NEUTRAL_MODULES = {
    "depositarai.transport",
    "depositarai.transport.http",
    "depositarai.serialization",
    "depositarai.private_files",
    "depositarai.secrets",
    "depositarai.model_policy",
    "depositarai.api.shared.admission",
}
NEUTRAL_PARENTS = {"depositarai", "depositarai.api", "depositarai.api.shared"}
# Primitive dependencies are intentionally reviewed, including on the host's
# Python 3.9, which predates sys.stdlib_module_names.
PRIMITIVE_STDLIB = {
    "__future__",
    "asyncio",
    "collections",
    "contextlib",
    "contextvars",
    "dataclasses",
    "functools",
    "http",
    "json",
    "math",
    "os",
    "pathlib",
    "re",
    "socket",
    "stat",
    "time",
    "typing",
    "urllib",
}
OPERATOR_NAMESPACES = (
    "depositarai.catalog.build",
    "depositarai.operations.catalog",
    "depositarai.operations.deployment",
    "depositarai.operations.documents",
    "depositarai.operations.metadata_sync",
    "depositarai.operations.lifecycle",
)


# The live root is the selected command for a multiplexed CLI. The chart's
# seed Job uses stage-catalog --existing-service.
K3S_ENTRY_POINTS = (
    (
        "depositarai notice --kubeconfig ... --namespace ...",
        (
            "scripts/depositarai.py",
            "src/depositarai/operations/deployment/k3s_notice.py",
            "src/depositarai/website_backend/site_notice.py",
        ),
        ("depositarai.operations.config",),
    ),
    (
        "k3s refresh timer and rollback",
        (
            "src/depositarai/operations/deployment/k3s_refresh.py",
            "src/depositarai/operations/refresh_policy.py",
        ),
        (),
    ),
    (
        "k3s visibility timer and withdrawal",
        ("src/depositarai/operations/deployment/k3s_visibility.py",),
        (),
    ),
    (
        "k3s storage and GPU preflight",
        ("src/depositarai/operations/deployment/k3s_preflight.py",),
        (),
    ),
    (
        "depositarai stage-catalog --existing-service",
        ("src/depositarai/operations/catalog/existing_service.py",),
        (),
    ),
)

# Public-entry assets and the office VM have later cutovers.
COMPOSE_OPERATOR_MODULES = (
    "depositarai.operations.deployment.public_entry.profile",
    "depositarai.operations.lifecycle",
    "depositarai.operations.state",
)


# Static imports in mixed modules can describe a different command. Limit
# exemptions to the known edges.
# Config validation loads the legacy renderer only for a native-entry config.
# The product launcher loads one parser for both deployment paths.
K3S_DEFERRED_IMPORTS = {
    (
        "src/depositarai/operations/config.py",
        "depositarai.operations.deployment.public_entry.profile",
    ),
    (
        "scripts/depositarai.py",
        "depositarai.operations.cli",
    ),
}


# The folder that contains each top-level package of this repository.
IMPORT_ROOTS = {"depositarai": "src", "scripts": ""}


def in_namespace(name, namespace):
    return name == namespace or name.startswith(namespace + ".")


def forbidden_dependencies(found, namespaces):
    return sorted(
        name
        for name in found
        if any(in_namespace(name, namespace) for namespace in namespaces)
    )


def evaluated_unions(path):
    """List the `X | Y` annotations that Python 3.9 fails to evaluate."""
    tree = ast.parse(path.read_text(encoding="utf-8"), feature_version=(3, 9))
    if "__future__.annotations" in dependencies(tree, ""):
        return []
    hints = (
        getattr(node, field, None)
        for node in ast.walk(tree)
        for field in ("annotation", "returns")
    )
    return [
        ast.unparse(hint)
        for hint in hints
        if hint and any(isinstance(n, ast.BitOr) for n in ast.walk(hint))
    ]


def checkout_imports(source):
    """Resolve repo modules and their initializers, skipping attributes."""
    modules = set()
    for dependency in source_dependencies(ROOT / source):
        parts = dependency.split(".")
        if parts[0] not in IMPORT_ROOTS:
            continue
        for count in range(1, len(parts) + 1):
            prefix = parts[:count]
            relative = Path(IMPORT_ROOTS[parts[0]], *prefix)
            name = ".".join(prefix)
            package = relative / "__init__.py"
            module = relative.with_suffix(".py")
            if (ROOT / package).is_file():
                modules.add((name, str(package)))
            elif (ROOT / module).is_file():
                modules.add((name, str(module)))
                break
    return sorted(modules)


def compose_import_chains(sources, forbidden):
    """Walk the checkout graph with an import chain for each violation."""
    paths = dict.fromkeys(sources, ())
    pending = list(sources)
    violations = []
    for source in pending:
        chain = (*paths[source], source)
        for name, target in checkout_imports(source):
            if (source, name) in K3S_DEFERRED_IMPORTS:
                continue
            if forbidden_dependencies((name,), forbidden):
                violations.append(" -> ".join((*chain, target)))
            elif target not in paths:
                paths[target] = chain
                pending.append(target)
    return sorted(set(violations))


def neutral_dependency(name):
    if name.partition(".")[0] in PRIMITIVE_STDLIB:
        return True
    if name in NEUTRAL_PARENTS:
        return True
    return any(in_namespace(name, module) for module in NEUTRAL_MODULES)


class CodeMapTests(unittest.TestCase):
    def test_repository_links_point_to_existing_files(self):
        page = ROOT / "docs/development/CODE_MAP.md"
        targets = re.findall(
            r"\]\((\.{1,2}/[^#)\s]+)(?:#[^)\s]*)?\)",
            page.read_text(encoding="utf-8"),
        )
        self.assertTrue(targets, "The code map needs relative file links")
        missing = [
            target
            for target in sorted(set(targets))
            if not (page.parent / unquote(target)).is_file()
        ]
        self.assertEqual([], missing, f"Missing files linked from {page.name}")


class ProductModuleBoundaryTests(unittest.TestCase):
    def test_import_parser_resolves_package_and_module_contexts(self):
        for relative, expected in (
            (
                "src/depositarai/transport/__init__.py",
                ("depositarai.transport", "depositarai.transport"),
            ),
            (
                "src/depositarai/transport/http.py",
                ("depositarai.transport.http", "depositarai.transport"),
            ),
            (
                "src/depositarai/api/shared/readiness.py",
                ("depositarai.api.shared.readiness", "depositarai.api.shared"),
            ),
        ):
            with self.subTest(path=relative):
                self.assertEqual(expected, module_context(relative))

    def test_import_parser_catches_all_import_forms(
        self,
    ):
        for source, package, forbidden in (
            (
                "import depositarai.operations.catalog.runtime as runtime",
                "depositarai.website_backend",
                "depositarai.operations.catalog",
            ),
            (
                "from depositarai.operations import deployment as deploy",
                "depositarai.website_backend",
                "depositarai.operations.deployment",
            ),
            (
                "from ...operations.metadata_sync import source",
                "depositarai.api.shared",
                "depositarai.operations.metadata_sync",
            ),
            (
                "def later():\n    from ..operations import lifecycle",
                "depositarai.website_backend",
                "depositarai.operations.lifecycle",
            ),
            (
                "from ..engine import Slots as Admission",
                "depositarai.api.shared",
                "depositarai.api.engine",
            ),
            (
                "from depositarai.api import engine",
                "depositarai.website_backend",
                "depositarai.api.engine",
            ),
        ):
            with self.subTest(source=source):
                found = dependencies(ast.parse(source), package)
                self.assertTrue(forbidden_dependencies(found, (forbidden,)))

    def test_namespace_policy_preserves_shared_probe_and_similar_names(self):
        found = dependencies(
            ast.parse(
                "from depositarai.operations.shared import runtime_probe\n"
                "import depositarai.operations.catalog_utils\n"
                "import depositarai.operations.documents_utils\n"
                "import depositarai.api.engineering"
            ),
            "depositarai.website_backend",
        )
        self.assertEqual(
            [], forbidden_dependencies(found, OPERATOR_NAMESPACES)
        )
        self.assertEqual(
            [], forbidden_dependencies(found, ("depositarai.api.engine",))
        )

    def test_request_handlers_cannot_import_operator_jobs_directly_or_lazily(
        self,
    ):
        for source in (
            "import depositarai.operations.documents.batches",
            "from depositarai.operations import documents",
            "from ...operations.documents import batches",
            "def later():\n    from ...operations.documents import controller",
        ):
            with self.subTest(source=source):
                found = dependencies(
                    ast.parse(source), "depositarai.api.shared"
                )
                self.assertTrue(
                    forbidden_dependencies(found, OPERATOR_NAMESPACES)
                )

    def test_neutral_policy_rejects_cross_domain_dependencies(
        self,
    ):
        for namespace in (
            "depositarai.api.app",
            "depositarai.api.engine",
            "depositarai.api.shared.config",
            "depositarai.scope",
            "depositarai.operations.shared.runtime_probe",
            "depositarai.operations.catalog",
            "depositarai.operations.documents",
            "depositarai.evaluation.query_design_worker",
            "depositarai.planning.model",
            "research",
            "torch",
            "transformers",
            "fastapi",
            "django",
            "rest_framework",
            "adrf",
        ):
            with self.subTest(namespace=namespace):
                self.assertFalse(neutral_dependency(namespace))

    def test_neutral_sources_depend_only_on_stdlib_or_neutral_primitives(self):
        for relative in NEUTRAL_SOURCES:
            with self.subTest(source=relative):
                unexpected = sorted(
                    name
                    for name in source_dependencies(ROOT / relative)
                    if not neutral_dependency(name)
                )
                self.assertEqual([], unexpected, relative)

    def test_host_commands_start_with_the_python_of_the_host(self):
        for relative in (
            *NEUTRAL_SOURCES,
            # The runbook starts `edge-tls` with `python3`.
            "src/depositarai/operations/deployment/edge_tls_assets.py",
            "src/depositarai/operations/deployment/public_entry/policy.py",
        ):
            with self.subTest(source=relative):
                self.assertEqual([], evaluated_unions(ROOT / relative))

    def test_neutral_imports_need_no_site_packages_or_application_modules(
        self,
    ):
        # A fresh interpreter for each primitive catches transitive imports and
        # package initializer side effects, without installed model/framework
        # IO.
        script = Path(__file__).with_name("fixtures") / "neutral_imports.py"
        for module in sorted(NEUTRAL_MODULES):
            with self.subTest(module=module):
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        "-S",
                        "-B",
                        str(script),
                        str(ROOT),
                        module,
                    ],
                    cwd=ROOT,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual("", completed.stderr)
                result = json.loads(completed.stdout)
                self.assertIn(module, result["loaded"])
                self.assertEqual([], result["foreign"])
                self.assertLessEqual(
                    set(result["loaded"]), NEUTRAL_MODULES | NEUTRAL_PARENTS
                )

    def test_request_modules_do_not_import_operator_control_planes(self):
        # Shared runtime_probe remains an allowed operator/request integration;
        # catalog, deployment, metadata and lifecycle authority stay separate.
        for directory in (
            "src/depositarai/http_server",
            "src/depositarai/api",
            "src/depositarai/website_backend",
            "src/depositarai/reranker",
        ):
            paths = sorted((ROOT / directory).rglob("*.py"))
            self.assertTrue(paths, directory)
            for path in paths:
                with self.subTest(source=str(path.relative_to(ROOT))):
                    self.assertEqual(
                        [],
                        forbidden_dependencies(
                            source_dependencies(path), OPERATOR_NAMESPACES
                        ),
                    )

    def test_shared_http_does_not_import_application_domains(self):
        paths = sorted((ROOT / "src/depositarai/http_server").rglob("*.py"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(source=str(path.relative_to(ROOT))):
                self.assertEqual(
                    [],
                    forbidden_dependencies(
                        source_dependencies(path),
                        (
                            "depositarai.api",
                            "depositarai.website_backend",
                            "depositarai.planning",
                            "depositarai.catalog",
                            "depositarai.operations",
                            "depositarai.reranker",
                        ),
                    ),
                )

    def test_runtime_callers_do_not_import_retired_api_modules(self):
        retired = (
            "fastapi",
            "starlette",
            "depositarai.api.app",
            "depositarai.api.engine",
            "depositarai.api.schemas",
            "depositarai.api.selector",
            "depositarai.api.planned",
            "research.deployment",
        )
        paths = sorted((ROOT / "src/depositarai").rglob("*.py"))
        paths += sorted((ROOT / "scripts").rglob("*.py"))
        for path in paths:
            with self.subTest(source=str(path.relative_to(ROOT))):
                self.assertEqual(
                    [],
                    forbidden_dependencies(source_dependencies(path), retired),
                )

    def test_bff_and_readiness_do_not_import_execution_engines(self):
        paths = sorted(
            (ROOT / "src/depositarai/website_backend").rglob("*.py")
        )
        self.assertTrue(paths)
        paths.append(ROOT / "src/depositarai/api/shared/readiness.py")
        for path in paths:
            with self.subTest(source=str(path.relative_to(ROOT))):
                self.assertEqual(
                    [],
                    forbidden_dependencies(
                        source_dependencies(path),
                        (
                            "depositarai.api.conversation.engine",
                            "depositarai.api.retrieval.engine",
                            "depositarai.api.engine",
                        ),
                    ),
                )


class K3sEntryPointBoundaryTests(unittest.TestCase):
    def test_the_walk_finds_indirect_imports(self):
        # The other tests here pass when the walk follows nothing.
        for source, module in (
            (
                "src/depositarai/operations/deployment/k3s_assets.py",
                "depositarai.serialization",
            ),
            (
                "src/depositarai/operations/deployment/k3s_refresh.py",
                "depositarai.catalog.build.codec",
            ),
            (
                "scripts/ci/web/web_images.py",
                "depositarai.operations.shared.paths",
            ),
        ):
            with self.subTest(source=source):
                self.assertTrue(compose_import_chains((source,), (module,)))

    def test_asset_renderer_excludes_compose_imports(self):
        sources = ("src/depositarai/operations/deployment/k3s_assets.py",)
        self.assertEqual(
            [], compose_import_chains(sources, COMPOSE_OPERATOR_MODULES)
        )

    def test_retained_sources_exclude_compose_imports(self):
        for command, sources, extra_forbidden in K3S_ENTRY_POINTS:
            with self.subTest(command=command):
                forbidden = (*COMPOSE_OPERATOR_MODULES, *extra_forbidden)
                self.assertEqual([], compose_import_chains(sources, forbidden))

    def test_image_recipe_consumers_exclude_compose_imports(self):
        sources = (
            "src/depositarai/operations/image_recipes.py",
            "scripts/ci/images/container_inventory.py",
            "scripts/ci/images/container_scope.py",
            "scripts/ci/images/api_payload.py",
            "scripts/ci/web/web_images.py",
            "scripts/ci/images/image_context.py",
        )
        forbidden = COMPOSE_OPERATOR_MODULES + (
            "depositarai.operations.catalog.backend",
        )
        self.assertEqual([], compose_import_chains(sources, forbidden))


class HostToolBoundaryTests(unittest.TestCase):
    def test_quality_is_independent_of_operators_and_models(
        self,
    ):
        paths = sorted((ROOT / "src/depositarai/quality").glob("*.py"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(source=str(path.relative_to(ROOT))):
                dependencies = source_dependencies(path)
                if path.name == "capture.py":
                    # Capture uses the shared private file primitives.
                    dependencies -= {
                        "depositarai.operations.shared",
                        "depositarai.operations.shared.pinned_directories",
                        "depositarai.operations.shared.pinned_directories"
                        ".PinnedDirectories",
                        "depositarai.operations.shared.private_io",
                    }
                self.assertEqual(
                    [],
                    forbidden_dependencies(
                        dependencies,
                        (
                            "scripts",
                            "depositarai.operations",
                            "depositarai.evaluation",
                            "subprocess",
                            "torch",
                            "transformers",
                        ),
                    ),
                )

    def test_host_json_consumers_do_not_import_api_configuration(self):
        for relative in (
            "scripts/depositarai.py",
            "src/depositarai/operations/models/preparation.py",
            "src/depositarai/operations/cli.py",
        ):
            with self.subTest(tool=relative):
                self.assertEqual(
                    [],
                    forbidden_dependencies(
                        source_dependencies(ROOT / relative),
                        ("depositarai.api",),
                    ),
                )

    def test_model_and_metadata_tools_do_not_load_api_modules(self):
        for module in (
            "depositarai.operations.models.preparation",
            "depositarai.operations.metadata_sync.sync",
        ):
            with self.subTest(module=module):
                script = (
                    "import importlib, sys\n"
                    f"sys.path.insert(0, {str(ROOT / 'src')!r})\n"
                    f"importlib.import_module({module!r})\n"
                    "loaded = sorted(name for name in sys.modules "
                    "if (name + '.').startswith('depositarai.api.'))\n"
                    "assert not loaded, loaded\n"
                )
                completed = subprocess.run(
                    [sys.executable, "-I", "-S", "-B", "-c", script],
                    cwd=ROOT,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(0, completed.returncode, completed.stderr)
                self.assertEqual("", completed.stdout)
                self.assertEqual("", completed.stderr)


class RetiredPackageBoundaryTests(unittest.TestCase):
    def test_retired_package_paths_are_absent(self):
        directory = ROOT / "src/depositarai/operations/deployment/payload"
        self.assertFalse(directory.exists())
        self.assertFalse((directory.parent / "product_package.py").exists())
        for path in directory.parent.rglob("*.py"):
            self.assertNotIn(
                "depositarai.operations.deployment.product_package",
                source_dependencies(path),
            )


if __name__ == "__main__":
    unittest.main()
