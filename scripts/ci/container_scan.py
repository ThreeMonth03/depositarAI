"""Evaluate Trivy's package findings and anchor SARIF to deployment sources."""

import argparse
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
import hashlib
import json
from pathlib import Path


ALLOWLIST = Path("scripts/ci/container-allowlist.json")
GATE_SEVERITIES = {"HIGH", "CRITICAL"}
# The reranker has many more results than the other runtime images.
# Keep the rollback-only Compose target in the gate and raw scan artifacts.
SARIF_SHARDS = {"reranker": 4, "reranker-base": 4, "compose-redis": 0}


def exception_keys(group):
    for row in group["packages"]:
        for advisory in row["advisories"]:
            for image in group["images"]:
                yield image, row["type"], row["name"], row["version"], advisory


def exceptions(path):
    """Read the reviewed image, package version and advisory exceptions."""
    entries = {}
    for group in json.loads(path.read_text()):
        expiry = date.fromisoformat(group["expires"])
        if (
            expiry.isoformat() != group["expires"]
            or not group["reason"].strip()
        ):
            raise ValueError("An allowlist group needs an ISO date and reason")
        for key in exception_keys(group):
            if not all(isinstance(part, str) and part.strip() for part in key):
                raise ValueError("Allowlist entries need an exact finding key")
            if key in entries:
                raise ValueError(f"Duplicate allowlist entry: {key}")
            entries[key] = expiry
    return entries


def image_results(report):
    if (
        report["SchemaVersion"] != 2
        or report["ArtifactType"] != "container_image"
    ):
        raise ValueError("Unexpected Trivy image report")
    return report.get("Results") or ()


def finding_key(image, result, finding):
    return (
        image,
        result["Type"],
        finding["PkgName"],
        finding["InstalledVersion"],
        finding["VulnerabilityID"],
    )


def has_exception(key, allowlist, today):
    expiry = allowlist.get(key)
    return expiry is not None and expiry >= today


def actionable_report(image, report, allowlist, today):
    """Copy the Trivy report with only findings for Code Scanning."""
    results = []
    for result in image_results(report):
        findings = [
            finding
            for finding in result.get("Vulnerabilities") or ()
            if not has_exception(
                finding_key(image, result, finding), allowlist, today
            )
        ]
        results.append({**result, "Vulnerabilities": findings})
    return {**report, "Results": results}


def evaluate(image, report, allowlist, today):
    """Count reports and return unique fixable findings with no exception."""
    reported = Counter()
    fixable = set()
    for result in image_results(report):
        for finding in result.get("Vulnerabilities") or ():
            severity = finding["Severity"]
            reported[severity] += 1
            if (
                severity in GATE_SEVERITIES
                and (finding.get("FixedVersion") or "").strip()
            ):
                fixable.add(finding_key(image, result, finding))
    blocked = {
        key for key in fixable if not has_exception(key, allowlist, today)
    }
    return reported, fixable, blocked


def gate(image, path, today):
    report = json.loads(path.read_text())
    reported, fixable, blocked = evaluate(
        image, report, exceptions(ALLOWLIST), today
    )
    print(f"### Trivy · {image}\n")
    print(f"Image: `{report['ArtifactName']}`\n")
    for severity in ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"):
        print(f"- {severity} reports: {reported[severity]}")
    print(f"- Unique fixable HIGH/CRITICAL: {len(fixable)}")
    print(f"- Active exceptions: {len(fixable - blocked)}")
    print(f"- Blocking findings: {len(blocked)}")
    for _, kind, package, version, advisory in sorted(blocked):
        print(f"  - `{advisory}` · `{package} {version}` ({kind})")
    return int(bool(blocked))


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


def compact_sarif_rules(shard):
    driver = shard["tool"]["driver"]
    rules = driver.get("rules", [])
    indexes = sorted({result["ruleIndex"] for result in shard["results"]})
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
    shard["tool"] = {**shard["tool"], "driver": {**driver, "rules": compact}}
    for result in shard["results"]:
        result["ruleIndex"] = indexed[result["ruleIndex"]]


def sarif_categories(image):
    return [
        f"trivy/{image}-{number}/"
        for number in range(SARIF_SHARDS.get(image, 1))
    ]


def skipped_sarif(path, images):
    """Emit empty PR results under the same categories as actual scans."""
    runs = [
        {
            "tool": {"driver": {"name": "Trivy"}},
            "automationDetails": {"id": category},
            "results": [],
        }
        for image in images
        for category in sarif_categories(image)
    ]
    path.write_text(json.dumps({"version": "2.1.0", "runs": runs}) + "\n")


def anchor_sarif(image, source, line, path):
    """Anchor Trivy alerts to deployment files and respect GitHub's cap."""
    report = json.loads(path.read_text())
    (run,) = report["runs"]
    shards = [
        {
            **run,
            "automationDetails": {"id": category},
            "results": [],
        }
        for category in sarif_categories(image)
    ]
    for digest, findings in sarif_findings(image, run.get("results") or ()):
        for result in findings:
            anchor_result(result, source, line, digest)
        shards[int(digest[:8], 16) % len(shards)]["results"].extend(findings)
    if any(len(shard["results"]) > 5_000 for shard in shards):
        raise ValueError("Split this image into more code scanning categories")
    for shard in shards:
        compact_sarif_rules(shard)
    report["runs"] = shards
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
    skipped = commands.add_parser("skipped")
    skipped.add_argument("report", type=Path)
    skipped.add_argument("images", type=json.loads)
    for command in (check, report_filter):
        command.add_argument("--date", type=date.fromisoformat)
    options = parser.parse_args()
    if options.command == "sarif":
        anchor_sarif(
            options.image, options.source, options.line, options.report
        )
        return 0
    if options.command == "skipped":
        skipped_sarif(options.report, options.images)
        return 0
    today = options.date or datetime.now(UTC).date()
    if options.command == "gate":
        return gate(options.image, options.report, today)
    allowlist = exceptions(ALLOWLIST)
    report = json.loads(options.report.read_text())
    actionable = actionable_report(options.image, report, allowlist, today)
    options.output.write_text(json.dumps(actionable) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
