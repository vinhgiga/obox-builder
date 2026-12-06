import hashlib
import hmac
import time
from secrets import token_urlsafe

from fastapi import Request, Response
from pwdlib import PasswordHash
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from obox.conf import Settings
from obox.core.context import Context, UserIdentity, invoke
from obox.core.errors import RequestError

from .models import LoginSession, Role, User, role_permissions, user_roles

COOKIE = "obox_session"
passwords = PasswordHash.recommended()


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


async def context(request: Request, session: AsyncSession) -> Context:
    cookie = request.cookies.get(COOKIE)
    if not cookie or len(cookie) > 128:
        return Context(request, session, None, frozenset())
    login = await session.get(LoginSession, token_hash(cookie))
    if login is None or login.expires <= time.time():
        return Context(request, session, None, frozenset())
    user = await session.get(User, login.user_id) if login.user_id is not None else None
    if user is None or not user.active:
        return Context(request, session, None, frozenset(), login.csrf_token)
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
    identity = UserIdentity(user.id, user.username, user.superuser)
    return Context(request, session, identity, grants, login.csrf_token)


async def new_session(
    ctx: Context, response: Response, settings: Settings, user: User | None = None
) -> str:
    await revoke(ctx)
    now = int(time.time())
    token = token_urlsafe(32)
    csrf = token_urlsafe(32)
    ttl = settings.session_seconds if user is not None else min(900, settings.session_seconds)
    ctx.session.add(
        LoginSession(
            token_hash=token_hash(token),
            user_id=user.id if user else None,
            csrf_token=csrf,
            expires=now + ttl,
        )
    )
    response.set_cookie(
        COOKIE,
        token,
        max_age=ttl,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )
    return csrf


async def revoke(ctx: Context) -> None:
    token = ctx.request.cookies.get(COOKIE)
    if token and len(token) <= 128:
        await ctx.session.execute(
            delete(LoginSession).where(LoginSession.token_hash == token_hash(token))
        )


def csrf_check(ctx: Context, supplied: str) -> None:
    if (
        not ctx.csrf_token
        or len(supplied) > 128
        or not supplied.isascii()
        or not hmac.compare_digest(ctx.csrf_token, supplied)
    ):
        raise RequestError(403, "CSRF_FAILED", "CSRF token missing or invalid")


async def authenticate(ctx: Context, username: str, password: str) -> User:
    if len(username) > 150 or len(password) > 1024:
        raise RequestError(401, "UNAUTHORIZED", "Invalid username or password")
    user = await ctx.session.scalar(select(User).where(User.username == username))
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
    session: AsyncSession, username: str, password: str, *, superuser: bool = False
) -> User:
    if not username.strip() or len(username) > 150 or not 8 <= len(password) <= 1024:
        raise RequestError(
            422, "INVALID_INPUT", "Enter a username and a password of 8-1024 characters"
        )
    user = User(
        username=username,
        password_hash=await invoke(passwords.hash, password),
        active=True,
        superuser=superuser,
    )
    session.add(user)
    await session.flush()
    return user


__all__ = ["Role", "User"]
