"""Pull the public-entry fixture images for the website CI suite."""

import os

from scripts.ci.registry import pull_images
from search.operations.deployment.public_entry.antibot import ANUBIS_IMAGE
from search.operations.deployment.public_entry.profile import (
    APISIX_IMAGE,
    REDIS_IMAGE,
)
from search.operations.deployment.session_store import (
    REDIS_IMAGE as SESSION_REDIS_IMAGE,
)
from search.operations.deployment.source_bundle import NGINX_BASE
from tests.support.public_entry_images import OLD_ANUBIS_IMAGE, PROBE_IMAGE


def pull_suite_images(suite):
    images = (
        APISIX_IMAGE,
        REDIS_IMAGE,
        SESSION_REDIS_IMAGE,
        NGINX_BASE,
        ANUBIS_IMAGE,
        PROBE_IMAGE,
    )
    if suite in {"all", "oss", "oss-policy", "oss-policy-anubis"}:
        images += (OLD_ANUBIS_IMAGE,)
    return pull_images(images)


if __name__ == "__main__":
    raise SystemExit(pull_suite_images(os.environ["DEPOSITAR_WEB_CI_SUITE"]))
