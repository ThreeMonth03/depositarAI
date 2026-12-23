"""Verify pip-audit coverage and apply reviewed temporary risk acceptances."""

import json
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import tomllib

from depositarai.serialization import strict_json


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


def review_expiry(name, group, today):
    if (
        not re.fullmatch(r"[A-Za-z0-9-]+", group.get("owner", ""))
        or not group.get("reason", "").strip()
    ):
        raise ValueError(f"{name} needs an owner and a reason.")
    reviewed = date.fromisoformat(group["reviewed"])
    expires = date.fromisoformat(group["expires"])
    if reviewed > today or not timedelta(0) < expires - reviewed <= timedelta(
        30
    ):
        raise ValueError(f"{name} needs a review and expiry within 30 days.")
    if expires <= today:
        raise ValueError(f"{name} expired on {expires}. Fix or renew it.")
    return expires


def acceptance_keys(packages):
    if not packages:
        raise ValueError(
            "An acceptance needs exact package and advisory entries."
        )
    for package in packages:
        pin = (package["name"], package["version"])
        if not package["advisories"]:
            raise ValueError(f"{pin} needs exact advisory IDs.")
        for advisory in package["advisories"]:
            yield (*pin, advisory)


def active_acceptances(groups, findings, today):
    accepted = {}
    for index, group in enumerate(groups, 1):
        name = f"Group {index}"
        expires = review_expiry(name, group, today)
        for key in acceptance_keys(group["packages"]):
            if key not in findings:
                raise ValueError(f"Remove stale acceptance {key} from {name}.")
            if key in accepted:
                raise ValueError(
                    f"Remove duplicate acceptance {key} from {name}."
                )
            accepted[key] = expires
    return accepted


def report_gate(findings, accepted, pin_count):
    blocked = findings.keys() - accepted.keys()
    for key, (aliases, fixes) in sorted(findings.items()):
        name, version, advisory = key
        identifiers = ", ".join([advisory, *sorted(aliases - {advisory})])
        patched = ", ".join(sorted(fixes)) or "none listed"
        if key in accepted:
            status = f"accepted through {accepted[key]} (exclusive)"
        else:
            status = "blocking"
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
        groups = strict_json(Path(allowlist_path).read_bytes())
        accepted = active_acceptances(
            groups, findings, datetime.now(UTC).date()
        )
    except (KeyError, OSError, TypeError, ValueError) as error:
        print(f"Python audit policy: {error}", file=sys.stderr)
        return 1
    return report_gate(findings, accepted, len(pins))


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
