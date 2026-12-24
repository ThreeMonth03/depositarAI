"""Pull the public-entry fixture images for one website CI job."""

import argparse
import sys

from depositarai.operations.image_recipes import (
    ANUBIS_IMAGE,
    APISIX_IMAGE,
    NGINX_BASE,
    REDIS_BASE,
)
from scripts.ci.images.registry import pull_images
from tests.support.public_entry_images import (
    OLD_ANUBIS_IMAGE,
    PROBE_IMAGE,
    office_vm_service,
)


def pull_job_images(job):
    images = (
        APISIX_IMAGE,
        REDIS_BASE,
        NGINX_BASE,
        ANUBIS_IMAGE,
        PROBE_IMAGE,
        office_vm_service()["image"],
    )
    if job == "private-website-oss-policy":
        images += (OLD_ANUBIS_IMAGE,)
    return pull_images(images)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "job", help="the name of the job in scripts/ci/jobs.toml"
    )
    sys.exit(pull_job_images(parser.parse_args().job))
