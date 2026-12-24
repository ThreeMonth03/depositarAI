"""Verify pip-audit coverage and apply reviewed temporary risk acceptances."""

import json
import sys
from pathlib import Path

import tomllib

from scripts.ci.source import exception_list


def lock_pins(lock):
    pins = set()
    for row in lock["package"]:
        if row["source"] == {"virtual": "."}:
            continue
        if row["source"] != {"registry": "https://pypi.org/simple"}:
            raise ValueError(f"Unsupported audit source for {row['name']}.")
        pins.add((row["name"], row["version"]))
    return pins


def audit_findings(report, expected):
    """Require coverage of every locked version and deduplicate advisories."""
    scanned = set()
    findings = {}
    for row in report["dependencies"]:
        name = row["name"]
        if "skip_reason" in row:
            raise ValueError(f"pip-audit skipped {name}.")
        pin = (name, row["version"])
        scanned.add(pin)
        for vuln in row["vulns"]:
            ids, fixes = findings.setdefault(
                (*pin, vuln["id"]), (set(), set())
            )
            ids.update(vuln["aliases"])
            fixes.update(vuln["fix_versions"])
    if not expected or scanned != expected:
        missing = sorted(expected - scanned)
        extra = sorted(scanned - expected)
        raise ValueError(
            f"Lock coverage mismatch. Missing {missing}, extra {extra}."
        )
    return findings


def acceptance_keys(group):
    if not group["packages"]:
        raise ValueError("An acceptance needs packages and their advisories.")
    for package in group["packages"]:
        pin = (package["name"], package["version"])
        if not package["advisories"]:
            raise ValueError(f"{pin} needs exact advisory IDs.")
        for advisory in package["advisories"]:
            yield (*pin, advisory)


def active_acceptances(path, findings):
    """Return the accepted findings. An entry without a finding must go."""
    listed = exception_list.read(path, acceptance_keys)
    if unused := sorted(listed.keys() - findings.keys()):
        raise ValueError(f"Remove the unused acceptances {unused}.")
    return {key for key, holds in listed.items() if holds}


def report_gate(findings, accepted, pin_count):
    blocked = findings.keys() - accepted
    for key, (aliases, fixes) in sorted(findings.items()):
        name, version, advisory = key
        identifiers = ", ".join([advisory, *sorted(aliases - {advisory})])
        patched = ", ".join(sorted(fixes)) or "none listed"
        status = "accepted" if key in accepted else "blocking"
        print(
            f"{name}=={version} | {identifiers} | fixes: {patched} | {status}"
        )
    print(
        f"Audited {pin_count} pins. {len(findings)} unique advisory matches, "
        f"{len(accepted)} accepted, {len(blocked)} blocking."
    )
    if blocked:
        print("Update the affected pin and regenerate dependencies/uv.lock.")
    return bool(blocked)


def main(lock_path, report_path, allowlist_path):
    try:
        pins = lock_pins(tomllib.loads(Path(lock_path).read_text()))
        findings = audit_findings(
            json.loads(Path(report_path).read_text()), pins
        )
        accepted = active_acceptances(Path(allowlist_path), findings)
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"Python audit policy: {error}", file=sys.stderr)
        return 1
    return report_gate(findings, accepted, len(pins))


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
