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
from starlette.responses import HTMLResponse, JSONResponse, Response

from obox.core.pipeline import Endpoint, UnitOfWork, throttle, wants_json
from obox.core.plugins import LOGIN, AppConfig
from obox.data.model import Mapped, Model, ModelConfig, col, fk
from obox.data.service import ModelService
from obox.infra.i18n import gettext_noop
from obox.infra.mail import send_mail
from obox.infra.runtime import call, import_string, utcnow
from obox.infra.sessions import revoke_user_sessions
from obox.ui.widgets import Link, Menu
from obox.views.base import (
    CreateView,
    DeleteView,
    DetailView,
    GridView,
    UpdateView,
    route,
)

if TYPE_CHECKING:
    from obox.core.context import Context
    from obox.core.registry import Registry

audit_logger = logging.getLogger("obox.auth")

passwords = PasswordHash.recommended()
UNUSABLE = "!"
_DUMMY_HASH = passwords.hash("obox-dummy-password")


def hash_token(raw: str) -> str:
    """Hash a bearer API token or password reset token using SHA-256 (§24)."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_safe_redirect(next_url: str) -> bool:
    """Validate redirect targets like ?next= against open redirects (§30)."""
    return bool(
        next_url
        and next_url.startswith("/")
        and not next_url.startswith("//")
        and "\\" not in next_url
        and not any(ord(c) < 32 for c in next_url)
        and not urlsplit(next_url).netloc
    )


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


def get_user_model(user_model_path: str = "obox.contrib.auth.User") -> type[User]:
    if user_model_path in ("obox.auth.User", "obox.contrib.auth.User"):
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


def _is_expired(dt: datetime | None) -> bool:
    if dt is None:
        return False
    exp = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt
    return datetime.now(UTC) >= exp


async def authenticate_bearer(ctx: Context, raw_token: str) -> bool:
    """Authenticate an API request using `Authorization: Bearer <token>` (§24)."""
    if not raw_token:
        return False
    token = await ctx.db.scalar(
        select(APIToken).where(APIToken.token_hash == hash_token(raw_token))
    )
    if token is None or token.revoked_at is not None or _is_expired(token.expires_at):
        return False
    user = await ctx.db.get(ctx.reg.user_model, token.user_id)
    if user is None or not user.is_active:
        return False
    user_grants = await load_user_grants(ctx.db, user.id)
    ctx.user = user
    ctx.api_token = token
    if (token_perms := token.permissions) is not None:
        ctx.token_restricted = True
        ctx.grants = (
            set(token_perms)
            if user.is_superuser
            else {
                p
                for p in token_perms
                if any(
                    g == p or g == "*" or (g.endswith(".*") and p.startswith(g[:-1]))
                    for g in user_grants
                )
            }
        )
    else:
        ctx.grants = user_grants
        ctx.token_restricted = False
    token.last_used_at = datetime.now(UTC)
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
    ctx: Context, raw_token: str, new_password: str
) -> tuple[bool, list[str]]:
    """Consume a single-use password reset token, update password, revoke sessions & API tokens."""
    invalid = [ctx.locale.gettext("Invalid or expired reset link.")]
    if not raw_token:
        return False, invalid
    rec = await ctx.db.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == hash_token(raw_token))
    )
    if rec is None or rec.used_at is not None or _is_expired(rec.expires_at):
        return False, invalid
    user = await ctx.db.get(ctx.reg.user_model, rec.user_id)
    if user is None or not user.is_active:
        return False, invalid
    if errors := await ctx.check_password(new_password, user):
        return False, errors
    backend = next((b for b in ctx.reg.auth_backends if b.can_change_password), None)
    if backend is None:
        return False, [ctx.locale.gettext("Password changes are not enabled.")]
    await backend.set_password(ctx, user, new_password)
    user.session_version += 1
    rec.used_at = datetime.now(UTC)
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
    return ctx.redirect(next_url)


class UserService(ModelService[User], model=User):
    async def _sync(self, obj: User) -> None:
        if f"auth.user_roles.{id(obj)}" in self.ctx.memo:
            await save_user_roles(self.ctx, obj)

    after_create = after_update = _sync


class RoleService(ModelService[Role], model=Role):
    async def _sync(self, obj: Role) -> None:
        if f"auth.role_permissions.{id(obj)}" in self.ctx.memo:
            await save_role_permissions(self.ctx, obj)

    after_create = after_update = _sync

    async def before_delete(self, obj: Role) -> None:
        await check_roles(self.ctx, {obj.id})


@route()
class Users(GridView, model=User):
    label = "Users"
    fields = ["username", "display_name", "email", "is_active", "is_superuser"]
    search = ["username", "display_name", "email"]


@route()
class UserRead(DetailView, model=User):
    fields = ["username", "display_name", "email", "is_active", "is_superuser"]


class _UserAdminMixin:
    template_name = "user_admin.html"
    creating = False

    async def context(self, ctx: Context, queryset: Any) -> dict[str, Any]:
        return await user_context(ctx, ctx.obj)

    async def clean(self, ctx: Context, obj: User) -> None:
        await save_user(ctx, obj, creating=self.creating)


@route()
class UserCreate(_UserAdminMixin, CreateView, model=User):
    fields = ["username", "display_name", "email", "is_active"]
    creating = True


@route()
class UserUpdate(_UserAdminMixin, UpdateView, model=User):
    fields = ["is_superuser", "username", "display_name", "email", "is_active"]
    readonly_fields = ["is_superuser"]


@route()
class Roles(GridView, model=Role):
    label = "Roles"
    fields = ["name"]
    search = ["name"]
    row_actions = [Link("auth.role.delete", label="Delete", perm="auth.role.delete")]


@route()
class RoleRead(DetailView, model=Role):
    fields = ["name"]


class _RoleAdminMixin:
    fields = ["name"]
    template_name = "role_admin.html"

    async def context(self, ctx: Context, queryset: Any) -> dict[str, Any]:
        return await role_context(ctx, ctx.obj)

    async def clean(self, ctx: Context, obj: Role) -> None:
        await queue_role_permissions(ctx, obj)


@route()
class RoleCreate(_RoleAdminMixin, CreateView, model=Role):
    pass


@route()
class RoleUpdate(_RoleAdminMixin, UpdateView, model=Role):
    pass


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


async def _apply_user_password(ctx: Context, obj: User, *, creating: bool) -> None:
    password, confirmation = ctx.text("password"), ctx.text("confirm_password")
    backend = ctx.reg.auth_backend
    if backend.can_change_password and ((creating and backend.password_required) or password):
        if not password:
            raise HTTPException(422, "Password is required.")
        if password != confirmation:
            raise HTTPException(422, "Passwords do not match")
        if errors := await ctx.check_password(password, obj):
            raise HTTPException(422, " ".join(errors))
        await backend.set_password(ctx, obj, password)
        if not creating:
            obj.session_version += 1
            await revoke_user_sessions(ctx.db, obj.id)
    elif confirmation:
        raise HTTPException(422, "Passwords do not match")
    elif creating:
        obj.password_hash = UNUSABLE


async def _parse_role_ids(ctx: Context) -> set[int]:
    role_ids: set[int] = set()
    for value in ctx.form.getlist("roles"):
        if (
            not isinstance(value, str)
            or not value.isdecimal()
            or len(value) > 10
            or int(value) > 2**31 - 1
        ):
            raise HTTPException(422, "Invalid role selection.")
        role_ids.add(int(value))
    valid_ids = (
        set[int](await ctx.db.scalars(select(Role.id).where(Role.id.in_(role_ids))))
        if role_ids
        else set[int]()
    )
    if valid_ids != role_ids:
        raise HTTPException(422, "Invalid role selection.")
    return role_ids


async def save_user(ctx: Context, obj: User, *, creating: bool) -> None:
    history = inspect(obj).attrs.is_active.history
    sensitive = bool(ctx.text("password")) or any(
        inspect(obj).attrs[k].history.has_changes() for k in ("email", "username", "is_active")
    )
    if not creating:
        if obj.is_superuser and not ctx.user.is_superuser:
            raise HTTPException(403)
        if not obj.is_active and (
            obj.id == ctx.user.id
            or (
                obj.is_superuser
                and not await ctx.db.scalar(
                    select(User.id)
                    .where(User.id != obj.id, User.is_superuser, User.is_active)
                    .with_for_update()
                )
            )
        ):
            raise HTTPException(403)
    await _apply_user_password(ctx, obj, creating=creating)
    if not creating and not obj.is_active and history.deleted and history.deleted[0]:
        obj.session_version += 1
        await revoke_user_sessions(ctx.db, obj.id)
    role_ids = await _parse_role_ids(ctx)
    if not ctx.user.is_superuser:
        assigned = (
            set(await ctx.db.scalars(select(UserRole.role_id).where(UserRole.user_id == obj.id)))
            if not creating
            else set[int]()
        )
        changed: set[int] = (assigned ^ role_ids) | (
            assigned if not creating and sensitive else set[int]()
        )
        await check_roles(ctx, changed)
    ctx.memo[f"auth.user_roles.{id(obj)}"] = role_ids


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
    async with UnitOfWork.session(reg.database, "default") as db:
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


async def authenticate_request(ctx: Context) -> None:
    auth_header = ctx.request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        ctx.request.state.is_bearer = True
        if ctx.api_token is None and not await authenticate_bearer(ctx, auth_header[7:].strip()):
            raise HTTPException(
                401,
                gettext_noop("Invalid or expired API token"),
                headers={"WWW-Authenticate": "Bearer"},
            )
    elif not getattr(ctx.user, "id", None):
        await identify_session(ctx)


async def check_password(ctx: Context, password: str, user: User | None = None) -> list[str]:
    errors: list[str] = []
    for validator in ctx.reg.password_validators:
        try:
            await call(validator.validate, password, user)
        except PasswordError as error:
            errors.append(ctx.locale.gettext(error.message, **error.values))
    return errors


def _account_error(ctx: Context, name: str, message: str, **context: Any) -> Response:
    if wants_json(ctx.request) or ctx.hx:
        raise HTTPException(422, message)
    return HTMLResponse(
        ctx.render(name + ".html", error=ctx.locale.gettext(message), **context), 422
    )


def _token_dict(t: APIToken, raw: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": t.id,
        "name": t.name,
        "prefix": t.prefix,
        "expires_at": t.expires_at.isoformat() if t.expires_at else None,
    }
    if raw is not None:
        out["token"] = raw
    else:
        out["revoked"] = t.is_revoked
        out["last_used_at"] = t.last_used_at.isoformat() if t.last_used_at else None
    return out


async def _login_ep(ctx: Context) -> Response:
    if ctx.request.method != "POST":
        return HTMLResponse(ctx.render("login.html", error=None, username=""))
    if not any(b.password_form for b in ctx.reg.auth_backends):
        raise HTTPException(403)
    username = ctx.text("username")
    throttle(ctx, ("login", username), 8)
    throttle(ctx, "login_ip", 30)
    user = await authenticate_user(ctx, username, ctx.text("password"))
    if not user or not user.is_active:
        await audit_log(ctx, "login_failure", username=username)
        return _account_error(
            ctx, "login", gettext_noop("Invalid username or password"), username=username
        )
    return await login(
        ctx,
        user,
        ctx.params.get("next", ""),
        remember_me=ctx.text("remember_me") in ("1", "on", "true"),
    )


async def _logout_ep(ctx: Context) -> Response:
    if getattr(ctx.user, "id", None):
        await audit_log(ctx, "logout", user=ctx.user)
        ctx.user.session_version += 1
    if ctx.session is not None:
        ctx.session.clear()
    return ctx.redirect(ctx.url("login"))


async def _password_ep(ctx: Context) -> Response:
    ctx.build_navigation()
    backend = next((b for b in ctx.reg.auth_backends if b.can_change_password), None)
    if backend is None or not ctx.user.has_password:
        raise HTTPException(404)
    if ctx.request.method != "POST":
        return HTMLResponse(ctx.render("password.html", error=None))
    if not isinstance(ctx.user, User):
        raise HTTPException(404)
    throttle(ctx, "password", 8, user=True)
    user = ctx.user
    if not await backend.authenticate(ctx, user.username, ctx.text("old")):
        return _account_error(ctx, "password", gettext_noop("Current password is incorrect"))
    password = ctx.text("password")
    if errors := await ctx.check_password(password, user):
        return _account_error(ctx, "password", " ".join(errors))
    await backend.set_password(ctx, user, password)
    user.session_version += 1
    await revoke_user_sessions(ctx.db, user.id)
    await audit_log(ctx, "password_change", user=user)
    if ctx.session is not None:
        ctx.session.clear()
    return ctx.redirect(ctx.url("login"))


async def _forgot_password_ep(ctx: Context) -> Response:
    if ctx.request.method != "POST":
        return HTMLResponse(ctx.render("forgot_password.html", sent=False, message=None))
    throttle(ctx, "forgot_password", 8)
    await request_password_reset(ctx, ctx.text("identifier") or ctx.text("email"))
    msg = ctx.locale.gettext(
        "If an account matches that address, a password reset link has been sent."
    )
    return (
        JSONResponse({"detail": msg})
        if wants_json(ctx.request)
        else HTMLResponse(ctx.render("forgot_password.html", sent=True, message=msg))
    )


async def _reset_password_ep(ctx: Context) -> Response:
    raw_token = ctx.params.get("token", "") or ctx.text("token")
    if ctx.request.method != "POST":
        return HTMLResponse(ctx.render("reset_password.html", token=raw_token, error=None))
    new_pw, confirm_pw = ctx.text("password"), ctx.text("confirm_password")
    if confirm_pw and new_pw != confirm_pw:
        return _account_error(
            ctx, "reset_password", gettext_noop("Passwords do not match"), token=raw_token
        )
    ok, errors = await complete_password_reset(ctx, raw_token, new_pw)
    if not ok:
        return _account_error(ctx, "reset_password", " ".join(errors), token=raw_token)
    ctx.add_message("success", gettext_noop("Password reset successfully. Please sign in."))
    return ctx.redirect(ctx.url("login"))


async def _profile_ep(ctx: Context) -> Response:
    ctx.build_navigation()
    if ctx.request.method == "POST" and isinstance(ctx.user, User):
        lang, tz = ctx.text("language").strip(), ctx.text("timezone").strip()
        if lang and ctx.reg.localization.get(lang):
            ctx.user.language = lang
        elif lang == "":
            ctx.user.language = None
        if tz:
            ctx.user.timezone = tz
        ctx.add_message("success", gettext_noop("Profile updated."))
        return ctx.redirect(ctx.url("profile"))
    tokens = list(
        await ctx.db.scalars(
            select(APIToken)
            .where(APIToken.user_id == ctx.user.id, APIToken.revoked_at.is_(None))
            .order_by(APIToken.created_at.desc())
        )
    )
    return HTMLResponse(
        ctx.render("profile.html", tokens=tokens, locales=list(ctx.reg.localization.locales.keys()))
    )


async def _tokens_ep(ctx: Context) -> Response:
    ctx.build_navigation()
    user = ctx.require_user()
    created_raw: str | None = None
    if ctx.request.method == "POST":
        token_name = ctx.text("name").strip()
        if not token_name:
            raise HTTPException(422, gettext_noop("Token name is required."))
        expires_days = ctx.text("expires_days").strip()
        expires_at = (
            datetime.now(UTC) + timedelta(days=int(expires_days))
            if expires_days.isdecimal() and int(expires_days) > 0
            else None
        )
        raw_perms = [p for p in ctx.form.getlist("permissions") if isinstance(p, str) and p]
        token_obj, created_raw = await create_api_token(
            ctx, user, token_name, expires_at=expires_at, permissions=raw_perms or None
        )
        if wants_json(ctx.request):
            return JSONResponse(_token_dict(token_obj, created_raw), status_code=201)
    tokens = list(
        await ctx.db.scalars(
            select(APIToken).where(APIToken.user_id == user.id).order_by(APIToken.created_at.desc())
        )
    )
    if wants_json(ctx.request):
        return JSONResponse([_token_dict(t) for t in tokens])
    return HTMLResponse(
        ctx.render(
            "tokens.html",
            tokens=tokens,
            created_token=created_raw,
            available_permissions=sorted(ctx.reg.permissions),
        )
    )


async def _token_revoke_ep(ctx: Context) -> Response:
    if not await revoke_api_token(ctx, int(ctx.request.path_params["id"]), user=ctx.require_user()):
        raise HTTPException(404)
    return (
        JSONResponse({"revoked": True})
        if wants_json(ctx.request)
        else ctx.redirect(ctx.url("tokens"))
    )


class _AuthRoutable:
    def endpoints(self, reg: Registry) -> list[Endpoint]:
        gp = ("GET", "POST")
        eps = [
            Endpoint("/auth/login", "login", gp, _login_ep, None),
            Endpoint("/auth/logout", "logout", ("POST",), _logout_ep, LOGIN),
            Endpoint("/auth/password", "password", gp, _password_ep, LOGIN),
            Endpoint("/auth/profile", "profile", gp, _profile_ep, LOGIN),
            Endpoint("/auth/forgot-password", "forgot_password", gp, _forgot_password_ep, None),
            Endpoint("/auth/reset-password", "reset_password", gp, _reset_password_ep, None),
            Endpoint("/auth/tokens", "tokens", gp, _tokens_ep, LOGIN),
            Endpoint(
                "/auth/tokens/{id:int}/revoke", "token_revoke", ("POST",), _token_revoke_ep, LOGIN
            ),
        ]
        seen_paths = {e.path for e in eps}
        seen_names = {e.name for e in eps}
        for backend in reg.auth_backends:
            for ar in backend.routes():
                apath = "/auth/" + ar.path
                if (
                    not all(part and part not in (".", "..") for part in ar.path.split("/"))
                    or any(c in ar.path for c in "?#{}\\")
                    or not ar.methods
                    or not set(ar.methods) <= {"GET", "POST"}
                    or apath in seen_paths
                    or ar.name in seen_names
                ):
                    raise ValueError(f"Invalid or conflicting auth route: {apath}")
                seen_paths.add(apath)
                seen_names.add(ar.name)

                async def _wrap(
                    ctx: Context, _fn: Callable[[Context], Awaitable[Response]] = ar.handler
                ) -> Response:
                    ctx.db.info["written"] = True
                    return await _fn(ctx)

                eps.append(Endpoint(apath, ar.name, tuple(ar.methods), _wrap, None, csrf=ar.csrf))
        return eps


ROUTABLES = [_AuthRoutable()]
