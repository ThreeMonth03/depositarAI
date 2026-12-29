"""Each value of the chart has an owner, a comment and a schema."""

import json
import re
import subprocess
from hashlib import sha256
from unittest.mock import patch

import yaml

from depositarai.operations.shared.paths import repository_root

from .render import (
    CHART,
    DEPLOY,
    RenderedChart,
    helm,
    validate,
)


def yaml_children(node):
    if isinstance(node, yaml.MappingNode):
        return {key.value: (key, value) for key, value in node.value}
    return {}


def schema_properties(field, definitions):
    """Include the shared fields of a model before its own restrictions."""
    children = {}
    for part in field.get("allOf", [field]):
        if "$ref" in part:
            name = part["$ref"].split("/")[-1]
            children.update(definitions[name].get("properties", {}))
    for part in field.get("anyOf", []):
        children.update(part.get("properties", {}))
    return children | field.get("properties", {})


class _OwnerCheck:
    """The schema assigns each choice to the operator or a command."""

    choices = "# What you choose"
    commands = "# What the commands fill in"

    def __init__(self, case, lines, owners, schema):
        self.case, self.lines, self.owners = case, lines, owners
        self.schema = schema

    def has_choice(self, field):
        if not isinstance(field, dict) or "x-owner" in field:
            return False
        children = schema_properties(field, self.schema["definitions"])
        return not children or any(map(self.has_choice, children.values()))

    def sections(self, root):
        for heading in (self.choices, self.commands):
            self.case.assertEqual(self.lines.count(heading), 1, heading)
        start = self.lines.index(self.choices)
        split = self.lines.index(self.commands)
        self.case.assertLess(start, split, self.choices)
        for key, _ in root.value:
            name = key.value
            line = key.start_mark.line
            if self.has_choice(self.schema["properties"][name]):
                self.case.assertTrue(
                    start < line < split,
                    f"{name} belongs under {self.choices}",
                )
            else:
                self.case.assertGreater(
                    line, split, f"{name} belongs under {self.commands}"
                )

    def comment(self, key):
        index = key.start_mark.line
        remark = self.lines[index].partition("#")[2]
        prefix = " " * key.start_mark.column + "#"
        while index and self.lines[index - 1].startswith(prefix):
            index -= 1
            if self.lines[index] in (self.choices, self.commands):
                break
            remark += " " + self.lines[index][len(prefix) :]
        return remark.strip()

    def field(self, field, node, path, remarks=""):
        if (owner := field.get("x-owner")) in self.owners:
            words = f"Set by {self.owners[owner]}."
            self.case.assertIn(words, remarks, path)
        children = schema_properties(field, self.schema["definitions"])
        for name in yaml_children(node):
            self.case.assertIn(name, children, f"{path}.{name} needs a group")
        for name in field.get("propertyNames", {}).get("enum", []):
            self.case.assertIn(name, remarks, f"{path}.{name} needs a comment")
        for name, child in children.items():
            if child is not False:
                self.child(child, node, name, path, remarks)
        for child in field.get("patternProperties", {}).values():
            self.field(child, node, path, remarks)

    def child(self, child, node, name, path, remarks):
        path = f"{path}.{name}" if path else name
        defaults = yaml_children(node)
        if name in defaults:
            key, value = defaults[name]
            comment = self.comment(key)
            if self.has_choice(child):
                self.case.assertTrue(
                    comment.strip(". ") not in ("", name, path),
                    f"{path} needs a comment",
                )
                if not child.get("properties"):
                    self.case.assertNotIn("Set by ", comment, path)
            else:
                self.case.assertIn("Set by ", comment, path)
            self.field(child, value, path, comment)
            return
        if child.get("x-owner") == "retired":
            return
        if "const" in child and child["const"] == "":
            return
        self.case.assertRegex(
            remarks, rf"\b{re.escape(name)}\b", f"{path} needs a comment"
        )
        self.field(child, None, path, remarks)


