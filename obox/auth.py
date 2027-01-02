from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import urlsplit

from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from sqlalchemy import Boolean, DateTime, Integer, String, Text, delete, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.exceptions import HTTPException
from starlette.responses import Response

from .db import Mapped, Model, ModelConfig, col, fk, utcnow
from .mail import send_mail
from .services import ModelService
from .sessions import revoke_user_sessions
from .settings import build_backend, import_string
from .ui import Link
from .views import (
    AppConfig,
    CreateView,
    DeleteView,
    DetailView,
    GridView,
    Menu,
    UpdateView,
    route,
)

if TYPE_CHECKING:
    from .core import Context, Registry

__all__ = [
    "LOGIN",
    "UNUSABLE",
    "APIToken",
    "AbstractUser",
    "AllOf",
    "AnyOf",
    "AuthAuditLog",
    "AuthBackend",
    "AuthConfig",
    "AuthRoute",
    "MinLength",
    "PasswordBackend",
    "PasswordError",
    "PasswordResetToken",
    "PasswordValidator",
    "Permission",
    "Role",
    "RolePermission",
    "User",
    "UserRole",
    "audit_log",
    "authenticate_bearer",
    "authenticate_user",
    "build",
    "check_hash",
    "complete_password_reset",
    "create_api_token",
    "fk_user",
    "get_user_model",
    "hash_token",
    "identify_session",
    "import_string",
    "is_safe_redirect",
    "login",
    "request_password_reset",
    "revoke_api_token",
    "revoke_user_tokens",
    "sync",
]

audit_logger = logging.getLogger("obox.auth")

passwords = PasswordHash.recommended()
UNUSABLE = "!"
_DUMMY_HASH = passwords.hash("obox-dummy-password")
LOGIN = "login"


