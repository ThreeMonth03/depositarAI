from __future__ import annotations

import unittest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


class SearchImageHardeningTests(unittest.TestCase):
    def test_public_route_conflict_needs_no_http_upgrade(self):
        config = ROOT / "deploy/config/web-nginx/public-website.conf"
        public = config.read_text()
        self.assertIn("404|409|426", public)
        self.assertIn(
            """return 409 '{"error":"""
            """{"code":"public_entry_contract_changed"}}';""",
            public,
        )

    def test_only_local_static_refusals_add_the_static_methods(self):
        config = ROOT / "deploy/config/web-nginx"
        http = (config / "http.conf").read_text()
        server = (config / "website-server.conf").read_text()
        self.assertIn('map "$status:$upstream_status" $static_allow', http)
        self.assertIn('405: "GET, HEAD";', http)
        self.assertIn("add_header Allow $static_allow always;", server)

    def test_opensearch_context_allows_only_its_healthcheck_and_recipe(self):
        path = ROOT / "deploy/docker/opensearch/.dockerignore"
        lines = {
            line
            for line in path.read_text().splitlines()
            if line and not line.startswith("#")
        }
        self.assertEqual(
            {"**", "!Dockerfile", "!opensearch_healthcheck.py"}, lines
        )

    def test_hidden_paths_win_over_the_api_prefix(self) -> None:
        config = ROOT / "deploy/config/web-nginx"
        static = (config / "website-static.conf").read_text()
        self.assertIn(r"location ~ (^|/)\. { return 404; }", static)
        for listener in ("website-private.conf", "public-website.conf"):
            routes = (config / listener).read_text()
            self.assertIn("include /etc/nginx/website-static.conf;", routes)
            self.assertIn("location /api/ {", routes)
            self.assertNotIn("location ^~ /api/", routes)

    def test_nginx_discovery_files_use_exact_static_locations(self) -> None:
        config = ROOT / "deploy/config/web-nginx"
        locations = (config / "website-static.conf").read_text()
        audit = (config / "audit-route.conf").read_text()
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
