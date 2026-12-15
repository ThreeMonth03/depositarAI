from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SearchImageHardeningTests(unittest.TestCase):
    def test_derivative_build_contexts_use_exact_allowlists(self) -> None:
        expected = {
            "deploy/docker/opensearch/.dockerignore": {
                "**",
                "!Dockerfile",
                "!opensearch_healthcheck.py",
            },
            "deploy/docker/web-nginx/Dockerfile.dockerignore": {
                "**",
                "!web/",
                "!web/package.json",
                "!web/package-lock.json",
                "!web/index.html",
                "!web/tsconfig.json",
                "!web/vite.config.ts",
                "!web/public/",
                "!web/public/robots.txt",
                "!web/public/404.html",
                "!web/public/social-preview.png",
                "!web/public/.well-known/",
                "!web/public/.well-known/security.txt",
                "!web/src/",
                "!web/src/*.ts",
                "!web/src/*.tsx",
                "!web/src/*.css",
                "!web/src/search/",
                "!web/src/search/session.ts",
                "!web/src/search/export.ts",
                "!web/src/search/public-fields.json",
                "!web/src/search/summary.ts",
                "!web/src/search/verification.ts",
                "!web/src/privacy/",
                "!web/src/privacy/page.tsx",
                "!web/src/privacy/policy.ts",
                "!web/src/privacy/observability.json",
                "!web/src/assets/",
                "!web/src/assets/search-symbol.svg",
                "!web/src/assets/search-logo.svg",
                "!web/src/assets/basemap.json.gz",
                "!web/src/assets/map-areas.json",
                "!deploy/",
                "!deploy/config/",
                "!deploy/config/web-nginx/",
                "!deploy/config/web-nginx/nginx.conf",
                "!deploy/config/web-nginx/http.conf",
                "!deploy/config/web-nginx/website.conf",
                "!deploy/config/web-nginx/website-server.conf",
                "!deploy/config/web-nginx/website-private.conf",
                "!deploy/config/web-nginx/website-static.conf",
                "!deploy/config/web-nginx/public-website.conf",
                "!deploy/config/web-nginx/intranet-allow.conf",
            },
        }
        for relative, allowed in expected.items():
            with self.subTest(relative=relative):
                lines = set(
                    line
                    for line in (ROOT / relative)
                    .read_text(encoding="utf-8")
                    .splitlines()
                    if line.strip() and not line.startswith("#")
                )
                directory_resets = {
                    pattern[1:] + "**"
                    for pattern in allowed
                    if pattern.startswith("!") and pattern.endswith("/")
                }
                self.assertEqual(allowed | directory_resets, lines)

    def test_nginx_discovery_files_use_exact_static_locations(self) -> None:
        config = ROOT / "deploy/config/web-nginx"
        locations = (config / "website-static.conf").read_text()
        audit = (config / "http.conf").read_text()
        for path in ("/robots.txt", "/.well-known/security.txt"):
            with self.subTest(path=path):
                block = locations.split(f"location = {path} {{", 1)[1]
                block = block.split("\n}", 1)[0]
                self.assertIn("^(GET|HEAD)$", block)
                self.assertIn("default_type text/plain;", block)
                self.assertIn("charset utf-8;", block)
                self.assertIn("try_files $uri =404;", block)
                self.assertIn(f"    {path} static;", audit)
                self.assertTrue((ROOT / "web/public" / path[1:]).is_file())

    def test_opensearch_keystore_is_baked_for_read_only_runtime(self) -> None:
        dockerfile = (ROOT / "deploy/docker/opensearch/Dockerfile").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "/usr/share/opensearch/bin/opensearch-keystore create", dockerfile
        )
        self.assertIn(
            "test -s /usr/share/opensearch/config/opensearch.keystore",
            dockerfile,
        )
        self.assertIn(
            "chmod 0444 /usr/share/opensearch/config/opensearch.keystore",
            dockerfile,
        )
        self.assertIn("USER 1000:1000", dockerfile)

    def test_opensearch_public_hasher_supports_arbitrary_non_root_operator(
        self,
    ) -> None:
        dockerfile = (ROOT / "deploy/docker/opensearch/Dockerfile").read_text(
            encoding="utf-8"
        )
        self.assertIn("chmod 0755 /usr/share/opensearch ", dockerfile)
        self.assertIn(
            "chmod 0755 /usr/share/opensearch/plugins/opensearch-sec"
            "urity/tools/hash.sh",
            dockerfile,
        )
        self.assertNotIn(
            "chmod -R a+rX /usr/share/opensearch/plugins", dockerfile
        )
        self.assertNotIn("chmod 0777", dockerfile)
        self.assertTrue(dockerfile.rstrip().endswith("USER 1000:1000"))


if __name__ == "__main__":
    unittest.main()
