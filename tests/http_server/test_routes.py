"""Check the Django routes, their policies and the two health probes."""

import asyncio
from unittest.mock import create_autospec, patch

import httpx

from depositarai.api.conversation import app as api
from depositarai.api.shared.admission import FairQueue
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
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.upstream import Upstream
from tests.support.dataset_fixtures import ConversationFixture
from tests.support.web_support import SETTINGS, FakeUpstream


def django_methods(boundary):
    methods = {}
    for pattern in boundary.app.urlconf.urlpatterns:
        view = pattern.callback
        if view is api.missing_endpoint:
            # The private catch-all only returns 404 for unknown paths.
            assert str(pattern.pattern) == "^"
            continue
        path = "/" + str(pattern.pattern).removeprefix("^")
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


async def _health(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://testserver"
    ) as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_api_health_needs_no_search_slot_or_backend(tmp_path):
    settings = Settings(
        "a" * 40, "b" * 64, tmp_path, tmp_path / "key", True, 20
    )
    backend = ConversationFixture()
    queue = FairQueue(1)
    app = api.create_app(settings, backend, queue)

    async def probe():
        async with queue.claim():
            with (
                patch.object(queue, "claim") as claim,
                patch.object(queue, "priority") as priority,
                patch.object(backend, "call") as call,
            ):
                await _health(app)
            claim.assert_not_called()
            priority.assert_not_called()
            call.assert_not_called()

    asyncio.run(probe())


def test_website_health_checks_sessions_without_calling_the_api():
    upstream = create_autospec(Upstream, instance=True)
    sessions = Sessions()
    app = website.create_app(SETTINGS, upstream, sessions)
    with patch.object(sessions, "check") as check:
        asyncio.run(_health(app))
    check.assert_awaited_once_with()
    assert upstream.mock_calls == []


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
        # A route of the website that ends with a slash is a folder, too.
        names = gateway.setdefault(path.removesuffix("*"), set())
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
