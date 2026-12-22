"""Fixtures for the single-source CI tool rules."""

import json
import sys
import unittest
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.ci import install_policy, pin_policy, tool_policy
from search.operations.shared.paths import repository_root

# This module is also imported under unittest without pytest.
if "pytest" in sys.modules:
    import pytest

    pytestmark = pytest.mark.integration


class ToolPolicyTests(unittest.TestCase):
    def test_repeated_manifest_pins_fail(self):
        digest = "a" * 64
        pins = tool_policy.read_manifest(
            f"node_version=99.8.7\nnode_sha256={digest}\n"
            'node_url="https://example.test/v${node_version}"'
        )
        self.assertEqual(pins["node_url"], "https://example.test/v99.8.7")
        self.assertEqual(
            list(tool_policy.duplicate_pins(f"node99.8.7-{digest}", pins)),
            ["node_version", "node_sha256"],
        )
        self.assertFalse(list(tool_policy.duplicate_pins("99.8.70", pins)))

    def test_locked_python_package_conflicts_even_at_a_different_version(self):
        pins = tool_policy.read_manifest("Example__Tool_version=99.8.7")
        lock = {"package": [{"name": "example-tool", "version": "2.0"}]}
        (error,) = tool_policy.python_pin_errors(pins, {}, lock)
        self.assertIn("Example__Tool_version", error)
        self.assertIn(str(tool_policy.PYTHON_LOCK), error)

    def test_project_pin_conflicts_before_the_lock_is_updated(self):
        pins = tool_policy.read_manifest(
            "example_tool_version=99.8.7\nexample_range_version=99.8.7"
        )
        project = {
            "dependency-groups": {
                "lint": [
                    {"include-group": "shared"},
                    'Example.Tool[cli] == 2.0; python_version >= "3.11"',
                    "example-range==2.*",
                ],
                "shared": [],
            }
        }
        (error,) = tool_policy.python_pin_errors(pins, project, {})
        self.assertIn("example_tool_version", error)
        self.assertIn(str(tool_policy.PYTHON_PROJECT), error)

    def test_repository_passes_tool_policy(self):
        self.assertEqual(list(tool_policy.repository_errors()), [])

    def test_scope_patterns_match_whole_paths(self):
        project = {
            "tool": {
                "basedpyright": {"include": ["search"], "strict": ["search"]},
                "coverage": {"report": {"include": ["missing/**"]}},
            }
        }
        ruff = {
            "lint": {
                "per-file-ignores": {
                    "search/**/example.py": [],
                    "search/**/nested.py": [],
                    "search/*/nested.py": [],
                    "example.py": [],
                }
            },
            "per-file-target-version": {"search/[e]xample.py": "py312"},
        }
        self.assertEqual(
            list(
                tool_policy.scope_errors(
                    project,
                    ruff,
                    [
                        Path("search/example.py"),
                        Path("search/a/b/nested.py"),
                    ],
                )
            ),
            [
                "coverage.include: 'missing/**' matches no tracked file",
                "ruff.per-file-ignores: 'search/*/nested.py'"
                " matches no tracked file",
                "ruff.per-file-ignores: 'example.py' matches no tracked file",
            ],
        )

    def test_development_guide_uses_shared_installers(self):
        path = "docs/guide/development.md"
        source = (repository_root() / path).read_text()
        self.assertEqual(list(install_policy.scan(path, source)), [])

    def test_only_reviewed_exception_data_is_exempt(self):
        for name in ("container-allowlist.json", "exception-registry.toml"):
            self.assertFalse(
                tool_policy.checks_duplicate_pins(Path("scripts/ci") / name)
            )
            self.assertTrue(
                tool_policy.checks_duplicate_pins(Path(".github") / name)
            )
        self.assertTrue(
            tool_policy.checks_duplicate_pins(Path("scripts/ci/other.json"))
        )

    def test_observability_validators_match_chart_image_tags(self):
        pins = {
            f"{component}_version": "99.8.7"
            for component in tool_policy.OBSERVABILITY_VALIDATORS
        }
        chart = """images:
  alloy: example.test/team/alloy:v99.8.7@sha256:abc
  loki: example.test/loki:99.8.7
  prometheus: example.test/prometheus:v99.8.7
"""
        self.assertFalse(list(tool_policy.observability_errors(chart, pins)))
        for component, tool in tool_policy.OBSERVABILITY_VALIDATORS.items():
            with self.subTest(component=component):
                wrong = {**pins, f"{component}_version": "99.8.8"}
                (error,) = tool_policy.observability_errors(chart, wrong)
                self.assertIn(tool, error)
        untagged = chart.replace("/loki:99.8.7", "/loki@sha256:abc")
        self.assertTrue(list(tool_policy.observability_errors(untagged, pins)))

    def test_new_direct_commands_fail_in_repository_sources(self):
        npm = "npm"
        pip = "pip"
        curl = "curl"
        wget = "wget"
        apt = "apt-get"
        apk = "apk"
        gh = "gh"
        cases = (
            (
                ".github/workflows/x.yml",
                f"jobs: {{job: {{steps: [{{run: {npm} --prefix web ci}}]}}}}",
            ),
            (
                ".github/actions/x/action.yml",
                "runs: {using: composite, steps: "
                f"[{{run: {gh} release download}}]}}",
            ),
            ("scripts/nested/new.sh", f"{pip} install package"),
            ("Makefile", f"install:\n\t@{wget} https://example.test/pkg"),
            (
                "Makefile",
                f"fetch:\n\t@{wget} -o /dev/null https://example.test",
            ),
            ("script.sh", f'"{npm}" ci'),
            ("script.sh", f"{curl} -o /dev/null.tar https://example.test"),
            (
                "script.py",
                f'recipe = "{curl} -o out https://example.test/pkg"',
            ),
            ("script.py", f'args = [{npm!r}, "install", "package"]'),
            (
                "deploy/nested/Dockerfile",
                f"RUN {apt} -o Acquire::Retries=2 install -y example",
            ),
            ("deploy/nested/Dockerfile", f'RUN ["{apk}", "add", "example"]'),
            (
                "deploy/nested/Dockerfile",
                f"RUN --network=none <<'SH'\n{pip} install package\nSH",
            ),
            (
                "docs/example.md",
                f"{chr(96) * 3}bash\n{npm} ci\n{chr(96) * 3}\n",
            ),
        )
        for filename, source in cases:
            with self.subTest(filename=filename, source=source):
                sites = list(install_policy.scan(filename, source))
                self.assertEqual(len(sites), 1)
                (error,) = install_policy.ratchet(sites, Counter(), Counter())
                self.assertIn(f"{filename}:", error)
                self.assertIn("belongs in a shared installer", error)

    def test_removal_requires_pruning_the_baseline(self):
        npm = "npm"
        (site,) = install_policy.scan("Dockerfile", f"RUN {npm} ci")
        old = Counter({site[0]: 2})
        (stale,) = install_policy.ratchet([site], old, old)
        self.assertIn("remove stale", stale)
        pruned = Counter({site[0]: 1})
        self.assertEqual(list(install_policy.ratchet([site], pruned, old)), [])
        self.assertEqual(list(install_policy.ratchet([], Counter(), old)), [])

    def test_baseline_cannot_register_a_new_site(self):
        npm = "npm"
        (site,) = install_policy.scan("Dockerfile", f"RUN {npm} ci")
        added = Counter({site[0]: 1})
        (error,) = install_policy.ratchet([site], added, Counter())
        self.assertIn("grew shrink-only", error)

    def test_runtime_probe_and_authorized_installer(self):
        curl = "curl"
        npm = "npm"
        self.assertEqual(
            list(
                install_policy.scan(
                    "check.sh",
                    f"{curl} --fail -o /dev/null https://example.test",
                )
            ),
            [],
        )
        self.assertEqual(
            list(
                install_policy.scan("scripts/ci/install-npm.sh", f"{npm} ci")
            ),
            [],
        )

    def test_http_probes_do_not_emit_a_body(self):
        curl = "curl"
        wget = "wget"
        fence = chr(96) * 3
        url = "https://example.test/healthz"
        code = "%{http_code}"
        probes = (
            ("check.sh", f"{curl} --output /dev/null {url}"),
            ("check.sh", f"{curl} --head -o/dev/null {url}"),
            ("check.sh", f"{curl} -XHEAD -o /dev/null {url}"),
            ("check.sh", f"{curl} -I -D /dev/null -o /dev/null {url}"),
            ("check.sh", f"{curl} -o /dev/null -D - {url}"),
            (
                "check.sh",
                f"{curl} --dump-header - --output /dev/null "
                f"--write-out '{code}' {url}",
            ),
            ("check.sh", f"{curl} -o /dev/null '{url}/{{a,b}}'"),
            ("check.sh", f"{curl} -o /dev/null '{url}?q=*'"),
            (
                "check.sh",
                f"status=$({curl} -fsS -o /dev/null "
                f"-w '{code} %{{time_total}} %{{size_download}} %%' {url})",
            ),
            ("check.sh", f"{wget} -q --spider -T 2 {url}"),
            ("check.sh", f"{wget} --quiet --spider --timeout=2 {url}"),
            (
                "check.sh",
                f"{curl} -o /dev/null {url} && {curl} -I -o /dev/null {url}",
            ),
            ("check.sh", f"{wget} -q -O/dev/null {url} 2>/dev/null"),
            ("check.sh", f"{wget} -qq --output-document=/dev/null {url}"),
            (
                "guide.md",
                f"{fence}sh\n{curl} --head -o /dev/null {url}\n{fence}\n",
            ),
            (
                "probe.py",
                f'run(["{curl}", "-sI", "-o", "/dev/null", "{url}"])',
            ),
            (
                "probe.py",
                f'run(args=["{curl}", "-o", "/dev/null", "-w", "{code}", '
                f'"{url}"])',
            ),
            *(
                ("check.sh", f"{tool} {flag}")
                for tool in (curl, wget)
                for flag in ("--help", "--version")
            ),
        )
        for path, probe in probes:
            with self.subTest(probe=probe):
                self.assertEqual(list(install_policy.scan(path, probe)), [])

    def test_custom_method_is_a_download_in_each_command_context(self):
        tool = "curl"
        url = "https://example.test/healthz"
        fence = chr(96) * 3
        for option in ("-X HEAD", "-XHEAD", "--request HEAD", "-X=HEAD"):
            command = f"{tool} {option} {url}"
            cases = (
                ("check.sh", f"{command} | cat"),
                ("check.sh", f"reply=$({command})"),
                ("check.sh", f"cat <({command})"),
                ("check.sh", f"reply=$({tool} \\\n  {option} {url})"),
                ("Dockerfile", f"RUN {command} | cat"),
                ("Dockerfile", f"RUN <<'EOF'\n{command} | cat\nEOF"),
                ("Dockerfile", f"RUN {json.dumps(command.split())}"),
                ("guide.md", f"{fence}sh\n{command} | cat\n{fence}"),
                ("guide.md", f"{fence}bash\n{command} | cat\n{fence}"),
                (
                    ".github/workflows/check.yml",
                    "jobs:\n  check:\n    steps:\n      - run: |\n"
                    f"          reply=$({command})\n",
                ),
                ("check.py", f"run({command.split()!r}, capture_output=True)"),
                ("check.py", f"run({f'reply=$({command})'!r}, shell=True)"),
            )
            for path, source in cases:
                with self.subTest(path=path, source=source):
                    self.assertTrue(list(install_policy.scan(path, source)))

    def test_probes_require_literal_arguments_and_safe_output(self):
        curl, wget = "curl", "wget"
        url = "https://example.test/healthz"
        discard = f"{curl} -o /dev/null"
        args = discard.split() + [url]
        cases = (
            ("check.sh", f"{curl} -o=/dev/null {url}"),
            ("check.sh", f"{wget} -q -O=/dev/null {url}"),
            *(
                ("check.sh", f"{discard} --globoff {url}/{pattern}")
                for pattern in ("{a,b}", "]", "[ab]", "*", "?")
            ),
            ("check.sh", f"echo {url} | xargs {discard} {url}"),
            ("check.sh", f"find . -exec {wget} -q -O /dev/null {{}} +"),
            ("check.sh", f"{discard} {url} | bash"),
            ("check.sh", f'eval "$({discard} {url})"'),
            ("check.sh", f"source <({discard} {url})"),
            ("check.sh", f"{discard} https://example.test/${{target}}"),
            ("check.py", f"run({['xargs', *args]!r})"),
            ("check.py", f"run({f'{discard} {url}'!r} + extra)"),
            ("check.sh", f"{wget}"),
            ("check.sh", f"{wget} -q -O /dev/null"),
            ("check.sh", f"cat <({curl} -I {url})"),
            ("check.sh", f"{discard} -D - {url} | bash"),
            ("check.sh", f"{discard} --config - {url}"),
            *(
                ("check.sh", f'eval "$({discard} -w {field!r} {url})"')
                for field in (
                    "%header{x-example}",
                    "%{redirect_url}",
                    "%{header_json}",
                )
            ),
            ("check.py", f"run({args!r} + extra)"),
            ("check.py", f"run({args!r} + [{url!r}])"),
            ("check.py", f"run([{', '.join(map(repr, args[:-1]))}, *extra])"),
            ("check.py", f"run({tuple(args)!r})"),
            ("check.py", f"run({args!r} + [target])"),
            (
                "deploy/chart/templates/check.yaml",
                '{{- $probe := (list "'
                + wget
                + '" "-q" "-O" "/dev/null") }}\n'
                + '{{- $_ := set $contract "exec" (concat $probe '
                + f'(list "{url}")) '
                + "}}",
            ),
        )
        for path, source in cases:
            with self.subTest(path=path, source=source):
                self.assertTrue(list(install_policy.scan(path, source)))

    def test_response_bodies_are_install_sites(self):
        tool = "curl"
        url = "https://example.test/healthz"
        command = f"{tool} -fsS {url}"
        cases = [
            ("check.sh", f"page=$({command})"),
            ("check.sh", command),
            ("check.sh", f"{command} --dump-header -"),
            ("check.sh", f"{command} -D - --output -"),
            ("check.sh", f"{command} -w '%{{http_code}}'"),
            ("check.sh", f"{command} -o /dev/null {url}"),
            ("check.sh", f'{command} -H "-o /dev/null"'),
            ("check.sh", f"{command} --head -X GET"),
            ("probe.py", f'run(["{tool}", "-fsS", "{url}"], check=True)'),
        ]
        cases.extend(
            ("guide.md", f"{fence}sh\n{command}\n{fence}{suffix}\n")
            for fence, suffix in (("\x60" * 3, "\x60"), ("~~~", ""))
        )
        for path, source in cases:
            with self.subTest(path=path, source=source):
                self.assertEqual(
                    len(list(install_policy.scan(path, source))), 1
                )
        self.assertEqual(
            list(install_policy.scan("scripts/ci/install-common.sh", command)),
            [],
        )

    def test_stored_commands_are_install_sites(self):
        tool = "curl"
        url = "https://example.test/check"
        args = [tool, "-o", "/dev/null", url]
        command = " ".join(args)
        cases = (
            ("check.py", f"probe = {args!r}\nprobe += extra\nrun(probe)"),
            (
                "check.py",
                f"probe = {args!r}\nprobe.append(target)\nrun(probe)",
            ),
            ("check.py", f"probe = {args!r}\nrun([*probe, *extra])"),
            ("check.py", f"probe: str = {command!r}\nrun(probe + extra)"),
            ("check.sh", f'probe=({command})\n"${{probe[@]}}" "$target"'),
            ("check.sh", f'probe=(\n  {command}\n)\n"${{probe[@]}}"'),
            ("check.sh", f"local -a probe=({command}); {command}"),
            ("check.sh", f"probe+=({tool!r})"),
            ("check.sh", f"probe=(\n  {command}"),
            (
                "Dockerfile",
                f"RUN <<'SH'\nprobe=(\n  {command}\n)\nSH\nRUN {command}",
            ),
        )
        for path, source in cases:
            with self.subTest(path=path, source=source):
                ((site, _),) = install_policy.scan(path, source)
                self.assertEqual(site.command, tool)

    def test_wget_requires_discarding_both_the_body_and_log(self):
        tool = "wget"
        url = "https://example.test/check"
        cases = (
            (f"--spider {url}", True),
            (f"-O /dev/null {url}", True),
            (f"-O /dev/null {url} 2>&1", True),
            (f"-o /dev/null {url}", True),
            (f"--spider -o/dev/null {url}", False),
            (f"-O /dev/null --output-file=/dev/null {url}", False),
            (f"-O /dev/null -a /dev/null {url}", False),
            (f"--spider --append-output=/dev/null {url}", False),
            (f"-q -O /dev/null -o log {url}", True),
        )
        for opts, is_site in cases:
            with self.subTest(opts=opts):
                sites = list(install_policy.scan("check.sh", f"{tool} {opts}"))
                self.assertEqual(bool(sites), is_site)

    def test_antibot_compose_healthcheck_is_a_probe(self):
        path = "tests/support/public_entry_antibot.py"
        source = (Path(__file__).resolve().parents[3] / path).read_text()
        self.assertEqual(list(install_policy.scan(path, source)), [])
        with_body = source.replace('"/dev/null",', '"-",')
        self.assertTrue(list(install_policy.scan(path, with_body)))

    def test_native_gateway_probe_discards_the_body(self):
        path = "tests/integration/public_entry/preflight.py"
        source = (Path(__file__).resolve().parents[3] / path).read_text()
        self.assertEqual(list(install_policy.scan(path, source)), [])
        with_body = source.replace('"/dev/null",', '"-",')
        self.assertTrue(list(install_policy.scan(path, with_body)))

    def test_only_the_registered_document_fetch_is_data(self):
        path = "search/operations/documents/source.py"
        source = (Path(__file__).resolve().parents[3] / path).read_text()
        self.assertEqual(list(install_policy.scan(path, source)), [])
        self.assertTrue(list(install_policy.scan("other.py", source)))

        start = source.index("    status, raw = _run(")
        end = source.index("    if status == 63:", start)
        call = source[start:end]
        unbounded = source
        for flag, value in (
            ("--connect-timeout", '"5"'),
            ("--max-time", "str(DEADLINE_SECONDS)"),
            ("--max-filesize", "str(MAX_FILE_BYTES)"),
        ):
            unbounded = unbounded.replace(
                f'            "{flag}",\n            {value},\n', ""
            )
        alterations = (
            source.replace('            "--fail",\n', ""),
            unbounded,
            source.replace(
                '            "--include",',
                '            "--output", "/usr/local/bin/x",',
            ),
            source.replace("            stdin=subprocess.DEVNULL,", ""),
            source.replace(call, call * 2),
        )
        for number, changed in enumerate(alterations):
            with self.subTest(alteration=number):
                self.assertTrue(list(install_policy.scan(path, changed)))
        tool = "curl"
        unrelated_call = f'run(["{tool}", "--fail", "https://example.test"])'
        self.assertTrue(list(install_policy.scan(path, unrelated_call)))

    def test_operator_json_reads_require_a_bounded_terminal_filter(self):
        tool = "curl"
        fence = chr(96) * 3
        command = (
            f"{tool} --disable --fail --silent --show-error --max-time 10 "
            "--max-filesize 1048576 --noproxy '*' --proto '=https' "
            '--cacert "$ca" --netrc-file "$netrc" --url "$url"'
        )
        read = command + " | jq -e '.ready == true' >/dev/null"

        def scan(line):
            return list(
                install_policy.scan("guide.md", f"{fence}sh\n{line}\n{fence}")
            )

        self.assertEqual(scan(read), [])
        self.assertTrue(list(install_policy.scan("operator.sh", read)))
        for changed in (
            f"{command} | sh",
            read.replace("--fail ", ""),
            read.replace("--max-time 10 --max-filesize 1048576 ", ""),
            read.replace('--netrc-file "$netrc"', '--config "$netrc"'),
            read.replace('--url "$url"', '-o /usr/local/bin/x --url "$url"'),
            read.removesuffix(" >/dev/null"),
            read.removesuffix(" >/dev/null") + " | python3",
        ):
            with self.subTest(changed=changed):
                self.assertTrue(scan(changed))

    def test_operator_json_read_accepts_a_stdin_netrc(self):
        tool = "curl"
        fence = chr(96) * 3
        credentials = (
            r"printf 'machine %s login admin password %s\n'"
            ' "$host" "$password" | \\\n'
        )
        read = (
            f"{tool} --disable --fail --silent --show-error --max-time 10 "
            "--max-filesize 1048576 --noproxy '*' --proto '=https' \\\n"
            '--cacert "$ca" --netrc-file /dev/stdin \\\n'
            '--connect-to "$address" --url "$url" '
            "| jq -e '.ready == true' >/dev/null"
        )

        def scan(line):
            return list(
                install_policy.scan("guide.md", f"{fence}sh\n{line}\n{fence}")
            )

        self.assertEqual(scan(credentials + read), [])
        config_read = read.replace("--netrc-file /dev/stdin", "--config -")
        for changed in (
            read,
            credentials + config_read,
            credentials + read.replace("/dev/stdin", '"$netrc"'),
        ):
            with self.subTest(changed=changed):
                self.assertTrue(scan(changed))

    def test_downloads_and_shell_uses_are_install_sites(self):
        curl = "curl"
        wget = "wget"
        fence = chr(96) * 3
        url = "https://example.test/payload"
        get = f"{curl} -fsSL {url}"
        shell = (
            *(f'sh -c "$({get})"', f"bash <({get})", f"source <({get})"),
            *(f'eval "$({curl} {url})"', f'python -c "$({get})"'),
            *(f's=$({curl} {url}); bash -c "$s"', f"{get} | sh"),
            *(f"{curl} $(cat u) | bash", f"{curl} $(cat u) -o artifact"),
            *(f'{curl} -fsS "$(cat u)"', f"{curl} $options {url}"),
            *(f"{curl} -sRo artifact {url}", f"{curl} -Lio artifact {url}"),
            *(f"{curl} -4o artifact {url}", f"{curl} -fsSLRO {url}"),
            *(f"{curl} -ZO {url}", f"{curl} -K config {url}"),
            *(f"{curl} --config config {url}", f"# a | b |\n{get} | sh"),
            *(f"# note \\\n{get} | sh", f"{{ {curl} {url}; }} > artifact"),
            *(f"({curl} {url}) > artifact", f"> artifact {curl} {url}"),
            *(f"{curl} --remote-name {url}", f"{curl} {url} >> artifact"),
            *(f"{curl} {url} &> artifact", f"{curl} -o - {url}"),
            *(f"{curl} --trace-ascii dump {url}", f"{curl} --remote-na {url}"),
            *(f"{curl} --outp artifact {url}", f"{curl} {url}>artifact"),
            *(f"{get}|grep -v skip | env bash", f"{curl} -sSLoartifact {url}"),
            *(f"{curl} --output=artifact {url}", f"{curl} -fsSLOJ {url}"),
            *(f"{curl} --dump-header h {url}", f"{curl} {url} | jq . >out"),
            *(f"{curl} {url} | grep -q OK", f"{curl} --max-filesize 9 {url}"),
            *(f"{curl} -w '%output{{x}}' {url}", f"{curl} -H @headers {url}"),
            *(f"{curl} -X POST {url}", f"{curl} -fsS -- {url}"),
            *(f'p=$({curl} {url}) && sh -c "$p"', f"export p=$({curl} {url})"),
            *(f"{wget} {url}", f"{wget} -O- {url}", f"{wget} -O- {url}|sh"),
            *(f"{wget} -qO- {url} | grep -q OK", f"{wget} -Oartifact {url}"),
            f"{wget} --output-document=artifact {url}",
        )
        python = (
            *(", stdout=fh", ", capture_output=True", ", **options"),
            ", -1, None, None, fh",
        )
        cases = (
            *(("fetch.sh", source) for source in shell),
            ("x.yml", f"jobs: {{a: {{steps: [{{run: 'bash <({get})'}}]}}}}"),
            ("Dockerfile", f'RUN bash -c "$({get})"'),
            ("guide.md", f'{fence}sh\nsh -c "$({get})"\n{fence}\n'),
            *(
                ("x.py", f'run(["{curl}", "-fsS", "{url}"]{p})')
                for p in python
            ),
            ("x.py", f'check_output(["{curl}", "-fsS", "{url}"])'),
            ("x.py", f'command = ["{curl}", "-fsS", "{url}"]'),
            ("x.py", f'run(["{curl}", "-fsS", url])'),
        )
        for path, source in cases:
            with self.subTest(source=source):
                self.assertTrue(list(install_policy.scan(path, source)))

    def test_write_options_cannot_join_the_probe_allowlist(self):
        url = "https://example.test/x"
        writes = {
            "curl": "-o -O -D -K -J -c --output --output-dir --remote-name "
            "--remote-name-all --remote-header-name --dump-header --config "
            "--trace --trace-ascii --cookie-jar --etag-save --stderr",
            "wget": "-O -o -a -P -r -m -K -x -e --output-document --mirror "
            "--output-file --append-output --directory-prefix --recursive "
            "--execute --config",
        }
        for tool, options in writes.items():
            base = f"{tool} -s" if tool == "curl" else f"{tool} --spider -q"
            for option in options.split():
                forms = [f"{tool} {option}", f"{base} {option}"]
                if option.startswith("--"):
                    forms.append(f"{base} {option}=artifact")
                else:
                    forms.append(f"{base}{option[1]}")
                for form in forms:
                    command = f"{form} artifact {url}"
                    with self.subTest(command=command):
                        self.assertTrue(
                            list(install_policy.scan("probe.sh", command))
                        )

    def test_prune_preserves_phases_and_refuses_new_sites(self):
        npm = "npm"
        (existing,) = install_policy.scan("Dockerfile", f"RUN {npm} ci")
        (added,) = install_policy.scan("new.sh", f"{npm} ci")
        site, _ = existing
        with TemporaryDirectory() as temporary:
            repo = Path(temporary)
            baseline = repo / install_policy.BASELINE
            baseline.parent.mkdir(parents=True)
            row = [*site, 2, 4]
            version = install_policy.BASELINE_VERSION
            source = json.dumps({"version": version, "sites": [row]})
            baseline.write_text(source)
            with patch.object(
                install_policy, "inventory", return_value=[existing, added]
            ):
                self.assertTrue(install_policy.prune(repo))
            self.assertEqual(baseline.read_text(), source)
            with patch.object(
                install_policy, "inventory", return_value=[existing]
            ):
                self.assertEqual(install_policy.prune(repo), [])
            self.assertEqual(
                json.loads(baseline.read_text()),
                {"version": version, "sites": [[*site, 1, 4]]},
            )
            with patch.object(install_policy, "inventory", return_value=[]):
                self.assertEqual(install_policy.prune(repo), [])
            self.assertEqual(
                json.loads(baseline.read_text()),
                {"version": version, "sites": []},
            )

    def test_legacy_baseline_requires_migration(self):
        with self.assertRaisesRegex(ValueError, "unsupported policy version"):
            install_policy.baseline_document("[]")

    def test_new_policy_adopts_only_exact_inherited_sites(self):
        tool = "curl"
        path = "check.sh"
        base_source = f"{tool} https://example.test/one"
        (inherited,) = install_policy.scan(path, base_source)
        (changed,) = install_policy.scan(
            path, f"{tool} https://example.test/two"
        )
        listed = Counter({inherited[0]: 1, changed[0]: 1})
        new_baseline = json.dumps(
            {"version": install_policy.BASELINE_VERSION, "sites": []}
        )
        prefix = ["base\n", "baseline", "[]", path, base_source]
        for responses, expected in (
            (prefix, Counter({inherited[0]: 1})),
            (["base\n", "baseline", new_baseline], Counter()),
        ):
            with (
                self.subTest(expected=expected),
                patch.object(install_policy, "git", side_effect=responses),
            ):
                self.assertEqual(
                    install_policy.inherited(Path(), "main", listed),
                    expected,
                )

    def test_runtime_inputs_need_the_manifest_step(self):
        manifest_step = {"id": "ci-tools", "run": tool_policy.VERSION_STEP}
        for tool in ("node", "python"):
            key = f"{tool}-version"
            literal = {"with": {key: "99.8.6"}}
            self.assertTrue(
                list(tool_policy.workflow_runtime_errors([literal]))
            )
            expression = {
                "with": {key: f"${{{{ steps.ci-tools.outputs.{tool} }}}}"}
            }
            self.assertTrue(
                list(tool_policy.workflow_runtime_errors([expression]))
            )
            self.assertFalse(
                list(
                    tool_policy.workflow_runtime_errors(
                        [manifest_step, expression]
                    )
                )
            )

    def test_docker_base_runtime_must_match_manifest(self):
        for tool in ("node", "python"):
            pins = {f"{tool}_version": "99.8.7"}
            with self.subTest(tool=tool):
                self.assertTrue(
                    list(
                        tool_policy.runtime_errors(f"FROM {tool}:99.8.6", pins)
                    )
                )
                self.assertFalse(
                    list(
                        tool_policy.runtime_errors(
                            f"FROM {tool}:99.8.7-slim", pins
                        )
                    )
                )


