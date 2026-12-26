"""Choose where the website keeps its searches."""

from depositarai.secrets import read_secret

from .sessions import Sessions
from .settings import WebSettings
from .trace import allowance_key


def session_store(settings: WebSettings):
    host = settings.session_redis_host
    password = settings.session_redis_password_file
    if host is None and password is None:
        return Sessions()
    if not host or password is None:
        raise ValueError("invalid private session store configuration")
    from .redis_sessions import RedisSessions

    return RedisSessions(
        host,
        read_secret(password),
        trace_allowance_key=allowance_key(settings.notice_root),
    )


def capture_store(settings: WebSettings, sessions: Sessions):
    # Trace withdrawal fences an in-process writer. Ordinary sessions keep
    # their configured backend and its admission rules.
    if settings.trace_root is not None and (
        settings.session_redis_host is not None
        or sessions.has_persistent_trace_allowances
    ):
        return Sessions(capacity=settings.trace_limits.max_sessions)
    return sessions
