"""Treat contribution bodies as bounded Markdown data using only the stdlib."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.ci.github import contribution
from scripts.ci.source import public_text

REPOSITORY = "example/project"
DEPENDABOT_LOGIN = "dependabot[bot]"
DEPENDABOT_COMMIT = {
    "sha": "a" * 40,
    "author": DEPENDABOT_LOGIN,
    "committer": "web-flow",
    "verified": True,
}
DEPENDABOT_LABELS = ("dependencies", "area:ci", "priority:P3")
PR_FIELDS = {
    "Issue": "Related to #7",
    "Motivation": "A year refinement should preserve the selected format.",
    "Method": "Apply the validated time patch to the committed search state.",
    "Results": (
        "The state-patch regression passes; deployment acceptance is pending."
    ),
}
ISSUE_FIELDS = {
    "Work type": "Bug",
    "Parent issue": "None",
    "Motivation": "The CSV format disappears after a year refinement.",
    "Example / bug reproduction": (
        'New session: "Climate CSV"; then "Use 2024".'
    ),
    "Expected outcome": (
        "The topic and CSV remain selected while the year changes."
    ),
    "Scope and coordination": (
        "Owner: search; writes: state patch; resources: CPU tests."
    ),
    "Acceptance criteria": (
        "- [ ] AC-1: The follow-up retains topic and format."
    ),
}


def pr_body(**changes):
    values = {**PR_FIELDS, **changes}
    return "\n\n".join(
        "## " + name + "\n" + value for name, value in values.items()
    )


def issue_body(**changes):
    values = {**ISSUE_FIELDS, **changes}
    return "\n\n".join(
        "### " + name + "\n" + value for name, value in values.items()
    )


class ContributionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-contribution-test-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def event(self, *, kind="pull_request", body=None):
        return {
            "repository": {"full_name": REPOSITORY},
            kind: {"body": pr_body() if body is None else body, "number": 9},
        }

    def cli(self, value, *, kind="pull_request", raw=False, environment=None):
        path = self.root / "event.json"
        path.write_bytes(value if raw else json.dumps(value).encode())
        return self.invoke(
            ["--input", str(path), "--repository", REPOSITORY, "--kind", kind],
            environment,
        )

    def invoke(self, args=(), environment=None):
        output = io.StringIO()
        with (
            patch.dict(os.environ, environment or {}, clear=True),
            redirect_stdout(output),
        ):
            code = contribution.main(list(args))
        value = json.loads(output.getvalue())
        self.assertEqual({"status", "issues"}, set(value))
        self.assertIsInstance(value["status"], str)
        self.assertIsInstance(value["issues"], list)
        self.assertTrue(
            all(isinstance(issue, str) and issue for issue in value["issues"])
        )
        return code, value, output.getvalue()

    def dependabot_event(self, body="Bump the example dependency."):
        event = self.event(body=body)
        event["sender"] = {"login": DEPENDABOT_LOGIN}
        event["pull_request"].update(
            {
                "user": {"login": DEPENDABOT_LOGIN},
                "head": {
                    "ref": "dependabot/npm/example",
                    "sha": DEPENDABOT_COMMIT["sha"],
                },
                "labels": [{"name": name} for name in DEPENDABOT_LABELS],
            }
        )
        return event

    def dependabot_cli(self, event, commits=(DEPENDABOT_COMMIT,), total=None):
        path = self.root / "commits.json"
        path.write_text(
            json.dumps(
                {
                    "commits": commits,
                    "total_commits": len(commits) if total is None else total,
                }
            )
        )
        return self.cli(
            event, environment={"DEPENDABOT_COMMITS_PATH": str(path)}
        )

    def test_dependabot_pr_with_labels_passes_without_sections(self):
        code, result, _ = self.dependabot_cli(self.dependabot_event())
        self.assertEqual(
            (0, {"status": "passed", "issues": []}), (code, result)
        )

    def test_verified_dependabot_description_still_runs_public_text_scan(self):
        contact = "@".join(("audit", "fixture.invalid"))
        event = self.dependabot_event(f"Release notes mention {contact}.")
        code, result, output = self.dependabot_cli(event)
        self.assertEqual(
            (1, ["public_text_email at event.json (pull_request.body):1"]),
            (code, result["issues"]),
        )
        self.assertNotIn(contact, output)

    def test_dependabot_pr_requires_each_label(self):
        cases = (
            ("dependencies", "pr_dependabot_dependencies_label_missing"),
            ("area:ci", "pr_dependabot_area_label_missing"),
            ("priority:P3", "pr_dependabot_priority_label_missing"),
        )
        for label, issue in cases:
            with self.subTest(label=label):
                event = self.dependabot_event()
                event["pull_request"]["labels"].remove({"name": label})
                code, result, _ = self.dependabot_cli(event)
                self.assertEqual((1, [issue]), (code, result["issues"]))
        event = self.dependabot_event()
        event["pull_request"]["labels"] = []
        code, result, _ = self.dependabot_cli(event)
        self.assertEqual(1, code)
        self.assertCountEqual([issue for _, issue in cases], result["issues"])

    def test_dependabot_branch_name_does_not_exempt_human_or_other_bot(self):
        for login in ("example-user", "other[bot]", "Dependabot[bot]"):
            with self.subTest(login=login):
                event = self.dependabot_event()
                event["pull_request"]["user"]["login"] = login
                event["sender"]["login"] = login
                code, result, _ = self.cli(event)
                self.assertEqual(1, code)
                self.assertIn("pr_issue_missing", result["issues"])
                self.assertIn("pr_method_missing", result["issues"])
                self.assertIn("pr_motivation_missing", result["issues"])
                self.assertIn("pr_results_missing", result["issues"])

    def test_dependabot_author_with_other_branch_prefix_needs_sections(self):
        event = self.dependabot_event()
        event["pull_request"]["head"]["ref"] = "Dependabot/example"
        code, result, _ = self.dependabot_cli(event)
        self.assertEqual(1, code)
        self.assertIn("pr_issue_missing", result["issues"])

    def test_human_edit_or_push_to_dependabot_pr_needs_sections(self):
        for action in ("edited", "synchronize"):
            with self.subTest(action=action):
                event = self.dependabot_event()
                event["action"] = action
                event["sender"]["login"] = "example-user"
                code, result, _ = self.dependabot_cli(event)
                self.assertEqual(1, code)
                self.assertIn("pr_issue_missing", result["issues"])
                self.assertIn("pr_method_missing", result["issues"])
                self.assertIn("pr_motivation_missing", result["issues"])
                self.assertIn("pr_results_missing", result["issues"])

    def test_dependabot_pr_rejects_closing_directive(self):
        for body in ("Bump the example. Fixes #7", pr_body(Issue="Closes #7")):
            with self.subTest(body=body):
                event = self.dependabot_event(body)
                code, result, _ = self.dependabot_cli(event)
                self.assertEqual(
                    (1, ["pr_closing_directive_invalid"]),
                    (code, result["issues"]),
                )

    def test_dependabot_pr_rejects_human_commit_before_bot_commit(self):
        event = self.dependabot_event(pr_body())
        human = dict(DEPENDABOT_COMMIT, sha="b" * 40, author="example-user")
        code, result, _ = self.dependabot_cli(
            event, (human, DEPENDABOT_COMMIT)
        )
        self.assertEqual(
            (1, ["pr_dependabot_commit_invalid"]), (code, result["issues"])
        )

    def test_dependabot_pr_rejects_unverified_commit_identity(self):
        event = self.dependabot_event()
        for changes in ({"verified": False}, {"committer": "example-user"}):
            with self.subTest(changes=changes):
                commit = dict(DEPENDABOT_COMMIT, **changes)
                code, result, _ = self.dependabot_cli(event, (commit,))
                self.assertEqual(
                    (1, ["pr_dependabot_commit_invalid"]),
                    (code, result["issues"]),
                )

    def test_dependabot_pr_requires_complete_commit_evidence_for_event_head(
        self,
    ):
        event = self.dependabot_event()
        code, result, _ = self.cli(event)
        self.assertEqual(
            (1, ["pr_dependabot_commits_unverified"]), (code, result["issues"])
        )
        for commits, total in (
            ((), 0),
            ((DEPENDABOT_COMMIT,), 2),
            ((dict(DEPENDABOT_COMMIT, sha="b" * 40),), 1),
        ):
            with self.subTest(commits=commits, total=total):
                code, result, _ = self.dependabot_cli(event, commits, total)
                self.assertEqual(
                    (1, ["pr_dependabot_commits_unverified"]),
                    (code, result["issues"]),
                )

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.root, stderr=subprocess.PIPE, text=True
        ).strip()

    def init_git(self):
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.org")
        self.git("config", "user.name", "Fixture")

    def scan_git(self, *args, environment=None):
        env = dict(os.environ)
        env.pop(contribution.DENY_LIST_ENV, None)
        env.update(environment or {})
        return subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                str(Path(contribution.__file__).resolve()),
                *args,
            ],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def commit_event(self, issue, *messages):
        self.init_git()
        self.git("commit", "--allow-empty", "-qm", "Resolved #814.")
        base = self.git("rev-parse", "HEAD")
        for message in messages:
            self.git("commit", "--allow-empty", "-qm", message)
        head = self.git("rev-parse", "HEAD")
        event = self.event(body=pr_body(Issue=issue))
        event["pull_request"].update(base={"sha": base}, head={"sha": head})
        return event

    def scan_commit_event(self, event):
        path = self.root / "event.json"
        path.write_text(json.dumps(event))
        return self.scan_git(
            environment={
                "GITHUB_EVENT_NAME": "pull_request",
                "GITHUB_EVENT_PATH": str(path),
                "GITHUB_REPOSITORY": REPOSITORY,
                "REQUIRE_PR_COMMIT_RANGE": "1",
            }
        )

    def test_commit_body_with_accidental_closure_fails_even_before_head(self):
        event = self.commit_event(
            "Related to #976",
            "Update cache handling\n\nUse the fixed #976 Redis keys.",
            "Polish cache handling",
        )
        sha = self.git("rev-parse", "HEAD^")
        result = self.scan_commit_event(event)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(
            [
                f"pr_commit_closing_directive_invalid at {sha}: "
                "fixed #976. Reword the commit message."
            ],
            json.loads(result.stdout)["issues"],
        )

    def test_commit_closures_match_the_explicit_issue_section_targets(self):
        event = self.commit_event(
            "Closes #976\nResolves: https://github.com/example/project/issues/9",
            "FIXED: #976\n\nResolves EXAMPLE/PROJECT#9",
        )
        result = self.scan_commit_event(event)
        self.assertEqual(0, result.returncode, result.stdout)

    def test_commit_issue_urls_require_matching_declarations(self):
        event = self.commit_event(
            "Closes #7",
            "Closes <https://github.com/EXAMPLE/PROJECT/issues/7>",
            "Closes https://github.com/example/project/issues/8",
            "Closes https://github.com/example/other/issues/7",
        )
        result = self.scan_commit_event(event)
        self.assertEqual(1, result.returncode, result.stderr)
        issues = json.loads(result.stdout)["issues"]
        self.assertEqual(2, len(issues), issues)
        for target in ("example/project/issues/8", "example/other/issues/7"):
            self.assertTrue(any(target in issue for issue in issues), issues)

    def test_cross_repository_commit_closure_requires_its_own_target(self):
        event = self.commit_event("Closes #976", "ReSoLvEd: other/repo#976")
        result = self.scan_commit_event(event)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("ReSoLvEd other/repo#976", result.stdout)

    def test_commit_prose_without_a_closing_target_passes(self):
        event = self.commit_event("Related to #976", "This fixes the cache.")
        result = self.scan_commit_event(event)
        self.assertEqual(0, result.returncode, result.stdout)

    def test_clean_squashed_commit_passes(self):
        event = self.commit_event(
            "Related to #976", "Update cache handling\n\nRelated to #976"
        )
        result = self.scan_commit_event(event)
        self.assertEqual(0, result.returncode, result.stdout)

    def test_missing_commit_range_fails_closed(self):
        event = self.commit_event("Related to #976", "Update cache handling")
        event["pull_request"]["base"]["sha"] = "0" * 40
        result = self.scan_commit_event(event)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("pr_commit_messages_unverified", result.stdout)

    def test_public_text_rejects_private_ipv4_network_boundaries(self):
        for address in (
            "10.255.255.254",
            "172.16.0.0",
            "172.31.255.254",
            "192.168.255.254",
            "100.64.0.0",
            "100.127.255.254",
            "169.254.255.254",
        ):
            with self.subTest(address=address):
                body = f"Fixture uses `{address}/32`."
                self.assertEqual(
                    ["public_text_private_ipv4 at line 1"],
                    public_text.body_issues(body),
                )
                self.assertEqual(
                    [
                        "public_text_private_ipv4 at line 1",
                        "public_text_host_port at line 1",
                    ],
                    public_text.body_issues(f"Fixture uses `{address}:8080`."),
                )

    def test_public_text_accepts_loopback_host_ports(self):
        for endpoint in (
            "127.0.0.1:8080",
            "127.255.255.254:8080",
            "localhost:3000",
            "LOCALHOST.:3000",
            "[::1]:9090",
            "[0:0:0:0:0:0:0:1]:9090",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(
                    [], public_text.body_issues(f"http://{endpoint}/")
                )

    def test_public_text_flags_non_loopback_host_ports(self):
        for host in (
            "fixture-router",
            "fixture.invalid",
            "localhost.invalid",
            "128.0.0.1",
            "[::ffff:7f00:1]",
        ):
            with self.subTest(host=host):
                self.assertEqual(
                    ["public_text_host_port at line 1"],
                    public_text.body_issues(f"http://{host}:8080/"),
                )

    def test_public_text_deny_list_applies_to_loopback(self):
        self.assertEqual(
            ["public_text_deny_list at line 1"],
            public_text.body_issues("http://LOCALHOST:3000/", ("localhost",)),
        )

    def test_public_text_accepts_examples_and_standard_web_ports(self):
        body = """Outside the guarded ranges: 172.15.255.255, 172.32.0.0,
