"""Compare the installed Django views with the audit and entry policies."""

from depositarai.api.conversation import app as api
from depositarai.api.shared.config import Settings
from depositarai.operations.deployment.gateway_config import (
    render_policy_routes,
)
from depositarai.operations.deployment.public_entry.policy import EntryQuotas
from depositarai.website_backend import app as website
from depositarai.website_backend.origin import (
    NATIVE_PUBLIC_PREFIX,
    OPERATOR_PREFIX,
)
from tests.support.dataset_fixtures import ConversationFixture
from tests.support.web_support import SETTINGS, FakeUpstream


def django_methods(boundary):
    methods = {}
    for pattern in boundary.app.urlconf.urlpatterns:
        view = pattern.callback
        path = "/" + str(pattern.pattern)
        if view is api.missing_endpoint:
            # The private catch-all only returns 404 for unknown paths.
            assert path == "/^"
            continue
        assert path not in methods
        if view is api.eligibility_metrics:
            # The metrics function checks GET itself, outside DRF.
            methods[path] = {"GET"}
            continue
        names = view.cls.http_method_names
        assert all(callable(getattr(view.cls, name)) for name in names)
        methods[path] = {name.upper() for name in names}
    return methods


def test_private_routes_are_classified_and_stay_private(tmp_path):
    settings = Settings(
        "a" * 40, "b" * 64, tmp_path, tmp_path / "key", True, 20
    )
    private = api.create_app(settings, ConversationFixture())
    methods = django_methods(private)
    assert methods["/v1/eligibility"] == {"POST"}
    assert methods.keys() == private.audit.routes.keys()
    assert "other" not in private.audit.routes.values()
    assert private.audit.routes["/v1/eligibility"] == "eligibility"

    # Only the website has a public listener. Its own health check
    # shares a name with the API's independent health check.
    assert methods.keys() & gateway_methods().keys() == {"/healthz"}


def gateway_methods():
    routes = render_policy_routes(
        EntryQuotas(),
        public_origin="https://example.test",
        trusted_networks=(),
        website="gateway.example.test",
        gateway_tls=True,
    )
    # nginx serves these files and pages, including the rewritten 404.
    static = {
        "/",
        "/help",
        "/privacy",
        "/assets/*",
        "/favicon.ico",
        "/opensearch.xml",
        "/robots.txt",
        "/.well-known/security.txt",
        "/social-preview.png",
        "/catalog.sqlite.gz",
        "/skills/ckan-catalog/SKILL.md",
        "/skills/ckan-catalog/catalog.py",
        "/*",
    }
    gateway = {}
    for route in routes:
        path = route["uri"]
        if path in static:
            continue
        names = gateway.setdefault(path, set())
        for method in route["methods"]:
            assert method not in names
            names.add(method)
    return gateway


def test_website_routes_and_gateway_methods():
    web = website.create_app(SETTINGS, FakeUpstream())
    methods = django_methods(web)
    assert methods == gateway_methods()
    audit = web.audit.routes
    assert "other" not in audit.values()
    # The boundary strips both prefixes before Django. Only the operator
    # can use the private aliases. The auth probe ends at the boundary.
    expected = {path: audit[path] for path in methods}
    for path in methods:
        expected[NATIVE_PUBLIC_PREFIX + path] = audit[path]
    for path in ("/api/session", "/api/turn", "/api/overview"):
        expected[OPERATOR_PREFIX + path] = audit[path]
    expected[NATIVE_PUBLIC_PREFIX + "/auth"] = "static"
    assert audit == expected
