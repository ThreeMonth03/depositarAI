"""Settings of the website server and its search trace."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

from depositarai.api.conversation.wire.agent_settings import (
    ExtensionSettings,
    read_settings,
)
from depositarai.environment import number, trace_ttl_seconds
from depositarai.trace.limits import TraceLimits

from .origin import validate_origin
from .site_notice import MOUNT
from .visitor_data import (
    Operator,
    RecordSettings,
    read_features,
    read_operator,
    read_services,
)

REPOSITORY = "https://github.com/ThreeMonth03/depositarAI"


@dataclass(frozen=True)
class WebSettings:
    origin: str
    upstream: str
    key_file: Path
    revision: str = "development"
    edge_secret_file: Path | None = None
    upstream_ca_file: Path | None = None
    trace_root: Path | None = None
    trace_limits: TraceLimits = field(default_factory=TraceLimits)
    session_redis_host: str | None = None
    session_redis_password_file: Path | None = None
    public_origin: str | None = None
    notice_root: Path = MOUNT
    projected_notice_root: Path | None = None
    summary_mode_file: Path | None = None
    operator: Operator | None = None
    records: RecordSettings = field(default_factory=RecordSettings)
    services: dict[str, dict[str, str | None]] = field(default_factory=dict)
    extensions: ExtensionSettings = field(default_factory=ExtensionSettings)
    features: dict[str, dict[str, bool]] = field(default_factory=dict)
    source_code: str | None = None

    @property
    def source_address(self):
        """Where visitors find the code that runs here.

        The licence asks a site for that, if it changes the code.
        """
        if self.source_code:
            return self.source_code
        if self.revision == "development":
            return REPOSITORY
        return f"{REPOSITORY}/tree/{self.revision}"

    @property
    def literal_search(self):
        return self.features.get("features", {}).get("literal_search", False)

    def summary_on_request(self):
        """Read the live switch for each turn and each summary request."""
        if self.summary_mode_file is None:
            return False
        try:
            return self.summary_mode_file.read_bytes() != b"automatic"
        except FileNotFoundError:
            return False  # Older ConfigMaps have no summary key.
        except OSError:
            return True

    @property
    def data_users(self):
        """Say who gets data outside, for the models and for each agent."""
        model = self.services.get("ai_services", {}).get("answer")
        return {**self.services, **self.extensions.data_users(model)}

    def __post_init__(self):
        validate_origin(self.origin, "WEB_ORIGIN")
        self._validate_public_origin()
        if self.trace_root is not None and (
            not self.trace_root.is_absolute()
            or ".." in self.trace_root.parts
            or self.trace_root == Path("/")
        ):
            raise ValueError(
                "WEB_SHARED_SEARCHES_ROOT: expected an absolute path "
                "without .."
            )
        scheme, _, peer = self.upstream.partition("://")
        https = scheme.lower() == "https"
        if https:
            validate_origin("https://" + peer, "WEB_UPSTREAM")
        elif self.upstream != "http://conversation-api:8000":
            raise ValueError(
                "WEB_UPSTREAM: expected https, or the Service of the API"
            )
        if self.upstream_ca_file is not None and not (
            https and self.upstream_ca_file.is_absolute()
        ):
            raise ValueError(
                "WEB_UPSTREAM_CA_FILE: expected an absolute path, for https"
            )

    def _validate_public_origin(self):
        if self.public_origin is None:
            return
        name = "WEB_PUBLIC_ORIGIN"
        public = validate_origin(self.public_origin, name)
        if (
            public.scheme != "https"
            or self.edge_secret_file is None
            or not self.edge_secret_file.is_absolute()
            or urlsplit(self.origin).hostname != "127.0.0.1"
        ):
            raise ValueError(
                name + ": expected https, an absolute WEB_EDGE_SECRET_FILE "
                "and a WEB_ORIGIN on 127.0.0.1"
            )

    @classmethod
    def from_environment(cls):
        return cls(
            os.environ.get("WEB_ORIGIN", ""),
            os.environ.get("WEB_UPSTREAM", ""),
            Path("/run/secrets/api_key"),
            os.environ.get("SOURCE_REVISION", "development"),
            # An empty name is a mistake that must not switch the check off.
            edge_secret_file=(
                Path(os.environ["WEB_EDGE_SECRET_FILE"])
                if "WEB_EDGE_SECRET_FILE" in os.environ
                else None
            ),
            upstream_ca_file=_path("WEB_UPSTREAM_CA_FILE"),
            trace_root=_path("WEB_SHARED_SEARCHES_ROOT"),
            trace_limits=trace_limits(os.environ),
            session_redis_host=os.environ.get("WEB_SESSION_REDIS_HOST"),
            session_redis_password_file=_path(
                "WEB_SESSION_REDIS_PASSWORD_FILE"
            ),
            public_origin=os.environ.get("WEB_PUBLIC_ORIGIN"),
            projected_notice_root=_path("WEB_PROJECTED_NOTICE_ROOT"),
            summary_mode_file=_path("WEB_SUMMARY_MODE_FILE"),
            operator=read_operator(os.environ),
            records=RecordSettings.from_environment(os.environ),
            services=read_services(os.environ),
            extensions=read_settings(os.environ.get("WEB_EXTENSIONS_FILE")),
            features=read_features(os.environ),
            source_code=os.environ.get("WEB_SOURCE_CODE"),
        )


def _path(name: str):
    return Path(value) if (value := os.environ.get(name)) else None


def trace_limits(environment: Mapping[str, str]):
    values = {
        "ttl_seconds": trace_ttl_seconds(environment, TraceLimits.ttl_seconds)
    }
    for item in fields(TraceLimits):
        if item.name == "ttl_seconds":
            continue
        raw = environment.get("WEB_TRACE_" + item.name.upper())
        if raw is not None:
            value = number(raw)
            # The digest of the limits tells 2 from 2.0.
            seconds = item.name == "shutdown_seconds" and type(value) is int
            values[item.name] = float(value) if seconds else value
    return TraceLimits(**values)
