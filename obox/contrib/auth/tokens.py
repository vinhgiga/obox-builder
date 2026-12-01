"""Django-compatible password reset tokens."""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime
from typing import Any

from sqlalchemy import inspect

_EPOCH = datetime(2001, 1, 1)  # noqa: DTZ001 - Django uses its naive epoch.


def _base36(value: int) -> str:
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    if value == 0:
        return "0"
    output = ""
    while value:
        value, remainder = divmod(value, 36)
        output = alphabet[remainder] + output
    return output


def _seconds(value: datetime) -> int:
    return int((value - _EPOCH).total_seconds())


class PasswordResetTokenGenerator:
    """Sign account state so password reset tokens expire and are single-use."""

    key_salt = "django.contrib.auth.tokens.PasswordResetTokenGenerator"

    def __init__(
        self,
        secret: str | bytes,
        *,
        secret_fallbacks: tuple[str | bytes, ...] = (),
        timeout: int = 3 * 24 * 60 * 60,
    ) -> None:
        self.secret = secret.encode() if isinstance(secret, str) else secret
        self.secret_fallbacks = tuple(
            value.encode() if isinstance(value, str) else value for value in secret_fallbacks
        )
        self.timeout = timeout

    def make_token(self, user: Any, *, now: datetime | None = None) -> str:
        current_time = now if now is not None else datetime.now()  # noqa: DTZ005
        timestamp = _seconds(current_time)
        return self._token(user, timestamp, self.secret)

    def check_token(
        self, user: Any, token: str | None, *, now: datetime | None = None
    ) -> bool:
        if not user or not token:
            return False
        parts = token.split("-")
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-z]+", parts[0]):
            return False
        try:
            timestamp = int(parts[0], 36)
        except ValueError:
            return False
        if not any(
            hmac.compare_digest(self._token(user, timestamp, secret), token)
            for secret in (self.secret, *self.secret_fallbacks)
        ):
            return False
        current_time = now if now is not None else datetime.now()  # noqa: DTZ005
        return _seconds(current_time) - timestamp <= self.timeout

    def _token(self, user: Any, timestamp: int, secret: bytes) -> str:
        state = inspect(user, raiseerr=False)
        identity = getattr(state, "identity", None)
        user_id = identity[0] if identity else getattr(user, "id", getattr(user, "pk", ""))
        password = getattr(user, "password_hash", getattr(user, "password", "")) or ""
        last_login = getattr(user, "last_login", None)
        if last_login is not None:
            last_login = last_login.replace(microsecond=0, tzinfo=None)
        email_field = getattr(type(user), "EMAIL_FIELD", "email")
        email = getattr(user, email_field, "") or ""
        value = f"{user_id}{password}{last_login or ''}{timestamp}{email}"
        key = hashlib.sha256(self.key_salt.encode() + secret).digest()
        digest = hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[::2]
        return f"{_base36(timestamp)}-{digest}"