100.63.255.255, 100.128.0.0, 169.253.255.255, 169.255.0.0, 192.0.2.8,
and 127.0.0.1.
These are not IPv4 literals: 10.255.256.0 and version 10.2.3.4.5.
123+fixture@users.noreply.github.com and NOREPLY@Anthropic.com.
fixture@example.com, fixture@sub.example.org, and fixture@EXAMPLE.net.
fixture@depositarai.test and fixture@sub.depositarai.example.
https://depositarai.test:18443, example.com:18080 and sub.example.net:18080.
https://fixture.invalid:443, loopback:80, and [2001:db8::1]:443.
UTC timestamps: 2026-12-17T10:34:56Z and T12:34:56.
"""
        self.assertEqual([], public_text.body_issues(body))

    def test_public_text_diagnostics_include_raw_markdown_locations(self):
        private_example = "100.127.0.254"
        outside_allowlist = "audit+fixture@users.noreply.github.com.invalid"
        test_endpoint = "fixture-gateway.invalid:18443"
        body = pr_body(
            Results=(
                f"<!-- {private_example} -->\n"
                f"```text\n{outside_allowlist}\n```\n"
                f"[Fixture endpoint](https://{test_endpoint}/)"
            )
        )
        code, result, output = self.cli(self.event(body=body))
        self.assertEqual(1, code)
        self.assertEqual(
            [
                "public_text_email at event.json (pull_request.body):13",
                "public_text_host_port at event.json (pull_request.body):15",
                "public_text_private_ipv4 at event.json "
                "(pull_request.body):11",
            ],
            result["issues"],
        )
        for value in (private_example, outside_allowlist, test_endpoint):
            self.assertNotIn(value, output)

    def test_public_text_rejects_other_hosts_and_noreply_lookalikes(self):
        body = """review@anthropic.com and fixture@notexample.org.
