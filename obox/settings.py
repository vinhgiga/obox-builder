from __future__ import annotations

from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = [
    "DEFAULT_MIDDLEWARE",
    "Settings",
    "build_backend",
    "import_string",
    "settings_from",
]

DEFAULT_MIDDLEWARE: list[str] = [
    "obox.middleware.RequestIDMiddleware",
    "obox.middleware.TrustedHostMiddleware",
    "obox.middleware.SecurityHeadersMiddleware",
    "obox.middleware.CompressionMiddleware",
    "obox.middleware.StaticFilesMiddleware",
    "obox.middleware.DatabaseSessionMiddleware",
    "obox.middleware.HTTPSessionMiddleware",
    "obox.middleware.CSRFMiddleware",
    "obox.middleware.AuthMiddleware",
    "obox.middleware.LocaleMiddleware",
]


def import_string(dotted_path: str) -> Any:
    """Import an attribute from a dotted module path ('pkg.mod.Attr' or 'pkg.mod:Attr')."""
    if ":" in dotted_path:
        module_path, _, attr = dotted_path.partition(":")
    else:
        module_path, _, attr = dotted_path.rpartition(".")
    if not module_path or not attr:
        raise ValueError(f"Invalid dotted path {dotted_path!r}")
    return getattr(import_module(module_path), attr)


def build_backend(spec: str | dict[str, Any] | Any) -> Any:
    """Instantiate a backend from a dotted path, {'NAME': ..., 'OPTIONS': ...} dict, or object."""
    if isinstance(spec, str):
        name, options = spec, {}
    elif isinstance(spec, dict):
        spec_dict = cast("dict[str, Any]", spec)
        name = spec_dict.get("NAME") or spec_dict.get("BACKEND")
        options = spec_dict.get("OPTIONS", {})
        if not isinstance(name, str) or not isinstance(options, dict):
            raise ValueError(f"Invalid backend specification {spec!r}")
    else:
        return spec
    try:
        component = import_string(name)
        return component(**options) if callable(component) else component
    except (ImportError, AttributeError, TypeError) as error:
        raise ValueError(f"Invalid backend {name!r}") from error


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="OBOX_", extra="ignore")

    # Core
    SECRET_KEY: str = "dev-insecure-secret-key-change-me"  # noqa: S105
    DEBUG: bool = False
    ALLOWED_HOSTS: list[str] = Field(default_factory=lambda: ["*"])
    INSTALLED_APPS: list[str] = Field(default_factory=lambda: ["obox.auth"])
    PLUGINS: list[str] = Field(default_factory=list)
    MIDDLEWARE: list[str | tuple[str, dict[str, Any]]] = Field(
        default_factory=lambda: list(DEFAULT_MIDDLEWARE)
    )

    # Databases & routing (§2.2, §6)
    DATABASES: dict[str, str | dict[str, Any]] = Field(
        default_factory=lambda: {"default": "sqlite+aiosqlite:///db.sqlite3"}
    )
    DATABASE_ROUTERS: list[str] = Field(default_factory=list)
    REPLICA_STICKY_SECONDS: float = 2.0

    # Authentication & authorization (§2.3, §24)
    AUTH_BACKENDS: list[str | dict[str, Any]] = Field(
        default_factory=lambda: ["obox.auth.PasswordBackend"]
    )
    AUTH_BACKEND: str | dict[str, Any] | None = None
    USER_MODEL: str = "obox.auth.User"
    PASSWORD_VALIDATORS: list[str | dict[str, Any]] = Field(
        default_factory=lambda: [{"NAME": "obox.auth.MinLength", "OPTIONS": {"min_length": 8}}]
    )
    PASSWORD_RESET_TIMEOUT: int = 3600
    ROLES: dict[str, list[str]] = Field(default_factory=dict)
    PERMISSIONS: list[str] = Field(default_factory=list)

    # Email (§2.6)
    EMAIL_BACKEND: str | dict[str, Any] | None = None
    EMAIL_HOST: str = "localhost"
    EMAIL_PORT: int = 587
    EMAIL_HOST_USER: str = ""
    EMAIL_HOST_PASSWORD: str = ""
    EMAIL_USE_TLS: bool = True
    EMAIL_USE_SSL: bool = False
    EMAIL_TIMEOUT: float = 10.0
    DEFAULT_FROM_EMAIL: str = "noreply@localhost"

    # Sessions (§9)
    SESSION_BACKEND: str | dict[str, Any] = "database"
    SESSION_COOKIE_NAME: str = "obox_session"
    SESSION_IDLE: int = 1209600
    SESSION_MAX: int = 1209600
    SESSION_REMEMBER_MAX: int = 2592000

    # Cache (§10)
    CACHE_BACKEND: str | dict[str, Any] = "memory"
    CACHE_DEFAULT_TTL: int = 300
    CACHE_MAX_SIZE: int = 2048

    # Static & file storage (§11, §25)
    STATIC_URL: str = "/static"
    STATIC_ROOT: Path = Path("staticfiles")
    STATIC_BASE_URL: str | None = None
    STORAGE_BACKEND: str | dict[str, Any] = "local"
    MEDIA_ROOT: Path = Path("media")
    MAX_REQUEST_SIZE: int = 64 * 1024 * 1024
    MAX_FILE_SIZE: int = 10 * 1024 * 1024
    MAX_FILES_PER_FIELD: int = 10
    ALLOWED_TYPES: list[str] = Field(
        default_factory=lambda: [
            "png",
            "jpg",
            "jpeg",
            "webp",
            "gif",
            "pdf",
            "txt",
            "csv",
            "xlsx",
            "mp3",
            "wav",
            "ogg",
            "mp4",
            "webm",
        ]
    )

    # i18n & l10n (§12)
    TIMEZONE: str = "Asia/Ho_Chi_Minh"
    LANGUAGE: str = "vi"
    SUPPORTED_LOCALES: list[str] = Field(default_factory=lambda: ["en", "vi"])
    LANGUAGES: list[str] | None = None

    # UI & Branding
    LOGO: str | None = None
    FAVICON: str | None = None
    FK_AUTOCOMPLETE_THRESHOLD: int = 100
    HORIZON: int = 90

    # Security (§30)
    CSP_POLICY: str = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "media-src 'self' blob:; "
        "frame-ancestors 'none'; "
        "base-uri 'self'"
    )

    # Background tasks & History (§26, §28)
    TASK_QUEUE: dict[str, Any] = Field(
        default_factory=lambda: {
            "default_queue": "default",
            "poll_interval": 0.5,
            "stale_timeout": 900,
            "heartbeat_interval": 15,
            "default_concurrency": 4,
            "retention_days": 30,
        }
    )
    HISTORY_RETENTION_DAYS: int | None = None

    def effective_locales(self) -> list[str]:
        return list(self.LANGUAGES) if self.LANGUAGES is not None else list(self.SUPPORTED_LOCALES)

    def effective_auth_backends(self) -> list[str | dict[str, Any]]:
        if self.AUTH_BACKEND is not None:
            return [self.AUTH_BACKEND]
        return list(self.AUTH_BACKENDS)

    def effective_email_backend(self) -> str | dict[str, Any]:
        if self.EMAIL_BACKEND is not None:
            return self.EMAIL_BACKEND
        return "obox.mail.ConsoleEmailBackend" if self.DEBUG else "obox.mail.SMTPEmailBackend"


def settings_from(module: Settings | ModuleType) -> Settings:
    if isinstance(module, Settings):
        return module
    values: dict[str, Any] = {}
    for key in Settings.model_fields:
        if hasattr(module, key):
            values[key] = getattr(module, key)
    return Settings(**values)