class PinLiteralTests(unittest.TestCase):
    def test_version_literals_fail_outside_owners(self):
        pip = "pip"
        uv = "uv"
        npm = "npm"
        npx = "npx"
        apt = "apt-get"
        apk = "apk"
        curl = "curl"
        helm = "helm"
        version = "99.8.7"
        release = (
            f"https://github.com/example/tool/releases/download/v{version}"
        )
        cases = (
            (
                "install.py",
                f'args = ["{uv}", "tool", "install", "foo=={version}"]',
                "python",
            ),
            ("requirements-ci.txt", f"fixture[cli]=={version}", "python"),
            (
                ".github/workflows/example.yml",
                "jobs:\n  job:\n    steps:\n"
                f"      - run: {pip} install foo=={version}\n",
                "python",
            ),
            (
                "Makefile",
                f"setup:\n\t@{npm} exec --package=@fixture/tool@^{version}",
                "npm",
            ),
            (
                "web/package.json",
                f'{{"scripts": {{"fixture": "{npx} tool@{version}"}}}}',
                "npm",
            ),
            (
                "new/package.json",
                f'{{"devDependencies": {{"fixture": "{version}"}}}}',
                "npm",
            ),
            ("setup.sh", f"{npx} fixture@{version} --help", "npm"),
            (
                "Dockerfile.fixture",
                f'RUN ["{apk}", "add", "fixture>={version}-r1"]',
                "os",
            ),
            (
                "Dockerfile",
                f"RUN {apt} install -y \\\n  fixture=1:{version}-1",
                "os",
            ),
            ("setup.sh", f"{curl} {release}/tool.tar.gz", "tool"),
            (
                "chart.sh",
                f"{helm} pull example/fixture --version={version}",
                "helm",
            ),
        )
        for path, source, expected in cases:
            with self.subTest(path=path, source=source):
                (site,) = [
                    ((path, kind, literal), line)
                    for kind, literal, line in pin_policy.scan(path, source)
                    if kind == expected
                ]
                (error,) = pin_policy.ratchet([site], Counter(), Counter())
                self.assertIn(f"{expected} literal", error)
                self.assertIn(pin_policy.OWNERS[expected], error)

    def test_owner_files_and_owner_references_pass(self):
        npm = "npm"
        asset = "https://github.com/example/tool/releases/"
        tarball = f"{asset}download/v98.7.6/tool.tgz"
        examples = {
            "scripts/ci/tools.env": "helm_version=98.7.6\n",
            "web/package-lock.json": f'{{"resolved": "{tarball}"}}',
            "web/package.json": f'{{"dependencies": {{"tool": "{tarball}"}}}}',
            "scripts/ci/jscpd/package.json": (
                '{"devDependencies": {"example": "98.7.6"}}'
            ),
            "deploy/chart/Chart.yaml": "version: 98.7.6",
            "setup.sh": (
                f'{npm} ci && helm pull repo/chart --version "$chart_version"'
            ),
        }
        for path, source in examples.items():
            with self.subTest(path=path):
                self.assertEqual(list(pin_policy.scan(path, source)), [])

    def test_pyproject_pin_requires_the_dependency_project(self):
        project = {"project": {"dependencies": ["fixture==98.7.6"]}}
        owner = tool_policy.PYTHON_PROJECT
        self.assertEqual(
            list(tool_policy.project_location_errors(owner, project)), []
        )
        (error,) = tool_policy.project_location_errors(
            Path("pyproject.toml"), project
        )
        self.assertIn(f"fixture package pin belongs in {owner}", error)

    def test_os_exception_matches_exact_path_version_and_count(self):
        path = "deploy/docker/fixture/Dockerfile"
        key = (path, "os", "fixture=99.8.7")
        listed = Counter({key: 1})
        site = (key, 1)
        self.assertEqual(list(pin_policy.ratchet([site], listed, listed)), [])
        for changed in (
            ("other/Dockerfile", "os", key[2]),
            (path, "os", "fixture=99.8.8"),
            key,
        ):
            with self.subTest(changed=changed):
                (error,) = pin_policy.ratchet(
                    [site, (changed, 2)], listed, listed
                )
                self.assertIn("belongs in", error)

        self.assertIn(
            "remove stale", next(pin_policy.ratchet([], listed, listed))
        )
        self.assertIn(
            "grew shrink-only",
            next(pin_policy.ratchet([site], listed, Counter())),
        )
