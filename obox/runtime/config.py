"""Configuration and project scaffolding resources."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from os import PathLike
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from obox.core.exceptions import ImproperlyConfigured


@dataclass(frozen=True)
class RuntimeConfig:
    session_factory: async_sessionmaker[AsyncSession] = field(repr=False)
    principal_dependency: Callable[..., Any] | None = field(default=None, repr=False)
    api_prefix: str = "/v0"
    secret_key: str | bytes | None = field(default=None, repr=False)
    debug: bool = True
    template_dirs: Sequence[str | PathLike[str]] = ()
    static_root: str | PathLike[str] | None = None
    auth_password_validators: Sequence[Mapping[str, Any]] = ()
    login_redirect_url: str | None = None

    @classmethod
    def from_settings(cls) -> RuntimeConfig:
        from obox.conf import settings
        from obox.db.engine import default_session_factory

        return cls(
            session_factory=default_session_factory(),
            api_prefix=settings.API_PREFIX,
            secret_key=settings.SECRET_KEY or None,
            debug=settings.DEBUG,
            template_dirs=settings.TEMPLATE_DIRS,
            static_root=settings.STATIC_ROOT,
            auth_password_validators=settings.AUTH_PASSWORD_VALIDATORS,
            login_redirect_url=settings.LOGIN_REDIRECT_URL,
        )

    def __post_init__(self) -> None:
        if isinstance(self.template_dirs, str | bytes):
            raise ImproperlyConfigured("TEMPLATE_DIRS must be a sequence of paths.")
        if any(not isinstance(path, str | PathLike) for path in self.template_dirs):
            raise ImproperlyConfigured("TEMPLATE_DIRS must contain paths.")
        if not isinstance(self.api_prefix, str) or not re.fullmatch(
            r"(?:/[a-zA-Z0-9_-]+)+", self.api_prefix
        ):
            raise ImproperlyConfigured("API prefix must be an absolute URL path.")
        object.__setattr__(self, "template_dirs", tuple(self.template_dirs))
