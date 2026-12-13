"""Coverage and policy fixtures for the container scan."""

from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from scripts.ci import container_inventory, container_scan
from tests.unit.deployment.k3s.test_chart import plan_services, private_plans


class InventoryTests(unittest.TestCase):
    def test_every_compose_image_is_covered(self):
        images = container_inventory.inventory()
        names = {image["name"] for image in images}
        self.assertEqual(len(images), len(names))
        # The publisher submits the reports in one code scanning upload.
        self.assertLessEqual(
            sum(container_scan.SARIF_SHARDS.get(name, 1) for name in names),
            20,
        )
        pins = {image["pin"] for image in images if "pin" in image}
        builds = {image["name"] for image in images if "dockerfile" in image}
        services = plan_services(private_plans(self))

        for role, config in services.items():
            with self.subTest(role=role):
                image = config["image"]
                if "@sha256:" in image:
                    self.assertIn(image, pins)
                else:
                    self.assertIn(role, builds)
        for path in Path("deploy/edge-tls").glob("*.compose.json"):
            services = json.loads(path.read_text())["services"]
            for service in services.values():
                self.assertIn(service["image"], pins)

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
                    "Type": "debian",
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
        accepted = ("web", "debian", "lib", "1.0", "CVE-2099-1234")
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
            run = {"tool": {"driver": {"rules": rules}}, "results": [entry]}
            path.write_text(json.dumps({"runs": [run]}))
            container_scan.anchor_sarif("reranker", "Dockerfile", 2, path)
            runs = json.loads(path.read_text())["runs"]
        self.assertEqual(len(runs), 4)
        self.assertEqual(
            {run["automationDetails"]["id"] for run in runs},
            {f"trivy/reranker-{index}/" for index in range(4)},
        )
        (result,) = [finding for run in runs for finding in run["results"]]
        self.assertEqual(result["ruleId"], entry["ruleId"])
        self.assertEqual(result["ruleIndex"], 0)
        self.assertIn("primaryLocationLineHash", result["partialFingerprints"])
        location = result["locations"][0]["physicalLocation"]
        self.assertEqual(location["artifactLocation"]["uri"], "Dockerfile")
        self.assertEqual(location["region"]["startLine"], 2)
