"""Configure the stateless JSON HTTP applications."""

from threading import Lock

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

DEPOSITAR_HTTP = True
ROOT_URLCONF = "depositarai.http_server.application"
MIDDLEWARE = ["depositarai.http_server.application.ApplicationMiddleware"]
INSTALLED_APPS = []
ALLOWED_HOSTS = ["*"]
APPEND_SLASH = False
DEBUG = False
# The public and private ASGI boundaries handle unexpected HTTP errors.
DEBUG_PROPAGATE_EXCEPTIONS = True
USE_I18N = False
USE_TZ = True
FILE_UPLOAD_MAX_MEMORY_SIZE = 8192
DATA_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "UNAUTHENTICATED_USER": None,
}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "null": {"class": "logging.NullHandler"},
        "abuse": {
            "class": "depositarai.http_server.request_audit.AuditLogHandler"
        },
    },
    "loggers": {
        "django": {"handlers": ["null"], "propagate": False},
        "depositar.abuse": {
            "handlers": ["abuse"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

_configuration_lock = Lock()


def configure():
    """Configure the shared framework once, without per-application globals."""
    with _configuration_lock:
        if settings.configured:
            if not getattr(settings, "DEPOSITAR_HTTP", False):
                raise ImproperlyConfigured(
                    "Django settings belong to another application"
                )
            return
        # Standalone configuration must preserve the caller's process TZ.
        settings.configure(
            **{
                name: value
                for name, value in globals().items()
                if name.isupper()
            }
        )
