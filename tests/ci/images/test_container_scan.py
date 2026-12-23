"""Coverage and policy fixtures for the container scan."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

import yaml

from scripts.ci.images import container_inventory, container_scan


class InventoryTests(unittest.TestCase):
    def test_k3s_and_office_images_have_scan_coverage(self):
        images = container_inventory.inventory()
        names = {image["name"] for image in images}
        self.assertEqual(len(images), len(names))
        self.assertEqual({row["platform"] for row in images}, {"linux/amd64"})
        pins = {image.get("pin", image.get("base")) for image in images}
        builds = {image["name"] for image in images if "dockerfile" in image}
        workloads = yaml.safe_load(container_inventory.CHART.read_text())

        for role, config in workloads.items():
            with self.subTest(role=role):
                if "image" in config:
                    self.assertIn(config["image"], pins)
                else:
                    self.assertIn(config.get("imageKey", role), builds)
        for path in Path("deploy/edge-tls").glob("*.compose.json"):
            services = json.loads(path.read_text())["services"]
            for service in services.values():
                self.assertIn(service["image"], pins)

    def test_opensearch_base_pin_points_to_its_dockerfile(self):
        images = {row["name"]: row for row in container_inventory.inventory()}
        row = images["opensearch-base"]
        self.assert_pin_location(
            row, Path("deploy/docker/opensearch/Dockerfile")
        )

    def test_office_vm_edge_pin_matches_the_shipped_compose_file(self):
        images = {row["name"]: row for row in container_inventory.inventory()}
        path = Path("deploy/edge-tls/vm.compose.json")
        edge = json.loads(path.read_text())["services"]["edge"]
        row = images["office-vm-edge"]
        self.assertEqual(row["pin"], edge["image"])
        self.assert_pin_location(row, path)

    def test_observability_and_gpu_pins_match_the_shipped_sources(self):
        images = {row["name"]: row for row in container_inventory.inventory()}
        values = yaml.safe_load(container_inventory.OBSERVABILITY.read_text())
        for name in ("alloy", "loki", "grafana", "prometheus", "python"):
            with self.subTest(name=name):
                row = images[f"observability-{name}"]
                self.assertEqual(row["pin"], values["images"][name])
                self.assert_pin_location(
                    row, container_inventory.OBSERVABILITY
                )
        plugin = yaml.safe_load(container_inventory.GPU_PLUGIN.read_text())
        (container,) = plugin["spec"]["template"]["spec"]["containers"]
        row = images["gpu-device-plugin"]
        self.assertEqual(row["pin"], container["image"])
        self.assert_pin_location(row, container_inventory.GPU_PLUGIN)

    def assert_pin_location(self, row, path):
        self.assertEqual(row["path"], str(path))
        line = path.read_text().splitlines()[row["line"] - 1]
        self.assertIn(row["pin"], line)

    def test_product_image_findings_point_to_the_pinned_runtime_base(self):
        for image in container_inventory.inventory():
            if image.get("base") is None:
                continue
            with self.subTest(image=image["name"]):
                rows = Path(image["path"]).read_text().splitlines()
                self.assertEqual(
                    ["FROM", image["base"]],
                    rows[image["line"] - 1].split()[:2],
                )

    def test_policy_entries_use_inventory_names(self):
        names = {item["name"] for item in container_inventory.inventory()}
        policy = container_scan.exceptions(container_scan.ALLOWLIST)
        self.assertLessEqual({key[0] for key in policy}, names)


class PolicyTests(unittest.TestCase):
    def test_new_fixable_high_findings_block_and_exceptions_expire(self):
        base = {
            "PkgName": "lib",
            "InstalledVersion": "1.0",
            "FixedVersion": "1.1",
            "VulnerabilityID": "CVE-2099-1234",
            "Severity": "HIGH",
        }
        report = {
            "SchemaVersion": 2,
            "ArtifactType": "container_image",
            "Results": [
                {
                    "Class": "os-pkgs",
                    "Type": "debian",
                    "Target": "web (debian 12.15)",
                    "Vulnerabilities": [
                        base,
                        base.copy(),
                        dict(
                            base, Severity="CRITICAL", InstalledVersion="1.0.1"
                        ),
                        dict(
                            base, Severity="MEDIUM", InstalledVersion="1.0.2"
                        ),
                        dict(base, FixedVersion="", InstalledVersion="1.0.3"),
                    ],
                }
            ],
        }
        accepted = ("web", "debian", "lib", "1.0", "CVE-2099-1234", "")
        expiry = date(2026, 12, 15)
        before = container_scan.evaluate(
            "web", report, {accepted: expiry}, expiry
        )
        counts, fixable, blocked = before
        self.assertEqual(counts, {"HIGH": 3, "CRITICAL": 1, "MEDIUM": 1})
        self.assertEqual(len(fixable), 2)
        self.assertEqual(len(blocked), 1)
        self.assertNotIn(accepted, blocked)

        _, _, expired = container_scan.evaluate(
            "web", report, {accepted: expiry}, date(2026, 12, 16)
        )
        self.assertEqual(expired, fixable)
        _, _, other_image = container_scan.evaluate(
            "conversation-api", report, {accepted: expiry}, expiry
        )
        self.assertEqual(len(other_image), 2)

    def test_exception_covers_only_the_file_that_it_names(self):
        finding = {
            "PkgName": "stdlib",
            "InstalledVersion": "v1.0",
            "FixedVersion": "v1.1",
            "VulnerabilityID": "CVE-2099-1234",
            "Severity": "HIGH",
        }
        jar = {**finding, "PkgPath": "app/lib.jar"}
        report = {
            "SchemaVersion": 2,
            "ArtifactType": "container_image",
            "Results": [
                {
                    "Class": "lang-pkgs",
                    "Type": kind,
                    "Target": target,
                    "Vulnerabilities": [row],
                }
                for kind, target, row in (
                    ("gobinary", "bin/plugin", finding),
                    ("gobinary", "bin/server", finding),
                    ("jar", "Java", jar),
                )
            ],
        }
        package = {
            "type": "gobinary",
            "name": "stdlib",
            "version": "v1.0",
            "advisories": ["CVE-2099-1234"],
        }
        for files, blocked in (
            ({"files": ["bin/plugin"]}, {"bin/server", "app/lib.jar"}),
            ({}, {"bin/plugin", "bin/server", "app/lib.jar"}),
        ):
            with self.subTest(files=files):
                group = {"images": ["web"], "packages": [{**package, **files}]}
                keys = container_scan.exception_keys(group)
                today = date(2026, 12, 15)
                _, _, found = container_scan.evaluate(
                    "web", report, dict.fromkeys(keys, today), today
                )
                self.assertEqual(blocked, {key[-1] for key in found})

    def test_sarif_policy_adds_critical_findings_without_a_fix(self):
        high = {
            "PkgName": "lib",
            "InstalledVersion": "1.0",
            "FixedVersion": "1.1",
            "VulnerabilityID": "CVE-2099-1234",
            "Severity": "HIGH",
        }
        critical = dict(high, Severity="CRITICAL", InstalledVersion="2.0")
        unfixed = dict(critical, FixedVersion=" ", InstalledVersion="3.0")
        medium = dict(high, Severity="MEDIUM", InstalledVersion="4.0")
        no_fix_high = dict(high, FixedVersion=None, InstalledVersion="5.0")
        vulnerabilities = [high, critical, unfixed, medium, no_fix_high]
        result = {
            "Class": "os-pkgs",
            "Type": "debian",
            "Target": "web (debian 12.15)",
            "Vulnerabilities": vulnerabilities,
        }
        report = {
            "SchemaVersion": 2,
            "ArtifactType": "container_image",
            "Results": [result],
        }
        expiry = date(2026, 12, 15)
        policy = {container_scan.finding_key("web", result, high): expiry}
        original = json.dumps(report)
        for image, today, findings in (
            ("web", expiry, [critical]),
            ("web", date(2026, 12, 16), [high, critical]),
            ("other-image", expiry, [high, critical]),
        ):
            with self.subTest(image=image, today=today):
                filtered = container_scan.actionable_report(
                    image, report, policy, today
                )
                self.assertEqual(
                    filtered["Results"][0]["Vulnerabilities"], findings
                )
                _, _, blockers = container_scan.evaluate(
                    image, report, policy, today
                )
                self.assertEqual(
                    blockers,
                    {
                        container_scan.finding_key(image, result, finding)
                        for finding in filtered["Results"][0][
                            "Vulnerabilities"
                        ]
                    },
                )
        self.assertEqual(json.dumps(report), original)

    def test_exception_requires_expiry_and_justification(self):
        waiver = {
            "images": ["web"],
            "expires": "2026-12-15",
            "reason": "Awaiting a tested package update.",
            "packages": [
                {
                    "type": "debian",
                    "name": "lib",
                    "version": "1.0",
                    "advisories": ["CVE-2099-1234"],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "allowlist.json"
            path.write_text(json.dumps([waiver]))
            self.assertEqual(len(container_scan.exceptions(path)), 1)
            for invalid in (
                [dict(waiver, reason=" ")],
                [dict(waiver, expires="tomorrow")],
                [waiver, waiver],
            ):
                path.write_text(json.dumps(invalid))
                with self.assertRaises(ValueError):
                    container_scan.exceptions(path)
            path.write_text(
                json.dumps([waiver]).replace(
                    '"expires"', '"expires": "2099-01-01", "expires"'
                )
            )
            with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
                container_scan.exceptions(path)

    def test_sarif_rejects_an_unexpected_version_or_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.sarif"
            for version, name in (("1.0.0", "Trivy"), ("2.1.0", "Other")):
                with self.subTest(version=version, name=name):
                    path.write_text(
                        json.dumps(
                            {
                                "version": version,
                                "runs": [{"tool": {"driver": {"name": name}}}],
                            }
                        )
                    )
                    with self.assertRaisesRegex(ValueError, "SARIF 2.1.0"):
                        container_scan.anchor_sarif(
                            "web", "Dockerfile", 1, path
                        )

    def test_sarif_keeps_findings_in_stable_categories(self):
        entry = {
            "ruleId": "CVE-2099-1234",
            "ruleIndex": 1,
            "message": {"text": "Package: lib\nInstalled Version: 1.0"},
            "locations": [
                {
                    "physicalLocation": {"artifactLocation": {"uri": "old"}},
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.sarif"
            rules = [{"id": "unused"}, {"id": entry["ruleId"]}]
            run = {
                "tool": {"driver": {"name": "Trivy", "rules": rules}},
                "results": [entry],
            }
            report = {"version": "2.1.0", "runs": [run]}
            path.write_text(json.dumps(report))
            container_scan.anchor_sarif("reranker", "Dockerfile", 2, path)
            runs = json.loads(path.read_text())["runs"]
            upgraded = {
                **entry,
                "message": {"text": "Package: lib\nInstalled Version: 2.0"},
            }
            run["results"] = [upgraded]
            path.write_text(json.dumps(report))
            container_scan.anchor_sarif("reranker", "Dockerfile", 2, path)
            upgraded_runs = json.loads(path.read_text())["runs"]
            run["results"] = [upgraded, entry]
            path.write_text(json.dumps(report))
            container_scan.anchor_sarif("reranker", "Dockerfile", 2, path)
            concurrent_runs = json.loads(path.read_text())["runs"]
        (run,) = runs
        (upgraded_run,) = upgraded_runs
        (concurrent_run,) = concurrent_runs
        for category in (run, upgraded_run, concurrent_run):
            self.assertEqual(
                category["automationDetails"]["id"], "trivy/reranker/"
            )
        (result,) = run["results"]
        self.assertEqual(result["ruleId"], entry["ruleId"])
        self.assertEqual(result["ruleIndex"], 0)
        self.assertIn("primaryLocationLineHash", result["partialFingerprints"])
        (upgraded_result,) = upgraded_run["results"]
        self.assertEqual(
            upgraded_result["partialFingerprints"],
            result["partialFingerprints"],
        )
        fingerprints = [
            finding["partialFingerprints"]["primaryLocationLineHash"]
            for finding in concurrent_run["results"]
        ]
        self.assertEqual(len(fingerprints), 2)
        self.assertEqual(len(set(fingerprints)), 2)
        location = result["locations"][0]["physicalLocation"]
        self.assertEqual(location["artifactLocation"]["uri"], "Dockerfile")
        self.assertEqual(location["region"]["startLine"], 2)
