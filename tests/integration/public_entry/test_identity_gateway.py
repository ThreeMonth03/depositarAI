"""Real cookie tampering and owner transitions never reuse an earlier
session.
"""

import json
import unittest

import pytest

from tests.integration.public_entry import test_runtime as runtime_fixture

pytestmark = [pytest.mark.web, pytest.mark.oss_gateway_b]


# Only synthetic credentials in the disposable probe container are accessed.
# Nothing returns raw cookie or bearer values to the host test process.
COOKIE_PROBE = (
    "\n"
    "from http.cookiejar import MozillaCookieJar\n"
    "from urllib.error import HTTPError\n"
    "from urllib.request import Request, build_opener, "
    "HTTPCookieProcessor, HTTPSHandler\n"
    "from pathlib import Path\n"
    "import json\n"
    "import shutil\n"
    "import ssl\n"
    "import sys\n"
    "account, operation, argument = sys.argv[1:]\n"
    "path = Path('/tmp/' + account + '.cookies')\n"
    "if operation in ('snapshot', 'restore'):\n"
    "    backup = Path('/tmp/' + account + '.cookie-backup-' + argument)\n"
    "    source, destination = (path, backup) if operation == "
    "'snapshot' else (backup, path)\n"
    "    shutil.copyfile(source, destination)\n"
    "    print(json.dumps({'changed': True}))\n"
    "    raise SystemExit\n"
    "jar = MozillaCookieJar(str(path))\n"
    "jar.load(ignore_discard=True, ignore_expires=True)\n"
    "if operation == 'expire':\n"
    "    cookie = next(cookie for cookie in jar if cookie.name == argument)\n"
    "    cookie.expires = 1\n"
    "    jar.save(ignore_discard=True, ignore_expires=True)\n"
    "    print(json.dumps({'changed': True}))\n"
    "    raise SystemExit\n"
    "if operation == 'tamper':\n"
    "    cookie = next(cookie for cookie in jar if cookie.name == "
    "argument)\n"
    "    offset = len(cookie.value) // 2\n"
    "    replacement = 'A' if cookie.value[offset] != 'A' else 'B'\n"
    "    cookie.value = cookie.value[:offset] + replacement + cookie."
    "value[offset + 1:]\n"
    "    jar.save(ignore_discard=True, ignore_expires=True)\n"
    "    print(json.dumps({'changed': True}))\n"
    "    raise SystemExit\n"
    "origin = 'https://public.test:9443'\n"
    "opener = build_opener(HTTPCookieProcessor(jar), "
    "HTTPSHandler(context=ssl.create_default_context(cafile='/fixture/tl"
    "s.crt')))\n"
    "if operation == 'delete':\n"
    "    saved = json.loads(Path('/tmp/' + account + '.session')."
    "read_text())\n"
    "    request = Request(origin + '/api/session', method='DELETE', "
    "headers={\n"
    "        'Origin': origin, 'Authorization': 'Bearer ' + "
    "saved['token']})\n"
    "else:\n"
    "    raise ValueError('unsupported isolated cookie operation')\n"
    "try:\n"
    "    response = opener.open(request, timeout=10)\n"
    "except HTTPError as error:\n"
    "    response = error\n"
    "response.read(128 * 1024)\n"
    "jar.save(ignore_discard=True, ignore_expires=True)\n"
    "print(json.dumps({'status': response.status}))\n"
)


class IdentityGatewayTests(runtime_fixture.PublicEntryRuntimeFixture):
    @classmethod
    def wait_ready(cls):
        try:
            return super().wait_ready()
        except AssertionError as error:
            logs = cls.compose(
                "logs",
                "--tail",
                "15",
                "public-entry",
                "public-web",
                "public-frontend",
                "tls-front",
            ).stdout[-4000:]
            for value in (letter * 64 for letter in "abcdef"):
                logs = logs.replace(value, "[fixture credential]")
            raise AssertionError(str(error) + "\n" + logs) from None

    def cookie(self, account, operation, argument="unused"):
        result = self.compose(
            "exec",
            "--no-TTY",
            "probe",
            "python",
            "-c",
            COOKIE_PROBE,
            account,
            operation,
            argument,
        )
        return json.loads(result.stdout)

    def test_tampered_guest_cookie_and_fresh_challenge_keep_session_ownership(
        self,
    ):
        account = "identity-transition"
        self.assertEqual(self.probe("verify", account)["status"], 200)
        original = self.probe("access", account)["value"]["principal"]
        self.assertEqual(original["kind"], "guest")
        self.assertEqual(self.probe("session", account)["status"], 200)
        self.cookie(account, "snapshot", "guest")
        self.cookie(account, "tamper", "__Host-depositar-guest")
        # A new challenge is needed to become another guest; the old
        # valid pass would recreate the original subject by design.
        self.assertEqual(
            self.probe("verify", account, {"renew": True})["status"], 200
        )
        replacement = self.probe("access", account)["value"]["principal"]
        self.assertEqual(replacement["kind"], "guest")
        self.assertNotEqual(replacement["id"], original["id"])
        denied = self.probe("turn", account, {"query": "氣候", "version": 0})
        self.assertEqual(denied["status"], 410, denied)
        self.assertEqual(self.cookie(account, "delete")["status"], 200)
        self.assertEqual(self.calls(), 0)

        # Wrong-owner cleanup did not remove the original guest's session.
        self.cookie(account, "restore", "guest")
        self.assertEqual(
            self.probe("turn", account, {"query": "氣候", "version": 0})[
                "status"
            ],
            200,
        )
        self.assertEqual(self.calls(), 1)


class GuestSessionManagementTests(
    runtime_fixture.PublicEntrySessionManagementTests
):
    """Exercise guest session management on the HTTPS fixture."""


if __name__ == "__main__":
    unittest.main()
