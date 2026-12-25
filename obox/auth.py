from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from .core import Context, Registry
    from .db import Model
import asyncio
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from importlib import import_module
from urllib.parse import urlsplit

from fastapi import HTTPException
from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from sqlalchemy import delete, inspect, select
from starlette.responses import Response

from .db import Mapped, Model, col, fk, utcnow
from .ui import Link
from .views import (
    AppConfig,
    CreateView,
    DeleteView,
    DetailView,
    GridView,
    Tab,
    UpdateView,
    route,
)

passwords = PasswordHash.recommended()
UNUSABLE = "!"
_DUMMY_HASH = passwords.hash("obox-dummy-password")


def import_string(path: str) -> Any:
    module, separator, name = path.rpartition(".")
    if not separator or not module or not name:
        raise ValueError(f"Invalid dotted path {path!r}")
    return getattr(import_module(module), name)


def build(spec: str | dict[str, Any]) -> Any:
    raw_spec: Any = spec
    if isinstance(raw_spec, str):
        name, options = raw_spec, {}
    elif isinstance(raw_spec, dict):
        spec_dict = cast("dict[str, Any]", raw_spec)
        name = spec_dict.get("NAME")
        options = spec_dict.get("OPTIONS", {})
        if not isinstance(name, str) or not isinstance(options, dict):
            raise ValueError(f"Invalid auth component specification {spec!r}")
    else:
        raise ValueError(f"Invalid auth component specification {spec!r}")
    try:
        component = import_string(name)
        return component(**options)
    except (ImportError, AttributeError, TypeError) as error:
        raise ValueError(f"Invalid auth component {name!r}") from error


class PasswordError(ValueError):
    def __init__(self, message: str, **values: object):
        super().__init__(message)
        self.message, self.values = message, values


class PasswordValidator(Protocol):
    def validate(self, password: str, user: User | None) -> Any: ...


