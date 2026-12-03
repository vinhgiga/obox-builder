"""Validated base class for Obox project settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class BaseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    BASE_DIR: Path = Path(".")
    PROJECT_NAME: str = "Obox"
    DEBUG: bool = False
    SECRET_KEY: str = ""
    API_PREFIX: str = "/v0"
    INSTALLED_APPS: list[str] = Field(default_factory=list)
    DATABASES: dict[str, Any] = Field(default_factory=dict)
    TEMPLATE_DIRS: list[str | Path] = Field(default_factory=list)
    STATIC_ROOT: str | Path | None = None
    MEDIA_URL: str = "/media/"
    MEDIA_ROOT: str | Path = ""
    LANGUAGE_CODE: str = "en-us"
    TIME_ZONE: str = "UTC"
    USE_TZ: bool = True
    LOGIN_REDIRECT_URL: str | None = None
    AUTH_PASSWORD_VALIDATORS: list[dict[str, Any]] = Field(default_factory=list)
    SECRET_KEY_FALLBACKS: list[str] = Field(default_factory=list)
    PASSWORD_RESET_TIMEOUT: int = 60 * 60 * 24 * 3
    PASSWORD_RESET_BASE_URL: str | None = None
    EMAIL_HOST: str = "localhost"
    EMAIL_PORT: int = 25
    EMAIL_HOST_USER: str = ""
    EMAIL_HOST_PASSWORD: str = ""
    EMAIL_USE_TLS: bool = False
    EMAIL_USE_SSL: bool = False
    DEFAULT_FROM_EMAIL: str = "webmaster@localhost"
    CSRF_COOKIE_NAME: str = "csrftoken"
    CSRF_COOKIE_AGE: int = 31449600
    CSRF_COOKIE_PATH: str = "/"
    CSRF_COOKIE_DOMAIN: str | None = None
    CSRF_COOKIE_HTTPONLY: bool = False
    CSRF_COOKIE_SAMESITE: str = "lax"
    CSRF_COOKIE_SECURE: bool = False
    CSRF_TRUSTED_ORIGINS: list[str] = Field(default_factory=list)
    AUTH: dict[str, Any] = Field(default_factory=dict)
    FILES: dict[str, Any] = Field(default_factory=dict)
    ACTIVITY: dict[str, Any] = Field(default_factory=dict)
    ANALYTICS: dict[str, Any] = Field(default_factory=dict)
    WEBHOOKS: dict[str, Any] = Field(default_factory=dict)