def hash_token(raw: str) -> str:
    """Hash a bearer API token or password reset token using SHA-256 (§24)."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_safe_redirect(next_url: str) -> bool:
    """Validate redirect targets like ?next= against open redirects (§30)."""
    if not next_url:
        return False
    return not (
        not next_url.startswith("/")
        or next_url.startswith("//")
        or "\\" in next_url
        or any(ord(c) < 32 for c in next_url)
        or urlsplit(next_url).netloc
    )


def build(spec: str | dict[str, Any]) -> Any:
    return build_backend(spec)


class PasswordError(ValueError):
    def __init__(self, message: str, **values: object) -> None:
        super().__init__(message)
        self.message, self.values = message, values


class PasswordValidator(Protocol):
    def validate(self, password: str, user: User | None) -> Any: ...


class MinLength:
    def __init__(self, min_length: int = 8) -> None:
        self.min_length = min_length

    def validate(self, password: str, user: User | None) -> None:
        if len(password) < self.min_length:
            raise PasswordError(
                "Password must be at least {min_length} characters.",
                min_length=self.min_length,
            )


def check_hash(password: str, encoded: str) -> bool:
    if encoded == UNUSABLE:
        return False
    try:
        return passwords.verify(password, encoded)
    except UnknownHashError:
        return False


@dataclass(frozen=True)
class AuthRoute:
    path: str
    handler: Callable[[Context], Awaitable[Response]]
    name: str
    methods: tuple[str, ...] = ("GET",)
    csrf: bool = True


class AbstractUser:
    """Extendable base fields for custom User models (`settings.USER_MODEL`, UC24.8)."""

    username: Mapped[str] = col(String(150), label="Username", unique=True)
    email: Mapped[str | None] = col(String(254), label="Email", nullable=True)
    display_name: Mapped[str] = col(String(150), label="Display name")
    password_hash: Mapped[str] = col(String(255), hidden=True)
    is_active: Mapped[bool] = col(Boolean, label="Active", default=True)
    is_superuser: Mapped[bool] = col(Boolean, label="Superuser", default=False)
    language: Mapped[str | None] = col(String(16), label="Language", nullable=True, default=None)
    timezone: Mapped[str | None] = col(String(64), label="Time zone", nullable=True, default=None)
    session_version: Mapped[int] = col(Integer, default=1, hidden=True)
    created_at: Mapped[datetime] = col(default=utcnow, readonly=True)
    last_login_at: Mapped[datetime | None] = col(nullable=True, readonly=True)

    def __str__(self) -> str:
        return self.display_name

    @property
    def has_password(self) -> bool:
        return self.password_hash != UNUSABLE


class User(AbstractUser, Model):
    model_config = ModelConfig(
        table="obox_user",
        label="User",
        resource="user",
        database="default",
        public_fields=["id", "username", "display_name"],
    )


def get_user_model(user_model_path: str = "obox.auth.User") -> type[User]:
    if user_model_path == "obox.auth.User":
        return User
    cls = import_string(user_model_path)
    if not (isinstance(cls, type) and issubclass(cls, Model)):
        raise TypeError("USER_MODEL must be a Model subclass")
    return cast("type[User]", cls)


def fk_user(**kw: Any) -> Any:
    return fk(User, **kw)


class Role(Model):
    model_config = ModelConfig(table="obox_role", label="Role", resource="role", database="default")
    name: Mapped[str] = col(String(150), label="Role name", unique=True)


class Permission(Model):
    model_config = ModelConfig(table="obox_permission", database="default")
    code: Mapped[str] = col(String(200), unique=True)

    def __str__(self) -> str:
        return self.code


class UserRole(Model):
    model_config = ModelConfig(table="obox_user_role", database="default")
    user_id: Mapped[int] = fk_user(ondelete="CASCADE")
    role_id: Mapped[int] = fk(Role, ondelete="CASCADE")


class RolePermission(Model):
    model_config = ModelConfig(table="obox_role_permission", database="default")
    role_id: Mapped[int] = fk(Role, ondelete="CASCADE")
    permission_id: Mapped[int] = fk(Permission, ondelete="CASCADE")


class APIToken(Model):
    """Bearer API token stored as SHA-256 hash (§24)."""

    model_config = ModelConfig(table="obox_api_token", label="API token", database="default")

    user_id: Mapped[int] = fk_user(ondelete="CASCADE")
    name: Mapped[str] = col(String(150), label="Token name")
    prefix: Mapped[str] = col(String(16), label="Prefix", readonly=True)
    token_hash: Mapped[str] = col(String(64), unique=True, hidden=True)
    permissions_json: Mapped[str | None] = col(Text, nullable=True, default=None)
    expires_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True, default=None)
    last_used_at: Mapped[datetime | None] = col(
        DateTime(timezone=True), nullable=True, default=None, readonly=True
    )
    revoked_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True, default=None)
    created_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow, readonly=True)

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def permissions(self) -> list[str] | None:
        if not self.permissions_json:
            return None
        return cast("list[str]", json.loads(self.permissions_json))


class PasswordResetToken(Model):
    """Single-use expiring password reset token stored as SHA-256 hash (UC24.2)."""

    model_config = ModelConfig(table="obox_password_reset", database="default")

    user_id: Mapped[int] = fk_user(ondelete="CASCADE")
    token_hash: Mapped[str] = col(String(64), unique=True, hidden=True)
    expires_at: Mapped[datetime] = col(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = col(DateTime(timezone=True), nullable=True, default=None)
    created_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow)


class AuthAuditLog(Model):
    """Security audit log for logins, failures, and permission changes (UC24.10)."""

    model_config = ModelConfig(table="obox_auth_log", label="Audit log", database="default")

    event: Mapped[str] = col(String(64), index=True)
    user_id: Mapped[int | None] = col(Integer, nullable=True, index=True)
    username: Mapped[str] = col(String(150), default="")
    ip_address: Mapped[str] = col(String(64), default="")
    detail: Mapped[str] = col(Text, default="")
    created_at: Mapped[datetime] = col(DateTime(timezone=True), default=utcnow, index=True)


async def audit_log(
    ctx: Context,
    event_name: str,
    *,
    user: Any = None,
    username: str = "",
    detail: str = "",
) -> AuthAuditLog:
    ip = ""
    if ctx.has_request and ctx.request.client is not None:
        ip = ctx.request.client.host
    target_user = (
        user if user is not None else (ctx.user if getattr(ctx.user, "id", None) else None)
    )
    uid = getattr(target_user, "id", None)
    uname = username or getattr(target_user, "username", "") or ""
    entry = AuthAuditLog(
        event=event_name,
        user_id=uid,
        username=str(uname),
        ip_address=ip,
        detail=detail,
    )
    ctx.db.add(entry)
    await ctx.db.flush()
    audit_logger.info(
        "auth_event=%s user_id=%s username=%s ip=%s detail=%s",
        event_name,
        uid,
        uname,
        ip,
        detail,
    )
    return entry


class AuthBackend:
    """Authentication backend base class (UC24.7)."""

    can_change_password = False
    password_required = True
    password_form = True
    login_links: list[tuple[str, str]] = []

    def routes(self) -> list[AuthRoute]:
        return []

    async def authenticate(self, ctx: Context, username: str, password: str) -> User | None:
        raise NotImplementedError

    async def set_password(self, ctx: Context, user: User, password: str) -> None:
        raise NotImplementedError

    async def get_or_create(self, ctx: Context, username: str, **fields: Any) -> User | None:
        user_cls = ctx.reg.user_model
        user = await ctx.db.scalar(select(user_cls).where(user_cls.username == username))
        if user is not None and user.has_password:
            return None
        if user is None:
            user = user_cls(username=username, password_hash=UNUSABLE, **fields)
            ctx.db.add(user)
            await ctx.db.flush()
        return user


class PasswordBackend(AuthBackend):
    """Authenticate users against their local Argon2 password hash."""

    can_change_password = True

    async def authenticate(self, ctx: Context, username: str, password: str) -> User | None:
        user_cls = ctx.reg.user_model
        user = await ctx.db.scalar(select(user_cls).where(user_cls.username == username))
        encoded = user.password_hash if user else _DUMMY_HASH
        valid = await asyncio.to_thread(check_hash, password, encoded)
        return user if user and valid else None

    async def set_password(self, ctx: Context, user: User, password: str) -> None:
        user.password_hash = await asyncio.to_thread(passwords.hash, password)


async def authenticate_user(ctx: Context, username: str, password: str) -> User | None:
    """Try each configured authentication backend in order (UC24.7)."""
    for backend in ctx.reg.auth_backends:
        user = await backend.authenticate(ctx, username, password)
        if user is not None:
            return user
    return None


async def load_user_grants(db: AsyncSession, user_id: int) -> set[str]:
    return set(
        await db.scalars(
            select(Permission.code)
            .join(RolePermission)
            .join(UserRole, UserRole.role_id == RolePermission.role_id)
            .where(UserRole.user_id == user_id)
        )
    )


async def identify_session(ctx: Context) -> None:
    """Identify authenticated user from HTTP session (cached per request)."""
    s = ctx.session
    if s is None:
        return
    s.setdefault("csrf", secrets.token_urlsafe(32))
    uid = s.get("uid")
    if not uid:
        return
    now = time.time()
    max_life = (
        ctx.settings.SESSION_REMEMBER_MAX
        if getattr(s, "remember_me", False)
        else ctx.settings.SESSION_MAX
    )
    if now - float(s.get("start", now)) >= max_life:
        return
    user_cls = ctx.reg.user_model
    user = await ctx.db.get(user_cls, uid)
    if user and user.is_active and user.session_version == s.get("version"):
        if now - float(s.get("active", 0)) >= ctx.settings.SESSION_IDLE / 2:
            s["active"] = now
        ctx.user = user
        ctx.grants = await load_user_grants(ctx.db, user.id)


async def authenticate_bearer(ctx: Context, raw_token: str) -> bool:
    """Authenticate an API request using `Authorization: Bearer <token>` (§24)."""
    if not raw_token:
        return False
    digest = hash_token(raw_token)
    token = await ctx.db.scalar(select(APIToken).where(APIToken.token_hash == digest))
    if token is None or token.revoked_at is not None:
        return False
    now = datetime.now(UTC)
    if token.expires_at is not None:
        exp = (
            token.expires_at.replace(tzinfo=UTC)
            if token.expires_at.tzinfo is None
            else token.expires_at
        )
        if now >= exp:
            return False
    user_cls = ctx.reg.user_model
    user = await ctx.db.get(user_cls, token.user_id)
    if user is None or not user.is_active:
        return False

    user_grants = await load_user_grants(ctx.db, user.id)
    token_perms = token.permissions
    ctx.user = user
    ctx.api_token = token
    if token_perms is not None:
        # Token restricts permissions (never escalates beyond what the user can do)
        if user.is_superuser:
            ctx.grants = set(token_perms)
            ctx.token_restricted = True
        else:
            allowed: set[str] = set()
            for p in token_perms:
                if any(
                    g == p or g == "*" or (g.endswith(".*") and p.startswith(g[:-1]))
                    for g in user_grants
                ):
                    allowed.add(p)
            ctx.grants = allowed
            ctx.token_restricted = True
    else:
        ctx.grants = user_grants
        ctx.token_restricted = False
    token.last_used_at = now
    await ctx.db.flush()
    return True


async def create_api_token(
    ctx: Context,
    user: User,
    name: str,
    *,
    expires_at: datetime | None = None,
    permissions: Sequence[str] | None = None,
) -> tuple[APIToken, str]:
    """Create a Bearer API token, storing only its SHA-256 hash and returning raw token once."""
    raw = "obox_" + secrets.token_urlsafe(32)
    token = APIToken(
        user_id=user.id,
        name=name.strip(),
        prefix=raw[:12],
        token_hash=hash_token(raw),
        permissions_json=json.dumps(list(permissions)) if permissions is not None else None,
        expires_at=expires_at,
    )
    ctx.db.add(token)
    await ctx.db.flush()
    await audit_log(ctx, "token_created", user=user, detail=f"token={token.name}")
    return token, raw


async def revoke_api_token(ctx: Context, token_id: int, *, user: User | None = None) -> bool:
    stmt = select(APIToken).where(APIToken.id == token_id)
    if user is not None and not user.is_superuser:
        stmt = stmt.where(APIToken.user_id == user.id)
    token = await ctx.db.scalar(stmt)
    if token is None:
        return False
    token.revoked_at = utcnow()
    await ctx.db.flush()
    await audit_log(ctx, "token_revoked", user=user, detail=f"token={token.name}")
    return True


async def revoke_user_tokens(db: AsyncSession, user_id: int) -> int:
    """Revoke all active API tokens belonging to `user_id` (e.g. on password reset, §24)."""
    res = await db.execute(
        update(APIToken)
        .where(APIToken.user_id == user_id, APIToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def request_password_reset(ctx: Context, identifier: str) -> str | None:
    """Create a single-use expiring reset token and email it without leaking account existence."""
    cleaned = identifier.strip()
    if not cleaned:
        return None
    user_cls = ctx.reg.user_model
    user = await ctx.db.scalar(
        select(user_cls).where(
            (user_cls.email == cleaned) | (user_cls.username == cleaned),
            user_cls.is_active.is_(True),
        )
    )
    if user is None or not user.email:
        await audit_log(ctx, "password_reset_request", username=cleaned, detail="no_match")
        return None
    raw_token = secrets.token_urlsafe(32)
    expires = datetime.now(UTC) + timedelta(seconds=ctx.settings.PASSWORD_RESET_TIMEOUT)
    ctx.db.add(
        PasswordResetToken(
            user_id=user.id,
            token_hash=hash_token(raw_token),
            expires_at=expires,
        )
    )
    await ctx.db.flush()
    reset_path = f"/auth/reset-password?token={raw_token}"
    base = str(ctx.request.base_url).rstrip("/") if ctx.has_request else ""
    reset_url = f"{base}{reset_path}"
    await send_mail(
        subject=ctx.locale.gettext("Reset your password"),
        body=ctx.locale.gettext(
            "Use this single-use link to reset your password: {url}",
            url=reset_url,
        ),
        to=[user.email],
        backend=ctx.reg.email_backend,
    )
    await audit_log(ctx, "password_reset_request", user=user)
    return raw_token


async def complete_password_reset(
    ctx: Context,
    raw_token: str,
    new_password: str,
) -> tuple[bool, list[str]]:
    """Consume a single-use password reset token, update password, revoke sessions & API tokens."""
    if not raw_token:
        return False, [ctx.locale.gettext("Invalid or expired reset link.")]
    digest = hash_token(raw_token)
    rec = await ctx.db.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == digest)
    )
    now = datetime.now(UTC)
    if rec is None or rec.used_at is not None:
        return False, [ctx.locale.gettext("Invalid or expired reset link.")]
    exp = rec.expires_at.replace(tzinfo=UTC) if rec.expires_at.tzinfo is None else rec.expires_at
    if now >= exp:
        return False, [ctx.locale.gettext("Invalid or expired reset link.")]
    user = await ctx.db.get(ctx.reg.user_model, rec.user_id)
    if user is None or not user.is_active:
        return False, [ctx.locale.gettext("Invalid or expired reset link.")]
    errors = await ctx.check_password(new_password, user)
    if errors:
        return False, errors
    backend = next((b for b in ctx.reg.auth_backends if b.can_change_password), None)
    if backend is None:
        return False, [ctx.locale.gettext("Password changes are not enabled.")]
    await backend.set_password(ctx, user, new_password)
    user.session_version += 1
    rec.used_at = now
    await ctx.db.flush()
    await revoke_user_sessions(ctx.db, user.id)
    await revoke_user_tokens(ctx.db, user.id)
    await audit_log(ctx, "password_reset_complete", user=user)
    return True, []


async def login(
    ctx: Context,
    user: User,
    next_url: str = "",
    *,
    remember_me: bool = False,
) -> Response:
    from .web import redirect

    if not user.is_active or not user.id:
        raise HTTPException(403)
    user.last_login_at = utcnow()
    now = time.time()
    session = ctx.session
    ctx.memo["signed_in"] = True
    if session is not None:
        session.clear()
        session.rotate()
        session.remember_me = remember_me
        session.update(
            uid=user.id,
            version=user.session_version,
            start=now,
            active=now,
            csrf=secrets.token_urlsafe(32),
        )
    await audit_log(ctx, "login_success", user=user)
    if not is_safe_redirect(next_url):
        next_url = ctx.url("home")
    return redirect(ctx, next_url)


class UserService(ModelService[User], model=User):
    async def after_create(self, obj: User) -> None:
        ctx = self._get_ctx()
        if "auth.user_roles." + str(id(obj)) in ctx.memo:
            await save_user_roles(ctx, obj)

    async def after_update(self, obj: User) -> None:
        ctx = self._get_ctx()
        if "auth.user_roles." + str(id(obj)) in ctx.memo:
            await save_user_roles(ctx, obj)


class RoleService(ModelService[Role], model=Role):
    async def after_create(self, obj: Role) -> None:
        ctx = self._get_ctx()
        if "auth.role_permissions." + str(id(obj)) in ctx.memo:
            await save_role_permissions(ctx, obj)

    async def after_update(self, obj: Role) -> None:
        ctx = self._get_ctx()
        if "auth.role_permissions." + str(id(obj)) in ctx.memo:
            await save_role_permissions(ctx, obj)

    async def before_delete(self, obj: Role) -> None:
        await check_roles(self._get_ctx(), {obj.id})


@route()
class Users(GridView, model=User):
    label = "Users"
    fields = ["username", "display_name", "email", "is_active", "is_superuser"]
    search = ["username", "display_name", "email"]


@route()
class UserRead(DetailView, model=User):
    fields = ["username", "display_name", "email", "is_active", "is_superuser"]


@route()
class UserCreate(CreateView, model=User):
    fields = ["username", "display_name", "email", "is_active"]
    template_name = "user_admin.html"

    async def context(self, ctx: Context, queryset: Any) -> dict[str, Any]:
        return await user_context(ctx, ctx.obj)

    async def clean(self, ctx: Context, obj: User) -> None:
        await save_user(ctx, obj, creating=True)


@route()
class UserUpdate(UpdateView, model=User):
    fields = ["is_superuser", "username", "display_name", "email", "is_active"]
    readonly_fields = ["is_superuser"]
    template_name = "user_admin.html"

    async def context(self, ctx: Context, queryset: Any) -> dict[str, Any]:
        return await user_context(ctx, ctx.obj)

    async def clean(self, ctx: Context, obj: User) -> None:
        await save_user(ctx, obj, creating=False)


@route()
class Roles(GridView, model=Role):
    label = "Roles"
    fields = ["name"]
    search = ["name"]
    row_actions = [Link("auth.role.delete", label="Delete", perm="auth.role.delete")]


@route()
class RoleRead(DetailView, model=Role):
    fields = ["name"]


@route()
class RoleCreate(CreateView, model=Role):
    fields = ["name"]
    template_name = "role_admin.html"

    async def context(self, ctx: Context, queryset: Any) -> dict[str, Any]:
        return await role_context(ctx, ctx.obj)

    async def clean(self, ctx: Context, obj: Role) -> None:
        await queue_role_permissions(ctx, obj)


@route()
class RoleUpdate(UpdateView, model=Role):
    fields = ["name"]
    template_name = "role_admin.html"

    async def context(self, ctx: Context, queryset: Any) -> dict[str, Any]:
        return await role_context(ctx, ctx.obj)

    async def clean(self, ctx: Context, obj: Role) -> None:
        await queue_role_permissions(ctx, obj)


@route()
class RoleDelete(DeleteView, model=Role):
    pass


async def user_context(ctx: Context, obj: User) -> dict[str, Any]:
    roles = list(await ctx.db.scalars(select(Role).order_by(Role.name)))
    assigned: set[int] = set()
    if obj.id:
        assigned = set[int](
            await ctx.db.scalars(select(UserRole.role_id).where(UserRole.user_id == obj.id))
        )
    return {
        "roles": roles,
        "assigned_roles": assigned,
        "can_change_password": ctx.reg.auth_backend.can_change_password,
    }


async def save_user(ctx: Context, obj: User, *, creating: bool) -> None:
    password = ctx.text("password")
    confirmation = ctx.text("confirm_password")
    backend = ctx.reg.auth_backend
    history = inspect(obj).attrs.is_active.history
    sensitive = password or any(
        inspect(obj).attrs[k].history.has_changes() for k in ("email", "username", "is_active")
    )
    if not creating:
        if obj.is_superuser and not ctx.user.is_superuser:
            raise HTTPException(403)
        if not obj.is_active:
            if obj.id == ctx.user.id:
                raise HTTPException(403)
            if obj.is_superuser and not await ctx.db.scalar(
                select(User.id)
                .where(User.id != obj.id, User.is_superuser, User.is_active)
                .with_for_update()
            ):
                raise HTTPException(403)
    if backend.can_change_password and ((creating and backend.password_required) or password):
        if not password:
            raise HTTPException(422, "Password is required.")
        if password != confirmation:
            raise HTTPException(422, "Passwords do not match")
        errors = await ctx.check_password(password, obj)
        if errors:
            raise HTTPException(422, " ".join(errors))
        await backend.set_password(ctx, obj, password)
        if not creating:
            obj.session_version += 1
            await revoke_user_sessions(ctx.db, obj.id)
    elif confirmation:
        raise HTTPException(422, "Passwords do not match")
    elif creating:
        obj.password_hash = UNUSABLE

    if not creating and not obj.is_active and history.deleted and history.deleted[0]:
        obj.session_version += 1
        await revoke_user_sessions(ctx.db, obj.id)

    raw_roles = ctx.form.getlist("roles")
    role_ids: set[int] = set()
    for value in raw_roles:
        if (
            not isinstance(value, str)
            or not value.isdecimal()
            or len(value) > 10
            or int(value) > 2**31 - 1
        ):
            raise HTTPException(422, "Invalid role selection.")
        role_ids.add(int(value))
    valid_ids: set[int] = set()
    if role_ids:
        valid_ids = set[int](await ctx.db.scalars(select(Role.id).where(Role.id.in_(role_ids))))
    if valid_ids != role_ids:
        raise HTTPException(422, "Invalid role selection.")
    if not ctx.user.is_superuser:
        assigned = (
            set(await ctx.db.scalars(select(UserRole.role_id).where(UserRole.user_id == obj.id)))
            if not creating
            else set[int]()
        )
        changed = assigned ^ role_ids
        if not creating and sensitive:
            changed |= assigned
        await check_roles(ctx, changed)
    ctx.memo["auth.user_roles." + str(id(obj))] = role_ids


async def check_roles(ctx: Context, ids: set[int]) -> None:
    if ids:
        for code in await ctx.db.scalars(
            select(Permission.code).join(RolePermission).where(RolePermission.role_id.in_(ids))
        ):
            ctx.require(code)


async def save_user_roles(ctx: Context, obj: User) -> None:
    role_ids = ctx.memo.pop("auth.user_roles." + str(id(obj)), set())
    await ctx.db.execute(delete(UserRole).where(UserRole.user_id == obj.id))
    ctx.db.add_all(UserRole(user_id=obj.id, role_id=role_id) for role_id in role_ids)
    await audit_log(ctx, "role_change", user=obj, detail=f"roles={sorted(role_ids)}")


async def role_context(ctx: Context, obj: Role) -> dict[str, Any]:
    assigned: set[str] = set()
    if obj.id:
        assigned = set[str](
            await ctx.db.scalars(
                select(Permission.code)
                .join(RolePermission, RolePermission.permission_id == Permission.id)
                .where(RolePermission.role_id == obj.id)
            )
        )
    tree: dict[str, dict[str, list[dict[str, str]]]] = {}
    for code in sorted(ctx.reg.permissions):
        app, resource, action = code.split(".")
        tree.setdefault(app, {}).setdefault(resource, []).append({"code": code, "action": action})
    return {
        "assigned_permissions": assigned,
        "permission_groups": [
            {
                "name": app,
                "resources": [
                    {"name": resource, "permissions": permissions}
                    for resource, permissions in resources.items()
                ],
            }
            for app, resources in tree.items()
        ],
    }


async def queue_role_permissions(ctx: Context, obj: Role) -> None:
    raw_codes = ctx.form.getlist("permissions")
    allowed = ctx.reg.permissions | {"*"}
    selected: set[str] = set()
    for code in raw_codes:
        if not isinstance(code, str) or code not in allowed:
            raise HTTPException(422, "Invalid permission selection.")
        selected.add(code)
    valid = set[str](
        await ctx.db.scalars(select(Permission.code).where(Permission.code.in_(selected)))
    )
    if valid != selected:
        raise HTTPException(422, "Invalid permission selection.")
    previous = set(
        await ctx.db.scalars(
            select(Permission.code).join(RolePermission).where(RolePermission.role_id == obj.id)
        )
    )
    for code in previous ^ selected:
        ctx.require(code)
    ctx.memo["auth.role_permissions." + str(id(obj))] = selected


async def save_role_permissions(ctx: Context, obj: Role) -> None:
    selected = ctx.memo.pop("auth.role_permissions." + str(id(obj)), set())
    permission_ids: set[int] = set[int](
        await ctx.db.scalars(select(Permission.id).where(Permission.code.in_(selected)))
    )
    await ctx.db.execute(delete(RolePermission).where(RolePermission.role_id == obj.id))
    ctx.db.add_all(
        RolePermission(role_id=obj.id, permission_id=permission_id)
        for permission_id in permission_ids
    )
    await audit_log(
        ctx,
        "permission_change",
        detail=f"role={obj.name} perms={sorted(selected)}",
    )


class AuthConfig(AppConfig):
    name = "auth"
    label = "Authentication"
    icon = "shield-lock"
    menu = [
        Menu("Users", icon="users")["auth.user.grid"],
        Menu("Roles", icon="shield")["auth.role.grid"],
    ]


async def sync(reg: Registry, *, reapply: bool = False) -> None:
    async with reg.database.session("default") as db:
        perms = {p.code: p for p in await db.scalars(select(Permission))}
        roles = {r.name: r for r in await db.scalars(select(Role))}
        defaults = {"admin": ["*"], **reg.settings.ROLES}
        for code in reg.permissions.union(*defaults.values()):
            if code not in perms:
                perms[code] = Permission(code=code)
                db.add(perms[code])
        for name, perm_codes in defaults.items():
            if name in roles:
                if not reapply:
                    continue
                role = roles[name]
                await db.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
            else:
                role = Role(name=name)
                db.add(role)
            await db.flush()
            for code in perm_codes:
                db.add(RolePermission(role_id=role.id, permission_id=perms[code].id))
        await db.commit()


class AllOf(tuple[Any, ...]):
    def __new__(cls, *codes: Any) -> AllOf:
        return super().__new__(cls, codes)


class AnyOf(AllOf):
    pass
