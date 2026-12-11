import hashlib
import hmac
import time
from dataclasses import dataclass
from secrets import token_urlsafe
from typing import Protocol

from pwdlib import PasswordHash
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from obox.core.callbacks import invoke
from obox.core.errors import RequestError
from obox.core.principal import Principal

from .models import LoginSession, Role, User, role_permissions, user_roles

passwords = PasswordHash.recommended()
LENGTH_ERROR = "Enter a password of 8-1024 characters"


@dataclass(frozen=True, slots=True)
class AuthResult:
    user_id: int | None = None
    csrf_token: str = ""


class PasswordValidator(Protocol):
    async def __call__(self, password: str, *, username: str) -> str | None: ...


async def default_password_validator(password: str, *, username: str) -> str | None:
    return None if len(password) >= 8 else LENGTH_ERROR


async def check_password(password: str, username: str, validate: PasswordValidator) -> None:
    error = (
        await validate(password, username=username) if 1 <= len(password) <= 1024 else LENGTH_ERROR
    )
    if error is not None:
        raise RequestError(422, "INVALID_INPUT", error)


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def read_session(session: AsyncSession, token: str | None) -> tuple[Principal | None, str]:
    if not token or len(token) > 128:
        return None, ""
    login = await session.get(LoginSession, token_hash(token))
    if login is None or login.expires <= time.time():
        return None, ""
    return await read_principal(session, login.user_id), login.csrf_token


async def read_principal(session: AsyncSession, user_id: int | None) -> Principal | None:
    user = await session.get(User, user_id) if user_id is not None else None
    return await user_principal(session, user) if user is not None and user.active else None


async def user_principal(session: AsyncSession, user: User) -> Principal:
    grants: frozenset[str] = frozenset()
    if not user.superuser:
        grants = frozenset(
            (
                await session.scalars(
                    select(role_permissions.c.permission)
                    .join(
                        user_roles,
                        user_roles.c.role_id == role_permissions.c.role_id,
                    )
                    .where(user_roles.c.user_id == user.id),
                )
            ).all()
        )
    return Principal(user.id, user.username, user.superuser, grants)


async def login_user(session: AsyncSession, user_id: int) -> User | None:
    user = await session.get(User, user_id, populate_existing=True, with_for_update=True)
    return user if user is not None and user.active else None


def issue_session(session: AsyncSession, ttl: int, user: User | None) -> tuple[str, str]:
    token = token_urlsafe(32)
    csrf = token_urlsafe(32)
    session.add(
        LoginSession(
            token_hash=token_hash(token),
            user_id=user.id if user is not None else None,
            csrf_token=csrf,
            expires=int(time.time()) + ttl,
        )
    )
    return token, csrf


async def revoke_session(session: AsyncSession, token: str | None) -> None:
    if token and len(token) <= 128:
        await session.execute(
            delete(LoginSession).where(LoginSession.token_hash == token_hash(token))
        )


async def revoke_user_sessions(session: AsyncSession, user_id: int) -> None:
    await session.execute(delete(LoginSession).where(LoginSession.user_id == user_id))


async def set_password(
    session: AsyncSession,
    user: User,
    password: str,
    *,
    validate_password: PasswordValidator = default_password_validator,
) -> None:
    await check_password(password, user.username, validate_password)
    user.password_hash = await invoke(passwords.hash, password)
    await revoke_user_sessions(session, user.id)


def csrf_check(expected: str, supplied: str) -> None:
    if (
        not expected
        or len(supplied) > 128
        or not supplied.isascii()
        or not hmac.compare_digest(expected, supplied)
    ):
        raise RequestError(403, "CSRF_FAILED", "CSRF token missing or invalid")


async def authenticate(session: AsyncSession, username: str, password: str) -> User:
    if len(username) > 150 or len(password) > 1024:
        raise RequestError(401, "UNAUTHORIZED", "Invalid username or password")
    user = await session.scalar(
        select(User)
        .where(User.username == username)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if user is None:
        await invoke(passwords.verify, password, _dummy_hash())
        raise RequestError(401, "UNAUTHORIZED", "Invalid username or password")
    valid = await invoke(passwords.verify, password, user.password_hash)
    if not valid or not user.active:
        raise RequestError(401, "UNAUTHORIZED", "Invalid username or password")
    return user


def _dummy_hash() -> str:
    return (
        "$argon2id$v=19$m=65536,t=3,p=4$c29tZXNhbHQxMjM0NTY3OA"
        "$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    )


async def create_user(
    session: AsyncSession,
    username: str,
    password: str,
    *,
    superuser: bool = False,
    validate_password: PasswordValidator = default_password_validator,
) -> User:
    if not username.strip() or len(username) > 150:
        raise RequestError(
            422, "INVALID_INPUT", "Enter a username and a password of 8-1024 characters"
        )
    await check_password(password, username, validate_password)
    user = User(
        username=username,
        password_hash=await invoke(passwords.hash, password),
        active=True,
        superuser=superuser,
    )
    session.add(user)
    await session.flush()
    return user


__all__ = ["AuthResult", "Role", "User"]
