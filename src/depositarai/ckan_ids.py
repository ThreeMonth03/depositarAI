"""CKAN dataset and resource identifiers."""

import re

UUID_PATTERN = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
CKAN_UUID = re.compile(UUID_PATTERN)
DOI_TEXT = r"10\.[0-9]{4,9}/[A-Za-z0-9._/%~+;()-]+"
