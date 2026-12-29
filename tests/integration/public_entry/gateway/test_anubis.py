"""Check Anubis passes, challenge renewal and saturation."""

import json
import shutil

import pytest

from depositarai.operations.image_recipes import ANUBIS_IMAGE
from tests.support.public_entry_images import (
    OLD_ANUBIS_IMAGE,
)

from .fixtures import AnubisRuntimeFixture

SHORT_LIFETIME_SECONDS = 8


@pytest.mark.docker(job="entry-policy")
class RealAnubisIdentityTests(AnubisRuntimeFixture):
    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        config = root / "public-entry/antibot-nginx.conf"
        config.write_text(
            config.read_text()
            .replace(
                "    limit_req_zone $server_name zone=entry_global",
                "    map $http_x_fixture_saturated $fixture_site_key {\n"
                '        default "";\n        1 site;\n    }\n'
                "    limit_req_zone $fixture_site_key "
                "zone=fixture_site:1m rate=1r/m;\n"
                "    limit_req_zone $server_name zone=entry_global",
            )
            .replace(
                "        limit_req zone=entry_global",
                "        limit_req zone=fixture_site;\n"
                "        limit_req zone=entry_global",
            )
        )

    def test_global_rate_saturation_does_not_block_visitors(self):
        result = self.compose(
            "exec", "-T", "probe", "python", "-B", "/probe.py", "saturation"
        )
        rejected = set(json.loads(result.stdout))
        lines = self.compose("logs", "--no-log-prefix", "public-edge")
        events = [
            json.loads(line)
            for line in lines.stdout.splitlines()
            if line.startswith("{")
        ]
        samples = [
            event
            for event in events
            if event.get("request_id") in rejected
            and event["event"] == "rate_limit"
        ]
        self.assertTrue(samples)
        for event in samples:
            self.assertEqual(event["blocked"], "0")
            self.assertGreater(event["sample_count"], 0)
            self.assertNotIn("client_ip", event)
        self.assertNotIn('"event":"abuse_block_started"', lines.stdout)
        if shutil.which("alloy") and shutil.which("loki"):
            from tests.integration.observability.abuse_fixture import (
                AbuseAlertFixture,
            )

            AbuseAlertFixture(self).check_shared_saturation(samples[0])

    def test_anubis_version_switch_keeps_pass_and_renews_challenge(self):
        def switch(image):
            self.composition["services"]["antibot"]["image"] = image
            self.write_compose()
            self.compose(
                "up", "--wait", "--pull", "never", "antibot", timeout=60
            )

        for previous, target in (
            (OLD_ANUBIS_IMAGE, ANUBIS_IMAGE),
            (ANUBIS_IMAGE, OLD_ANUBIS_IMAGE),
        ):
            with self.subTest(target=target.split("@")[0]):
                try:
                    switch(previous)
                    self.anubis_version_probe("prepare", previous)
                    switch(target)
                    self.anubis_version_probe("check", target)
                finally:
                    switch(ANUBIS_IMAGE)

    def anubis_version_probe(self, action, image):
        self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "version-transition",
            action,
            str(int(image == ANUBIS_IMAGE)),
        )

    def test_adaptive_tiers_and_pass_continuity(self):
        self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "adaptive-before-restart",
        )
        policy = self.profile.state_root / "public-entry/antibot-policy.yaml"
        original = policy.read_text()
        modified = json.loads(original)
        modified["thresholds"][0]["challenge"]["difficulty"] = 4
        try:
            policy.write_text(json.dumps(modified))
            self.compose("restart", "antibot", timeout=60)
            self.start_entry()
            self.compose(
                "exec",
                "-T",
                "probe",
                "python",
                "-B",
                "/probe.py",
                "adaptive-after-restart",
            )
        finally:
            policy.write_text(original)
            self.compose("restart", "antibot", timeout=60)
            self.start_entry()

    def test_real_pass_cookie_and_guest_binding(self):
        result = self.compose(
            "exec", "-T", "probe", "python", "-B", "/probe.py", "binding"
        )
        self.assertEqual(result.stdout.strip(), "cookie and binding passed")

        # Only the disposable Anubis lifetime changes. A real pass is first
        # accepted, then replayed after it expires during this same run.
        env = self.composition["services"]["antibot"]["environment"]
        env["COOKIE_EXPIRATION_TIME"] = f"{SHORT_LIFETIME_SECONDS}s"
        self.write_compose()
        self.compose("up", "--wait", "--pull", "never", "antibot", timeout=60)
        result = self.compose(
            "exec",
            "-T",
            "probe",
            "python",
            "-B",
            "/probe.py",
            "expiry",
            str(SHORT_LIFETIME_SECONDS),
        )
        self.assertEqual(result.stdout.strip(), "expiry passed")
