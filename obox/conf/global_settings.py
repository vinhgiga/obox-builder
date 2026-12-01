"""Defaults for the supported settings subset."""

from typing import Any

DEBUG = False
SECRET_KEY = ""
API_PREFIX = "/v0"
INSTALLED_APPS: list[str] = []
DATABASES: dict[str, Any] = {}
TEMPLATE_DIRS: list[str] = []
STATIC_ROOT = None
MEDIA_URL = "/media/"
MEDIA_ROOT = ""
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_TZ = True
LOGIN_REDIRECT_URL: str | None = None
AUTH_PASSWORD_VALIDATORS: list[dict[str, Any]] = []
SECRET_KEY_FALLBACKS: list[str] = []
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24 * 3
PASSWORD_RESET_BASE_URL: str | None = None

EMAIL_HOST = "localhost"
EMAIL_PORT = 25
EMAIL_HOST_USER = ""
EMAIL_HOST_PASSWORD = ""
EMAIL_USE_TLS = False
EMAIL_USE_SSL = False
DEFAULT_FROM_EMAIL = "webmaster@localhost"

CSRF_COOKIE_NAME = "csrftoken"
CSRF_COOKIE_AGE = 31449600
CSRF_COOKIE_PATH = "/"
CSRF_COOKIE_DOMAIN = None
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = "lax"
CSRF_COOKIE_SECURE = False
CSRF_TRUSTED_ORIGINS: list[str] = []