class MinLength:
    def __init__(self, min_length: int = 8):
        self.min_length = min_length

    def validate(self, password: str, user: User | None) -> None:
        if len(password) < self.min_length:
            raise PasswordError(
                "Password must be at least {min_length} characters.", min_length=self.min_length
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


async def login(ctx: Context, user: User, next_url: str = "") -> Response:
    from .web import redirect

    if not user.is_active or not user.id:
        raise HTTPException(403)
    user.last_login_at = utcnow()
    now = time.time()
    session = ctx.request.session
    ctx.memo["signed_in"] = True
    session.clear()
    session.update(
        uid=user.id,
        version=user.session_version,
        start=now,
        active=now,
        csrf=secrets.token_urlsafe(),
    )
    if (
        not next_url.startswith("/")
        or next_url.startswith("//")
        or "\\" in next_url
        or any(ord(c) < 32 for c in next_url)
        or urlsplit(next_url).netloc
    ):
        next_url = ctx.url("home")
    return redirect(ctx, next_url)


class AuthBackend:
    """Username/password backend. Authentication returns a persisted user or None.

    The framework enforces active status, throttling, CSRF, and session handling.
    Backends that do not support local password changes should leave
    ``can_change_password`` false.
    """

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
        user = await ctx.db.scalar(select(User).where(User.username == username))
        if user is not None and user.has_password:
            return None
        if user is None:
            user = User(username=username, password_hash=UNUSABLE, **fields)
            ctx.db.add(user)
            await ctx.db.flush()
        return user


class PasswordBackend(AuthBackend):
    """Authenticate users against their local password hash."""

    can_change_password = True

    async def authenticate(self, ctx: Context, username: str, password: str) -> User | None:
        user = await ctx.db.scalar(select(User).where(User.username == username))
        encoded = user.password_hash if user else _DUMMY_HASH
        valid = await asyncio.to_thread(check_hash, password, encoded)
        return user if user and valid else None

    async def set_password(self, ctx: Context, user: User, password: str) -> None:
        user.password_hash = await asyncio.to_thread(passwords.hash, password)


class User(Model):
    __tablename__ = "obox_user"
    __public_fields__ = {"id", "username", "display_name"}
    username: Mapped[str] = col(label="Username", unique=True)
    email: Mapped[str | None] = col(label="Email")
    display_name: Mapped[str] = col(label="Display name")
    password_hash: Mapped[str] = col(hidden=True)
    is_active: Mapped[bool] = col(label="Active", default=True)
    is_superuser: Mapped[bool] = col(label="Superuser", default=False)
    session_version: Mapped[int] = col(default=1, hidden=True)
    created_at: Mapped[datetime] = col(default=utcnow, readonly=True)
    last_login_at: Mapped[datetime | None] = col(readonly=True)

    def __str__(self):
        return self.display_name

    @property
    def has_password(self) -> bool:
        return self.password_hash != UNUSABLE


def fk_user(**kw: Any):
    return fk(User, **kw)


class Role(Model):
    __tablename__ = "obox_role"
    name: Mapped[str] = col(label="Role name", unique=True)


class Permission(Model):
    __tablename__ = "obox_permission"
    code: Mapped[str] = col(unique=True)

    def __str__(self):
        return self.code


class UserRole(Model):
    __tablename__ = "obox_user_role"
    user_id: Mapped[int] = fk_user(ondelete="CASCADE")
    role_id: Mapped[int] = fk(Role, ondelete="CASCADE")


class RolePermission(Model):
    __tablename__ = "obox_role_permission"
    role_id: Mapped[int] = fk(Role, ondelete="CASCADE")
    permission_id: Mapped[int] = fk(Permission, ondelete="CASCADE")


@route()
class Users(GridView):
    label = "Users"
    model = User
    fields = ["username", "display_name", "email", "is_active", "is_superuser"]
    search = ["username", "display_name", "email"]
    labels = {
        "username": "Username",
        "display_name": "Display name",
        "email": "Email",
        "is_active": "Active",
        "is_superuser": "Superuser",
    }


@route()
class UserRead(DetailView):
    label = "User"
    model = User
    fields = ["username", "display_name", "email", "is_active", "is_superuser"]


@route()
class UserCreate(CreateView):
    label = "User"
    model = User
    fields = ["username", "display_name", "email", "is_active"]
    template_name = "user_admin.html"

    @staticmethod
    async def context(ctx: Context, queryset: Any) -> dict[str, Any]:
        return await user_context(ctx, ctx.obj)

    @staticmethod
    async def clean(ctx: Context, obj: User):
        await save_user(ctx, obj, creating=True)

    @staticmethod
    async def after_create(ctx: Context, obj: User):
        await save_user_roles(ctx, obj)


@route()
class UserUpdate(UpdateView):
    label = "User"
    model = User
    fields = ["is_superuser", "username", "display_name", "email", "is_active"]
    readonly_fields = ["is_superuser"]
    template_name = "user_admin.html"
    labels = {"is_superuser": "Superuser"}

    @staticmethod
    async def context(ctx: Context, queryset: Any) -> dict[str, Any]:
        return await user_context(ctx, ctx.obj)

    @staticmethod
    async def clean(ctx: Context, obj: User):
        await save_user(ctx, obj, creating=False)

    @staticmethod
    async def after_update(ctx: Context, obj: User):
        await save_user_roles(ctx, obj)


@route()
class Roles(GridView):
    label = "Roles"
    model = Role
    fields = ["name"]
    search = ["name"]
    labels = {"name": "Role name"}
    row_actions = [Link("auth.role.delete", label="Delete", perm="auth.role.delete")]


@route()
class RoleRead(DetailView):
    label = "Role"
    model = Role
    fields = ["name"]


@route()
class RoleCreate(CreateView):
    label = "Role"
    model = Role
    fields = ["name"]
    template_name = "role_admin.html"

    @staticmethod
    async def context(ctx: Context, queryset: Any) -> dict[str, Any]:
        return await role_context(ctx, ctx.obj)

    @staticmethod
    async def clean(ctx: Context, obj: Role):
        await queue_role_permissions(ctx, obj)

    @staticmethod
    async def after_create(ctx: Context, obj: Role):
        await save_role_permissions(ctx, obj)


@route()
class RoleUpdate(UpdateView):
    label = "Role"
    model = Role
    fields = ["name"]
    template_name = "role_admin.html"

    @staticmethod
    async def context(ctx: Context, queryset: Any) -> dict[str, Any]:
        return await role_context(ctx, ctx.obj)

    @staticmethod
    async def clean(ctx: Context, obj: Role):
        await queue_role_permissions(ctx, obj)

    @staticmethod
    async def after_update(ctx: Context, obj: Role):
        await save_role_permissions(ctx, obj)


@route()
class RoleDelete(DeleteView):
    @staticmethod
    async def before_delete(ctx: Context, obj: Role):
        await check_roles(ctx, {obj.id})

    label = "Role"
    model = Role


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


async def save_user(ctx: Context, obj: User, *, creating: bool):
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
    elif confirmation:
        raise HTTPException(422, "Passwords do not match")
    elif creating:
        obj.password_hash = UNUSABLE

    if not creating and not obj.is_active and history.deleted and history.deleted[0]:
        obj.session_version += 1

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


async def check_roles(ctx: Context, ids: set[int]):
    if ids:
        for code in await ctx.db.scalars(
            select(Permission.code).join(RolePermission).where(RolePermission.role_id.in_(ids))
        ):
            ctx.require(code)


async def save_user_roles(ctx: Context, obj: User):
    role_ids = ctx.memo.pop("auth.user_roles." + str(id(obj)), set())
    await ctx.db.execute(delete(UserRole).where(UserRole.user_id == obj.id))
    ctx.db.add_all(UserRole(user_id=obj.id, role_id=role_id) for role_id in role_ids)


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


async def queue_role_permissions(ctx: Context, obj: Role):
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


async def save_role_permissions(ctx: Context, obj: Role):
    selected = ctx.memo.pop("auth.role_permissions." + str(id(obj)), set())
    permission_ids: set[int] = set[int](
        await ctx.db.scalars(select(Permission.id).where(Permission.code.in_(selected)))
    )
    await ctx.db.execute(delete(RolePermission).where(RolePermission.role_id == obj.id))
    ctx.db.add_all(
        RolePermission(role_id=obj.id, permission_id=permission_id)
        for permission_id in permission_ids
    )


class AuthConfig(AppConfig):
    tabs = [
        Tab("Users", ["auth.user.list"]),
        Tab("Roles", ["auth.role.list"]),
    ]


async def sync(reg: Registry, *, reapply: bool = False):
    async with reg.database.session() as db:
        perms = {p.code: p for p in await db.scalars(select(Permission))}
        roles = {r.name: r for r in await db.scalars(select(Role))}
        defaults = {"admin": ["*"], **reg.settings.ROLES}
        for code in reg.permissions.union(*defaults.values()):
            if code not in perms:
                perms[code] = Permission(code=code)
                db.add(perms[code])
        for name, codes in defaults.items():
            if name in roles:
                if not reapply:
                    continue
                role = roles[name]
                await db.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
            else:
                role = Role(name=name)
                db.add(role)
            await db.flush()
            for code in codes:
                db.add(RolePermission(role_id=role.id, permission_id=perms[code].id))
        await db.commit()


class AllOf(tuple[Any, ...]):
    def __new__(cls, *codes: Any):
        return super().__new__(cls, codes)


class AnyOf(AllOf):
    pass


LOGIN = "login"


def policy(model: type[Model]):
    def register(cls: Any):
        model._policy = cls()
        return cls

    return register