class ValueTests(RenderedChart):
    def test_offline_validation_uses_pinned_schemas(self):
        schema_dir = DEPLOY / "k3s/schemas"
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            result = validate(self.render)
        run.assert_called_once()
        self.assertEqual(
            [
                "kubeconform",
                "-strict",
                "-summary",
                "-kubernetes-version",
                "1.36.0",
                "-schema-location",
                str(schema_dir / "{{.ResourceKind}}{{.KindSuffix}}.json"),
            ],
            run.call_args.args[0],
        )
        schemas = sorted(schema_dir.glob("*.json"))
        bundle = sha256(b"".join(path.read_bytes() for path in schemas))
        self.assertEqual(
            "9977ce21d250cd270e54feabc54a2eac7a63b2e20c26528e27e69754d75384f4",
            bundle.hexdigest(),
            "Kubernetes 1.36.0 schema bundle changed",
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_offline_validation_rejects_unknown_fields_for_every_kind(self):
        examples = {obj["kind"]: obj for obj in self.objects}
        for kind, obj in examples.items():
            with self.subTest(kind=kind):
                invalid = {
                    **obj,
                    "spec": {**obj["spec"], "unexpectedField": True},
                }
                result = validate(yaml.safe_dump(invalid))
                output = result.stdout + result.stderr
                self.assertNotEqual(0, result.returncode, output)
                self.assertIn(
                    "at '/spec': additional properties "
                    "'unexpectedField' not allowed",
                    output,
                )

    def check_owners(self, definitions, field, default, path):
        children = schema_properties(field, definitions)
        # A value without an owner is for the operator of the site.
        self.assertIn(
            field.get("x-owner", "install"),
            {"install", "release", "frontMachine", "command", "retired"},
            path,
        )
        for child in field.get("patternProperties", {}).values():
            self.check_owners(definitions, child, {}, path)
        if not children:
            return
        if default is None and "anyOf" in field:
            default = {}
        self.assertLessEqual(set(default), set(children), path)
        for name, child in children.items():
            if child is not False:
                self.check_owners(
                    definitions, child, default.get(name, {}), f"{path}.{name}"
                )

    def test_the_schema_names_every_value_and_known_owners(self):
        schema = json.loads((CHART / "values.schema.json").read_text())
        values = yaml.safe_load((CHART / "values.yaml").read_text())
        definitions = schema["definitions"]
        self.check_owners(definitions, schema, values, "")
        for name, field in definitions.items():
            if "properties" in field:
                self.check_owners(definitions, field, {}, name)

    def test_generated_values_name_the_command_that_fills_them(self):
        schema = json.loads((CHART / "values.schema.json").read_text())
        text = (CHART / "values.yaml").read_text()
        owners = {
            "install": "install",
            "release": "release",
            "frontMachine": "release with a listener",
            "command": "install",
        }

        check = _OwnerCheck(self, text.splitlines(), owners, schema)
        root = yaml.compose(text)
        check.sections(root)
        check.field(schema, root, "")

    def test_the_reference_page_names_the_settings_of_the_chart(self):
        schema = json.loads((CHART / "values.schema.json").read_text())
        page = (repository_root() / "docs/REFERENCE.md").read_text()
        table = page.split("### What you choose")[1].split("\n### ")[0]
        rows = re.findall(r"^\| (`.*?) \|", table, re.MULTILINE)
        named = {name for row in rows for name in re.findall("`(.+?)`", row)}
        for name in named:
            field = schema
            for part in name.split("."):
                self.assertIn(part, set(field.get("properties", ())), name)
                field = field["properties"][part]
        chosen = {
            name
            for name, field in schema["properties"].items()
            if "x-owner" not in field
        }
        self.assertEqual(
            set(), chosen - {name.split(".")[0] for name in named}
        )

    def test_images_name_only_what_the_chart_reads(self):
        schema = json.loads((CHART / "values.schema.json").read_text())
        images = schema["properties"]["images"]["properties"]
        bake = json.loads((DEPLOY / "docker/bake.json").read_text())
        targets = bake["group"]["k3s"]["targets"]
        self.assertEqual(
            {
                name
                for name, field in images.items()
                if field.get("x-owner") == "release"
            },
            set(targets),
        )
        self.assertNotIn("x-owner", images["frontMachineListener"])
        workloads = yaml.safe_load((CHART / "workloads.yaml").read_text())
        read = {
            workload.get("imageKey", name)
            for name, workload in workloads.items()
            if "image" not in workload
        }
        self.assertEqual({*read, "frontMachineListener"}, set(images))
        # A stored digest that no container runs would mislead the operator.
        for name in ("antibot", "quota-redis"):
            with self.subTest(name=name):
                pin = f"images.{name}=example.test/a@sha256:{'a' * 64}"
                result = helm("--set-string", pin)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(name, result.stderr)

    def test_each_identity_is_required(self):
        # Helm drops a key that a values file sets to null.
        for name in ("uid", "bundle", "manifest", "embeddingManifest"):
            for value in ("", "null"):
                with self.subTest(name=name, value=value):
                    result = helm("--set", f"identity.{name}={value}")
                    self.assertNotEqual(0, result.returncode)
                    self.assertRegex(
                        result.stderr,
                        f"UID and GID must|required for identity.{name}",
                    )

    def test_the_site_cannot_run_as_the_reader_of_files(self):
        workloads = yaml.safe_load((CHART / "workloads.yaml").read_text())
        reader = workloads["resource-extractor"]["uid"]
        for name in ("uid", "gid"):
            with self.subTest(name=name):
                result = helm("--set", f"identity.{name}={reader}")
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"can't be {reader}", result.stderr)

    def test_chart_accepts_k3s_1_36(self):
        result = helm(kube_version="v1.36.7+k3s1")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(result.stdout.strip())

    def test_chart_rejects_adjacent_kubernetes_minors(self):
        for version in ("1.35.0", "1.37.0"):
            with self.subTest(version=version):
                result = helm(kube_version=version)
                self.assertNotEqual(0, result.returncode)
                self.assertIn("chart requires kubeVersion", result.stderr)
                self.assertIn(
                    f"incompatible with Kubernetes v{version}", result.stderr
                )

    def test_chart_refuses_unsafe_or_unprepared_inputs(self):
        for result, reason in (
            (helm(fixture=False, namespace="depositarai"), "prepared must be"),
            (helm("--set-string", "prepared=true"), "prepared must be"),
            (helm(namespace="default"), "a namespace of its own"),
        ):
            self.assertNotEqual(0, result.returncode)
            self.assertIn(reason, result.stderr)
        self.assertNotEqual(
            0, helm("--set-string", "prepared=false").returncode
        )
        for option in (
            "images.web=web:mutable",
            "inputs.entryCredentials=",
            "placement.nodeName=",
            "entry.origin=http://office.example.test",
        ):
            with self.subTest(option=option):
                self.assertNotEqual(0, helm("--set", option).returncode)