https://fixture.example.invalid:18443 and example.org.invalid:18443.
[2001:db8::1]:54321 and fixture-router:65123.
"""
        self.assertEqual(
            [
                "public_text_email at line 1",
                "public_text_host_port at line 2",
                "public_text_host_port at line 3",
            ],
            public_text.body_issues(body),
        )

    def test_local_deny_list_applies_to_issue_events_and_raw_drafts(self):
        fixture = "Fixture-Site.Invalid"
        body = issue_body(**{"Expected outcome": f"Match {fixture} locally."})
        deny_list = self.root / "literals.txt"
        deny_list.write_text("\nfixture-site.invalid\n", encoding="utf-8")
        draft = self.root / "draft.md"
        draft.write_text(body, encoding="utf-8")
        event = self.root / "issue.json"
        event.write_text(json.dumps(self.event(kind="issue", body=body)))
        environment = {contribution.DENY_LIST_ENV: str(deny_list)}
        for args, location in (
            (["--text", str(draft)], "draft.md:14"),
            (
                ["--kind", "issue", "--input", str(event)],
                "issue.json (issue.body):14",
            ),
        ):
            with self.subTest(args=args):
                self.assertEqual(0, self.invoke(args)[0])
                code, result, output = self.invoke(args, environment)
                self.assertEqual(1, code)
                self.assertEqual(
                    [f"public_text_deny_list at {location}"], result["issues"]
                )
                self.assertNotIn(fixture, output)
        draft.write_text("fixture-siteXinvalid", encoding="utf-8")
        self.assertEqual(
            0, self.invoke(["--text", str(draft)], environment)[0]
        )

    def test_local_deny_list_applies_to_pr_description(self):
        deny_list = self.root / "literals.txt"
        deny_list.write_text("fixture-site.invalid\n", encoding="utf-8")
        event = self.root / "event.json"
        fixture = "Fixture-Site.Invalid"
        body = pr_body(Results=f"Passed.\n<!-- prefix{fixture}suffix -->")
        event.write_text(json.dumps(self.event(body=body)), encoding="utf-8")
        environment = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(event),
        }
        self.assertEqual(0, self.invoke(environment=environment)[0])
        environment[contribution.DENY_LIST_ENV] = str(deny_list)
        code, result, output = self.invoke(environment=environment)
        self.assertEqual(1, code)
        self.assertEqual(
            ["public_text_deny_list at event.json (pull_request.body):12"],
            result["issues"],
        )
        self.assertNotIn(fixture.casefold(), output.casefold())

    def test_reviewed_source_exceptions_are_bound_to_path_category_and_line(
        self,
    ):
        text = "fixture.invalid:18443 is at 169.254.255.254"
        digest = public_text.line_digest(text)
        manifest = self.root / "reviewed.json"
        manifest.write_text(
            json.dumps(
                {
                    "Synthetic port fixture": {
                        "fixture.txt": {"host_port": [digest]}
                    }
                }
            ),
            encoding="utf-8",
        )
        reviewed = public_text.load_reviewed(manifest)
        lines = [
            ("fixture.txt", 2, text),
            ("different.txt", 3, text),
            ("fixture.txt", 4, text + " changed"),
        ]
        self.assertEqual(
            [
                "public_text_private_ipv4 at fixture.txt:2",
                "public_text_private_ipv4 at different.txt:3",
                "public_text_host_port at different.txt:3",
                "public_text_private_ipv4 at fixture.txt:4",
                "public_text_host_port at fixture.txt:4",
            ],
            list(public_text.added_line_issues(lines, reviewed)),
        )

    def test_reviewed_source_exceptions_need_a_reason(self):
        manifest = self.root / "reviewed.json"
        for reviewed in ({"": {}}, {" ": {"fixture.txt": {"email": []}}}):
            with self.subTest(reviewed=reviewed):
                manifest.write_text(json.dumps(reviewed), encoding="utf-8")
                with self.assertRaises(ValueError):
                    public_text.load_reviewed(manifest)

    def test_docker_base_tag_is_not_a_private_registry_port(self):
        digest = "a" * 64
        tag = "21-jdk"
        port = 18443
        base = f"FROM public-tool:{tag}@sha256:{digest} AS tool-base"
        registry = f"registry.invalid:{port}/tool"
        docker_path = "deploy/Dockerfile"
        notes_path = "example.txt"
        rows = [
            (docker_path, 1, base),
            (
                docker_path,
                2,
                f"FROM {registry}:v1@sha256:{digest} AS tool-base",
            ),
            (notes_path, 3, base),
        ]
        self.assertEqual(
            [
                f"public_text_host_port at {docker_path}:2",
                f"public_text_host_port at {notes_path}:3",
            ],
            list(public_text.added_line_issues(rows, set())),
        )
        self.assertEqual(
            [f"public_text_deny_list at {docker_path}:1"],
            list(
                public_text.added_line_issues(
                    rows[:1], set(), ("public-tool",)
                )
            ),
        )

    def test_public_text_git_diff_scans_only_added_lines(self):
        self.init_git()
        document = self.root / "fixture space.txt"
        document.write_text(
            "audit@remove.invalid\nKeep\naudit@unchanged.invalid\n",
            encoding="utf-8",
        )
        (self.root / "original.txt").write_text(
            "audit@move.invalid\n", encoding="utf-8"
        )
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        self.git("mv", "original.txt", "moved.txt")
        document.write_text(
            "Keep\naudit@unchanged.invalid\n"
            "++ audit@addition.invalid\nhttps://fixture.invalid:18443/\n",
            encoding="utf-8",
        )
        (self.root / "fixture ü.txt").write_text(
            "172.31.255.254\n", encoding="utf-8"
        )
        self.git("add", ".")
        self.git("commit", "-qm", "head")
        result = self.scan_git("--diff", base, self.git("rev-parse", "HEAD"))
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(
            {
                "status": "failed",
                "issues": [
                    "public_text_email at fixture space.txt:3",
                    "public_text_host_port at fixture space.txt:4",
                    "public_text_private_ipv4 at fixture ü.txt:1",
                ],
            },
            json.loads(result.stdout),
        )

    def test_local_deny_list_scans_draft_and_added_lines_from_merge_base(self):
        self.init_git()
        document = self.root / "changes.txt"
        fixture = "Needle+Fixture"
        shared = f"Shared line with {fixture}\n"
        document.write_text(shared, encoding="utf-8")
        self.git("add", "changes.txt")
        self.git("commit", "-qm", "shared")
        self.git("branch", "topic")
        document.write_text("Base-only edit\n", encoding="utf-8")
        self.git("commit", "-qam", "base")
        self.git("branch", "base")
        self.git("switch", "-q", "topic")
        document.write_text(
            f"{shared}prefix{fixture}suffix\n", encoding="utf-8"
        )
        self.git("commit", "-qam", "head")
        deny_list = self.root / "literals.txt"
        deny_list.write_text(fixture.lower() + "\n", encoding="utf-8")
        draft = self.root / "draft.md"
        draft.write_text(f"Draft\n{fixture}\n", encoding="utf-8")
        diff = ["--diff", "base", "topic"]
        draft_args = ["--text", str(draft)]
        self.assertEqual(0, self.scan_git(*draft_args, *diff).returncode)
        environment = {contribution.DENY_LIST_ENV: str(deny_list)}
        for args, expected in (
            (diff, ["public_text_deny_list at changes.txt:2"]),
            (
                draft_args + diff,
                [
                    "public_text_deny_list at draft.md:2",
                    "public_text_deny_list at changes.txt:2",
                ],
            ),
        ):
            result = self.scan_git(*args, environment=environment)
            self.assertEqual(1, result.returncode, result.stderr)
            self.assertEqual(expected, json.loads(result.stdout)["issues"])
            self.assertNotIn(fixture.casefold(), result.stdout.casefold())

    def test_pr_accepts_bare_local_and_exact_url_references(self):
        for reference in (
            "Related to #7",
            "Closes https://github.com/example/project/issues/7",
            "[Delivered Issue](https://github.com/example/project/issues/7)",
            "See [external context](https://example.test/) and #7.",
        ):
            with self.subTest(reference=reference):
                self.assertEqual(
                    [],
                    contribution.validate_pr(
                        pr_body(Issue=reference), REPOSITORY
                    ),
                )

    def test_negated_partial_delivery_cannot_hide_a_closing_directive(self):
        body = pr_body(
            Issue="Related to #123",
            Results="This work does not close #123.",
        )
        self.assertIn(
            "pr_closing_directive_invalid",
            contribution.validate_pr(body, REPOSITORY),
        )

    def test_regression_directives_keep_the_issue_link_separate(self):
        lines = "Fixes regression from #12\nFixes regression from #13"
        body = pr_body(Issue="Related to #7\n" + lines)
        self.assertEqual([], contribution.validate_pr(body, REPOSITORY))
        self.assertEqual(
            {"12", "13"}, contribution.regression_references(body)
        )
        self.assertEqual(
            ["pr_issue_link_missing"],
            contribution.validate_pr(pr_body(Issue=lines), REPOSITORY),
        )

    def test_regression_directives_require_standalone_local_pr_numbers(self):
        for line in (
            "Fixes regression from #0",
            "Fixes regression from #012",
            "Fixes regression from example/project#12",
            "Fixes regression from #12 and #13",
            "Fixes regression from",
            "Fixes regression #12",
            "- Fixes regression from #12",
            "This does not fix: Fixes regression from #12",
        ):
            with self.subTest(line=line):
                body = pr_body(Issue="Related to #7\n" + line)
                self.assertEqual(
                    ["pr_regression_directive_invalid"],
                    contribution.validate_pr(body, REPOSITORY),
                )
        body = pr_body(Results="Fixes regression from #12")
        self.assertEqual(
            ["pr_regression_directive_invalid"],
            contribution.validate_pr(body, REPOSITORY),
        )

    def test_regression_examples_do_not_supply_references(self):
        body = pr_body(
            Issue="Related to #7\n<!-- Fixes regression from #12 -->",
            Results="`Fixes regression from #13`\n```\n"
            "Fixes regression from #14\n```",
        )
        self.assertEqual([], contribution.validate_pr(body, REPOSITORY))
        self.assertEqual(set(), contribution.regression_references(body))

    def test_issue_closures_require_standalone_positive_lines(
        self,
    ):
        for keyword in (
            "close",
            "closes",
            "closed",
            "fix",
            "fixes",
            "fixed",
            "resolve",
            "resolves",
            "resolved",
        ):
            for spelling in (keyword, keyword.upper(), keyword.title() + ":"):
                for reference in (
                    "#123",
                    "https://github.com/example/project/issues/123",
                ):
                    with self.subTest(spelling=spelling, reference=reference):
                        body = pr_body(Issue=spelling + " " + reference)
                        self.assertEqual(
                            [], contribution.validate_pr(body, REPOSITORY)
                        )
        self.assertEqual(
            [],
            contribution.validate_pr(
                pr_body(Issue="Related to #123\n\nCloses: #124.\nFixes #125"),
                REPOSITORY,
            ),
        )

    def test_embedded_outside_and_conditional_closing_directives_are_rejected(
        self,
    ):
        for body in (
            pr_body(Issue="This change closes #123."),
            pr_body(Issue="Closes #123 if the remaining work is accepted."),
            pr_body(Issue="Closes #123, fixes #124"),
            pr_body(Issue="- Closes #123"),
            pr_body(Issue="> Closes #123"),
            pr_body(Issue="**Closes #123**"),
            "Closes #123\n\n" + pr_body(),
            pr_body(Method="Closes #123"),
            pr_body(Results="Fixed: #123"),
            pr_body() + "\n\n## Other\nResolves #123",
            pr_body() + "\n\n## Closes #123\nAn unrelated section.",
        ):
            with self.subTest(body=body):
                self.assertIn(
                    "pr_closing_directive_invalid",
                    contribution.validate_pr(body, REPOSITORY),
                )

    def test_split_and_other_reference_forms_cannot_bypass_closing_placement(
        self,
    ):
        for directive in (
            "Closes\n#123",
            "CLOSES:\n\n#123",
            "This does not close example/project#123.",
            "This does not resolve other/project#123.",
            "This does not fix https://github.com/example/project/issues/123.",
            (
                "This does not fix <https://github.com/example/project/issues/"
                "123>."
            ),
            "This does not close [#123](https://example.test/).",
            (
                "This does not close "
                "[delivered](https://github.com/example/project/issues/123)."
            ),
        ):
            with self.subTest(directive=directive):
                self.assertIn(
                    "pr_closing_directive_invalid",
                    contribution.validate_pr(
                        pr_body(Results=directive), REPOSITORY
                    ),
                )

    def test_closing_examples_remain_data_in_existing_markdown_boundaries(
        self,
    ):
        for example in (
            "```text\nThis does not close #123.\n```",
            "~~~text\nCloses #123\n~~~",
            "<!-- This does not close #123. -->\nActual result is retained.",
            "The literal example is `does not close #123`.",
            "The literal example is ``does not close #123``.",
            "    This does not close #123.\nActual result is retained.",
        ):
            with self.subTest(example=example):
                self.assertEqual(
                    [],
                    contribution.validate_pr(
                        pr_body(Results=example), REPOSITORY
                    ),
                )

    def test_unmatched_escaped_or_suffixed_code_cannot_hide_closures(
        self,
    ):
        for prose in (
            "An unmatched ` span does not close #123.",
            "An unmatched ` span\nThis does not close #123.",
            "An unmatched ` span\n\nThis does not close #123.\n\nAnother `.",
            (
                "An unmatched ` span\n"
                "## Other\n"
                "This does not close #123.\n"
                "Another `."
            ),
            "Escaped \\` text does not close #123 \\`.",
        ):
            with self.subTest(prose=prose):
                self.assertIn(
                    "pr_closing_directive_invalid",
                    contribution.validate_pr(
                        pr_body(Results=prose), REPOSITORY
                    ),
                )
        self.assertIn(
            "pr_closing_directive_invalid",
            contribution.validate_pr(
                pr_body(Issue="Closes #123 `only later`"), REPOSITORY
            ),
        )

    def test_closing_guard_cli_returns_fixed_diagnostics_without_echoing_prose(
        self,
    ):
        prose = "private-canary does not close #123."
        code, result, output = self.cli(
            self.event(body=pr_body(Results=prose))
        )
        self.assertEqual(
            (
                1,
                {
                    "status": "failed",
                    "issues": ["pr_closing_directive_invalid"],
                },
            ),
            (code, result),
        )
        self.assertNotIn(prose, output)

    def test_long_closing_prose_and_link_labels_remain_bounded_data(self):
        for issue in (
            "Closes #123" + " " * 50_000 + "pending",
            "Related to #123\nCloses ["
            + "A" * 50_000
            + "](https://example.test/)",
            "Related to #123\n`" + "A" * 50_000 + " does not close #123",
        ):
            with self.subTest(prefix=issue[:20]):
                problems = contribution.validate_pr(
                    pr_body(Issue=issue), REPOSITORY
                )
                self.assertEqual(
                    "https://example.test/" not in issue,
                    "pr_closing_directive_invalid" in problems,
                )

    def test_pr_requires_each_nonempty_section(self):
        for heading in PR_FIELDS:
            with self.subTest(heading=heading):
                issues = contribution.validate_pr(
                    pr_body(**{heading: ""}), REPOSITORY
                )
                self.assertIn("pr_" + heading.lower() + "_missing", issues)

    def test_placeholders_and_hidden_comments_do_not_fill_required_sections(
        self,
    ):
        for value in (
            "TODO",
            "TBD",
            "N/A",
            "None",
            "_No response_",
            "...",
            "-",
            "[ ]",
            "<!-- Real-looking explanation that is invisible in the PR. -->",
        ):
            with self.subTest(value=value):
                self.assertIn(
                    "pr_motivation_missing",
                    contribution.validate_pr(
                        pr_body(Motivation=value), REPOSITORY
                    ),
                )

    def test_headings_are_casefolded_but_require_the_declared_level_and_space(
        self,
    ):
        body = pr_body().replace("## Motivation", "## mOtIvAtIoN")
        self.assertEqual([], contribution.validate_pr(body, REPOSITORY))
        for replacement in ("##Motivation", "# Motivation", "### Motivation"):
            with self.subTest(replacement=replacement):
                self.assertIn(
                    "pr_motivation_missing",
                    contribution.validate_pr(
                        pr_body().replace("## Motivation", replacement),
                        REPOSITORY,
                    ),
                )

    def test_comments_and_external_labels_cannot_supply_issue_links(
        self,
    ):
        for reference in (
            "`#7`",
            "```text\n#7\n```",
            "~~~text\n#7\n~~~",
            "<!-- Closes #7 -->",
            "[ #7 ](https://example.test/)",
            "![#7](https://github.com/example/project/issues/7)",
            "    Related to #7",
            "#0",
            "#-7",
        ):
            with self.subTest(reference=reference):
                self.assertIn(
                    "pr_issue_link_missing",
                    contribution.validate_pr(
                        pr_body(Issue=reference), REPOSITORY
                    ),
                )

    def test_issue_urls_must_target_the_same_repository_and_exact_issue_path(
        self,
    ):
        for reference in (
            "https://github.com/other/project/issues/7",
            "http://github.com/example/project/issues/7",
            "https://github.com.evil.test/example/project/issues/7",
            "https://user@github.com/example/project/issues/7",
            "https://github.com/example/project/pull/7",
            "https://github.com/example/project/issues/7?token=example",
            "https://github.com/example/project/issues/7#comment-1",
            "https://github.com/example/project/issues/7/extra",
        ):
            with self.subTest(reference=reference):
                self.assertIn(
                    "pr_issue_link_missing",
                    contribution.validate_pr(
                        pr_body(Issue=reference), REPOSITORY
                    ),
                )

    def test_fenced_and_commented_headings_cannot_forge_missing_sections(self):
        body = pr_body(Motivation="")
        for wrapped in (
            "```markdown\n## Motivation\nA convincing reason.\n```",
            "<!--\n## Motivation\nA convincing reason.\n-->",
        ):
            with self.subTest(wrapped=wrapped):
                self.assertIn(
                    "pr_motivation_missing",
                    contribution.validate_pr(
                        body + "\n\n" + wrapped, REPOSITORY
                    ),
                )

    def test_duplicate_sections_are_rejected(self):
        self.assertIn(
            "pr_duplicate_section",
            contribution.validate_pr(
                pr_body() + "\n\n## Results\nAnother result.", REPOSITORY
            ),
        )

    def test_cross_line_comments_do_not_reinterpret_fenced_raw_content(self):
        body = (
            "## Motivation\nA<!-- hidden\n-->```html\n<!-- raw\n"
            "## Issue\n-->\n~~~~\n```\ntail\n## Results\ndone"
        )
        self.assertEqual(
            contribution._sections(body, 2),
            (
                {
                    "motivation": (
                        ["A", "<!-- raw", "## Issue", "-->", "~~~~", "tail"],
                        ["A", "tail"],
                    ),
                    "results": (["done"], ["done"]),
                },
                False,
                [
                    (None, "## Motivation"),
                    ("motivation", "A"),
                    ("motivation", "tail"),
                    (None, "## Results"),
                    ("results", "done"),
                ],
            ),
        )

    def test_open_comment_state_survives_an_intervening_fence(self):
        body = (
            "## Method\n```text <!-- open\n## Issue\n```\n"
            "## Results\nhidden until -->## Visible\nbody"
        )
        self.assertEqual(
            contribution._sections(body, 2),
            (
                {
                    "method": (["## Issue", ""], [""]),
                    "visible": (["body"], ["body"]),
                },
                False,
                [
                    (None, "## Method"),
                    ("method", ""),
                    (None, "## Visible"),
                    ("visible", "body"),
                ],
            ),
        )

    def test_unterminated_blocks_keep_raw_content_and_visible_blanks(self):
        cases = (
            (
                "```\nraw <!--\n## Results",
                ["raw <!--", "## Results"],
                [],
            ),
            (
                "before<!--\nhidden\n## Results",
                ["before", "", ""],
                ["before", "", ""],
            ),
        )
        for suffix, content, visible in cases:
            with self.subTest(suffix=suffix):
                sections, duplicate, prose = contribution._sections(
                    "## Motivation\n" + suffix, 2
                )
                self.assertEqual(sections, {"motivation": (content, visible)})
                self.assertFalse(duplicate)
                self.assertEqual(
                    prose,
                    [(None, "## Motivation")]
                    + [("motivation", line) for line in visible],
                )

    def test_repeated_unknown_headings_preserve_order_and_duplicate_verdict(
        self,
    ):
        suffix = "\n## Other\none\n## OTHER\ntwo"
        sections, duplicate, prose = contribution._sections(suffix, 2)
        self.assertEqual(sections, {"other": (["one", "two"], ["one", "two"])})
        self.assertTrue(duplicate)
        self.assertEqual(
            prose[-4:],
            [
                (None, "## Other"),
                ("other", "one"),
                (None, "## OTHER"),
                ("other", "two"),
            ],
        )
        self.assertEqual(
            contribution.validate_pr(pr_body() + suffix, REPOSITORY),
            ["pr_duplicate_section"],
        )

    def test_heading_casefold_indent_and_trailing_hash_rules_remain_exact(
        self,
    ):
        cases = (
            ("   ## Straße ###", "strasse"),
            ("## Results###", "results###"),
            ("## Results ###", "results"),
            ("## \tMETHOD\t###", "method"),
            ("##\tIssue", "issue"),
            ("    ## Issue", None),
            ("\t## Issue", None),
            ("##\u00a0Issue", None),
            ("### Issue", None),
        )
        for heading, name in cases:
            with self.subTest(heading=heading):
                sections, duplicate, _ = contribution._sections(
                    heading + "\nvalue", 2
                )
                self.assertEqual(
                    sections,
                    {} if name is None else {name: (["value"], ["value"])},
                )
                self.assertFalse(duplicate)

    def test_only_matching_long_enough_bare_fences_close_literal_content(self):
        body = (
            "## Method\n  ````python\n```\n~~~~\n```` suffix\n"
            "````` \t\noutside"
        )
        sections, duplicate, prose = contribution._sections(body, 2)
        self.assertEqual(
            sections,
            {
                "method": (
                    ["```", "~~~~", "```` suffix", "outside"],
                    ["outside"],
                )
            },
        )
        self.assertFalse(duplicate)
        self.assertEqual(prose, [(None, "## Method"), ("method", "outside")])

    def test_unmatched_inline_code_hides_links_but_not_closing_hazards(self):
        self.assertEqual(contribution._references(["`#7"], REPOSITORY), set())
        self.assertTrue(
            contribution._invalid_closing(
                [("results", "`does not close #7")], REPOSITORY
            )
        )

    def test_isolated_cli_keeps_literals_and_fixed_closing_diagnostics(self):
        script = Path(contribution.__file__)
        cases = (
            (pr_body(Results="```html\n<!-- raw -->\n```"), 0, []),
            (
                pr_body(Results="canary `does not close #7"),
                1,
                ["pr_closing_directive_invalid"],
            ),
        )
        for body, code, issues in cases:
            path = self.root / "isolated-event.json"
            path.write_text(
                json.dumps(self.event(body=body)), encoding="utf-8"
            )
            completed = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    str(script),
                    "--input",
                    str(path),
                    "--repository",
                    REPOSITORY,
                    "--kind",
                    "pull_request",
                ],
                env={},
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(completed.returncode, code)
            self.assertEqual(json.loads(completed.stdout)["issues"], issues)
            self.assertEqual(completed.stderr, "")
            self.assertNotIn("canary", completed.stdout)

    def test_issue_supports_top_level_work_and_linked_subissues(self):
        for kind in ("Bug", "Change"):
            with self.subTest(kind=kind):
                self.assertEqual(
                    [],
                    contribution.validate_issue(
                        issue_body(**{"Work type": kind}), REPOSITORY, 9
                    ),
                )
        for parent in ("#7", "https://github.com/example/project/issues/7"):
            with self.subTest(parent=parent):
                self.assertEqual(
                    [],
                    contribution.validate_issue(
                        issue_body(
                            **{
                                "Work type": "Sub-issue",
                                "Parent issue": parent,
                            }
                        ),
                        REPOSITORY,
                        9,
                    ),
                )

    def test_issue_requires_all_sections_and_a_supported_work_type(self):
        codes = {
            "Work type": "work_type",
            "Motivation": "motivation",
            "Example / bug reproduction": "example",
            "Expected outcome": "expected_outcome",
            "Scope and coordination": "scope",
            "Acceptance criteria": "acceptance",
            "Parent issue": "parent",
        }
        for heading, code in codes.items():
            with self.subTest(heading=heading):
                self.assertIn(
                    "issue_" + code + "_missing",
                    contribution.validate_issue(
                        issue_body(**{heading: ""}), REPOSITORY
                    ),
                )
        self.assertIn(
            "issue_work_type_invalid",
            contribution.validate_issue(
                issue_body(**{"Work type": "Task"}), REPOSITORY
            ),
        )

    def test_subissue_parent_is_local_nonself_and_cannot_be_none_or_code(self):
        for parent in (
            "None",
            "#9",
            "`#7`",
            "```\n#7\n```",
            "https://github.com/other/project/issues/7",
            "[#7](https://example.test/)",
        ):
            with self.subTest(parent=parent):
                self.assertTrue(
                    contribution.validate_issue(
                        issue_body(
                            **{
                                "Work type": "Sub-issue",
                                "Parent issue": parent,
                            }
                        ),
                        REPOSITORY,
                        9,
                    )
                )
        for number in (True, 0, -1, "9"):
            with self.subTest(number=number):
                self.assertIn(
                    "issue_number_invalid",
                    contribution.validate_issue(
                        issue_body(), REPOSITORY, number
                    ),
                )

    def test_code_examples_remain_data_including_literal_html_comments(self):
        for example in (
            '```python\nprint("small reproduction")\n```',
            "```html\n<!-- literal markup in the reported input -->\n```",
            "```diff\n- clear formats\n+ keep formats\n```",
        ):
            with self.subTest(example=example):
                self.assertEqual(
                    [],
                    contribution.validate_issue(
                        issue_body(**{"Example / bug reproduction": example}),
                        REPOSITORY,
                    ),
                )

    def test_manual_cli_validates_both_event_kinds_with_structured_output(
        self,
    ):
        for kind, body in (
            ("pull_request", pr_body()),
            ("issue", issue_body()),
        ):
            with self.subTest(kind=kind):
                code, result, _ = self.cli(
                    self.event(kind=kind, body=body), kind=kind
                )
                self.assertEqual(
                    (0, {"status": "passed", "issues": []}), (code, result)
                )

    def test_invalid_metadata_and_empty_github_body_use_exit_one(self):
        for body in ("", pr_body(Method="TODO"), None):
            with self.subTest(body=body):
                event = self.event()
                event["pull_request"]["body"] = body
                code, result, _ = self.cli(event)
                self.assertEqual(1, code)
                self.assertEqual("failed", result["status"])
                self.assertTrue(result["issues"])

    def test_invalid_json_and_event_shapes_use_exit_two(
        self,
    ):
        encoded_body = json.dumps(pr_body())
        for raw in (
            b"{",
            b"[]",
            b"{}",
            b'{"repository":[]} ',
            (
                '{"pull_request":{"body":'
                + encoded_body
                + ',"body":'
                + encoded_body
                + "}}"
            ).encode(),
            (
                '{"pull_request":{"body":' + encoded_body + '},"ignored":NaN}'
            ).encode(),
        ):
            with self.subTest(raw=raw):
                code, result, _ = self.cli(raw, raw=True)
                self.assertEqual(
                    (2, "invalid_input"), (code, result["status"])
                )
        for event in (
            {"pull_request": {}},
            {"pull_request": []},
            self.event() | {"repository": {"full_name": "another/project"}},
        ):
            with self.subTest(event=event):
                self.assertEqual(2, self.cli(event)[0])

    def test_byte_bounds_and_invalid_repository_are_rejected(self):
        self.assertEqual(
            ["body_invalid"],
            contribution.validate_pr(
                pr_body() + "x" * contribution.MAX_INPUT_BYTES, REPOSITORY
            ),
        )
        self.assertEqual(
            2,
            self.cli(
                self.event(body=pr_body() + "x" * contribution.MAX_INPUT_BYTES)
            )[0],
        )
        path = self.root / "event.json"
        event = self.event()
        event.pop("repository")
        path.write_text(json.dumps(event))
        for repository in (
            "missing-slash",
            "example/..",
            "example/project;touch marker",
        ):
            with self.subTest(repository=repository):
                code, result, output = self.invoke(
                    [
                        "--input",
                        str(path),
                        "--repository",
                        repository,
                        "--kind",
                        "pull_request",
                    ]
                )
                self.assertEqual(
                    (2, "invalid_input"), (code, result["status"])
                )
                self.assertNotIn(repository, output)

    def test_automatic_pr_event_and_explicit_event_path_share_the_validator(
        self,
    ):
        path = self.root / "event.json"
        path.write_text(json.dumps(self.event()))
        environment = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_EVENT_PATH": str(path),
            "GITHUB_REPOSITORY": REPOSITORY,
        }
        self.assertEqual(0, self.invoke(environment=environment)[0])
        environment["GITHUB_EVENT_PATH"] = str(self.root / "missing.json")
        self.assertEqual(
            0, self.invoke(["--event", str(path)], environment)[0]
        )

    def test_a_named_event_is_never_skipped(self):
        path = self.root / "event.json"
        push = {"GITHUB_EVENT_NAME": "push", "GITHUB_REPOSITORY": REPOSITORY}
        for option in ("--event", "--input"):
            path.write_text(json.dumps(self.event()))
            with self.subTest(option=option):
                self.assertEqual(0, self.invoke([option, str(path)], push)[0])
                path.write_text("{")
                self.assertEqual(2, self.invoke([option, str(path)], push)[0])

    def test_unrelated_automatic_events_skip_without_reading_any_file(self):
        for name in ("push", "issues", "workflow_dispatch", ""):
            environment = {
                "GITHUB_EVENT_NAME": name,
                "GITHUB_EVENT_PATH": "/untrusted/not-read",
                "GITHUB_REPOSITORY": "invalid-repository",
            }
            with (
                self.subTest(name=name),
                patch.object(
                    Path,
                    "open",
                    side_effect=AssertionError("unexpected event read"),
                ),
            ):
                code, result, _ = self.invoke(environment=environment)
                self.assertEqual(
                    (0, {"status": "skipped", "issues": []}), (code, result)
                )

    def test_shell_like_examples_are_never_executed_fetched_or_echoed(self):
        marker = self.root / "must-not-exist"
        payload = "$(touch " + str(marker) + ") `touch " + str(marker) + "`"
        body = pr_body(Method="```sh\n" + payload + "\n```")
        with (
            patch(
                "os.system",
                side_effect=AssertionError("unexpected shell execution"),
            ),
            patch(
                "subprocess.Popen",
                side_effect=AssertionError("unexpected child process"),
            ),
            patch(
                "urllib.request.urlopen",
                side_effect=AssertionError("unexpected URL fetch"),
            ),
            patch(
                "socket.create_connection",
                side_effect=AssertionError("unexpected network"),
            ),
        ):
            self.assertEqual([], contribution.validate_pr(body, REPOSITORY))
            code, result, output = self.cli(self.event(body=body))
        self.assertEqual(
            (0, {"status": "passed", "issues": []}), (code, result)
        )
        self.assertFalse(marker.exists())
        self.assertNotIn(payload, output)
        self.assertNotIn(str(marker), output)

    def test_long_unmatched_markdown_and_repeated_comments_remain_plain_data(
        self,
    ):
        for value in (
            "A" * 50_000,
            "[" * 50_000,
            "`" * 50_000 + "unclosed literal",
            "A" * 50_000 + "://github.com/example/project/issues/7",
        ):
            with self.subTest(prefix=value[:20]):
                self.assertIn(
                    "pr_issue_link_missing",
                    contribution.validate_pr(pr_body(Issue=value), REPOSITORY),
                )
        self.assertEqual(
            [],
            contribution.validate_pr(
                pr_body(Method="visible <!-- hidden --> " * 5_000), REPOSITORY
            ),
        )


if __name__ == "__main__":
    unittest.main()
