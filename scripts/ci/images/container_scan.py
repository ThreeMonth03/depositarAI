"""Evaluate Trivy's package findings and anchor SARIF to deployment sources."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path

from scripts.ci.source import exception_list

ALLOWLIST = Path("scripts/ci/images/container-allowlist.json")
GATE_SEVERITIES = {"HIGH", "CRITICAL"}


def exception_keys(group):
    """Yield the same keys as finding_key. A system package has no file."""
    for row in group["packages"]:
        package = row["type"], row["name"], row["version"]
        for image, advisory, file in product(
            group["images"], row["advisories"], row.get("files", ("",))
        ):
            yield image, *package, advisory, file


def image_results(report):
    if (
        report["SchemaVersion"] != 2
        or report["ArtifactType"] != "container_image"
    ):
        raise ValueError("Unexpected Trivy image report")
    # Trivy can name the system of an image and find no package in it. All our
    # images have packages, so nobody looked for their vulnerabilities then.
    results = report.get("Results") or []
    if not any(result.get("Packages") for result in results):
        raise ValueError("Trivy found no packages, so it checked nothing")
    return results


def finding_key(image, result, finding):
    """Name a finding, with the program or library file that contains it."""
    file = finding.get("PkgPath") or result["Target"]
    return (
        image,
        result["Type"],
        finding["PkgName"],
        finding["InstalledVersion"],
        finding["VulnerabilityID"],
        "" if result["Class"] == "os-pkgs" else file,
    )


def is_fixable_high_or_critical(finding):
    return finding["Severity"] in GATE_SEVERITIES and bool(
        (finding.get("FixedVersion") or "").strip()
    )


def blocks_gate(image, result, finding, allowlist):
    return is_fixable_high_or_critical(finding) and not allowlist.get(
        finding_key(image, result, finding)
    )


def actionable_report(image, report, allowlist):
    """Copy the Trivy report with only findings that block the gate."""
    results = []
    for result in image_results(report):
        findings = [
            finding
            for finding in result.get("Vulnerabilities") or ()
            if blocks_gate(image, result, finding, allowlist)
        ]
        results.append({**result, "Vulnerabilities": findings})
    return {**report, "Results": results}


def evaluate(image, report, allowlist):
    """Count reports and return unique fixable findings with no exception."""
    reported = Counter()
    fixable = set()
    for result in image_results(report):
        for finding in result.get("Vulnerabilities") or ():
            severity = finding["Severity"]
            reported[severity] += 1
            if is_fixable_high_or_critical(finding):
                fixable.add(finding_key(image, result, finding))
    blocked = {key for key in fixable if not allowlist.get(key)}
    return reported, fixable, blocked


def gate(image, path):
    report = json.loads(path.read_text())
    allowlist = exception_list.read(ALLOWLIST, exception_keys)
    reported, fixable, blocked = evaluate(image, report, allowlist)
    print(f"### Trivy · {image}\n")
    print(f"Image: `{report['ArtifactName']}`\n")
    for severity in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"):
        print(f"- {severity} reports: {reported[severity]}")
    print(f"- Unique fixable HIGH/CRITICAL: {len(fixable)}")
    print(f"- Active exceptions: {len(fixable - blocked)}")
    print(f"- Blocking findings: {len(blocked)}")
    stale = {key for key in allowlist if key[0] == image} - fixable
    if stale:
        print(f"- Stale container exception keys: {len(stale)}")
        for _, kind, package, version, advisory, file in sorted(stale):
            print(
                f"  - Remove the unused `{advisory}` exception "
                f"for `{kind} {package} {version}` {file}".rstrip()
            )
    for _, kind, package, version, advisory, file in sorted(blocked):
        print(f"  - `{advisory}` · `{package} {version}` ({kind}) {file}")
    return int(bool(blocked or stale))


def anchor_result(result, source, line, digest):
    result["partialFingerprints"] = {"primaryLocationLineHash": f"{digest}:1"}
    for location in result["locations"]:
        location["physicalLocation"] = {
            "artifactLocation": {"uri": source},
            "region": {"startLine": line},
        }


def sarif_findings(image, results):
    packages = defaultdict(lambda: defaultdict(list))
    for result in results:
        package, version = result["message"]["text"].splitlines()[:2]
        packages[result["ruleId"], package][version].append(result)

    # A package upgrade can leave the same advisory open. Track it through
    # the upgrade and distinguish concurrent installed versions.
    for (advisory, package), versions in packages.items():
        for occurrence, version in enumerate(sorted(versions)):
            identity = json.dumps([image, advisory, package, occurrence])
            digest = hashlib.sha256(identity.encode()).hexdigest()
            yield digest, versions[version]


def compact_sarif_rules(run):
    driver = run["tool"]["driver"]
    rules = driver.get("rules", [])
    indexes = sorted({result["ruleIndex"] for result in run["results"]})
    indexed = {previous: current for current, previous in enumerate(indexes)}
    # The raw JSON artifact retains the full advisory text. SARIF keeps the
    # title, severity, link and package details for GitHub's upload limit.
    compact = [
        {
            key: value
            for key, value in rules[index].items()
            if key not in {"fullDescription", "help"}
        }
        for index in indexes
    ]
    driver["rules"] = compact
    for result in run["results"]:
        result["ruleIndex"] = indexed[result["ruleIndex"]]


def sarif_category(image):
    return f"trivy/{image}/"


def skipped_sarif(path, images):
    """Emit empty PR results under the same categories as actual scans."""
    runs = [
        {
            "tool": {"driver": {"name": "Trivy"}},
            "automationDetails": {"id": sarif_category(image)},
            "results": [],
        }
        for image in images
    ]
    path.write_text(json.dumps({"version": "2.1.0", "runs": runs}) + "\n")


def anchor_sarif(image, source, line, path):
    """Anchor Trivy alerts to deployment files and respect GitHub's cap."""
    report = json.loads(path.read_text())
    (run,) = report["runs"]
    if (
        report.get("version") != "2.1.0"
        or run["tool"]["driver"]["name"] != "Trivy"
    ):
        raise ValueError("Expected SARIF 2.1.0 from Trivy")
    run["automationDetails"] = {"id": sarif_category(image)}
    run["results"] = run.get("results") or []
    if len(run["results"]) > 5_000:
        raise ValueError(f"{image} exceeds GitHub's SARIF result limit")
    for digest, findings in sarif_findings(image, run["results"]):
        for result in findings:
            anchor_result(result, source, line, digest)
    compact_sarif_rules(run)
    path.write_text(json.dumps(report, separators=(",", ":")) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("gate")
    check.add_argument("image")
    check.add_argument("report", type=Path)
    report_filter = commands.add_parser("actionable")
    report_filter.add_argument("image")
    report_filter.add_argument("report", type=Path)
    report_filter.add_argument("output", type=Path)
    sarif = commands.add_parser("sarif")
    sarif.add_argument("image")
    sarif.add_argument("source")
    sarif.add_argument("line", type=int)
    sarif.add_argument("report", type=Path)
    options = parser.parse_args()
    if options.command == "sarif":
        anchor_sarif(
            options.image, options.source, options.line, options.report
        )
        return 0
    if options.command == "gate":
        return gate(options.image, options.report)
    allowlist = exception_list.read(ALLOWLIST, exception_keys)
    report = json.loads(options.report.read_text())
    actionable = actionable_report(options.image, report, allowlist)
    options.output.write_text(json.dumps(actionable) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
