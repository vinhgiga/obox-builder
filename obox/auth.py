from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from .core import Context, Registry
    from .db import Model
import asyncio
from datetime import datetime
from importlib import import_module

from pwdlib import PasswordHash
from pwdlib.exceptions import UnknownHashError
from sqlalchemy import select

from .db import Mapped, Model, col, fk, utcnow
from .views import CrudView, route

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


class AuthBackend:
    """Username/password backend. Authentication returns a persisted user or None.

    The framework enforces active status, throttling, CSRF, and session handling.
    Backends that do not support local password changes should leave
    ``can_change_password`` false.
    """

    can_change_password = False

    async def authenticate(self, ctx: Context, username: str, password: str) -> User | None:
        raise NotImplementedError

    async def set_password(self, ctx: Context, user: User, password: str) -> None:
        raise NotImplementedError

    async def get_or_create(self, ctx: Context, username: str, **fields: Any) -> User:
        user = await ctx.db.scalar(
            select(ctx.reg.user_model).where(ctx.reg.user_model.username == username)
        )
        if user is None:
            user = ctx.reg.user_model(
                username=username, password_hash=UNUSABLE, **fields
            )
            ctx.db.add(user)
            await ctx.db.flush()
        return user


class PasswordBackend(AuthBackend):
    """Authenticate users against their local password hash."""

    can_change_password = True

    async def authenticate(self, ctx: Context, username: str, password: str) -> User | None:
        user = await ctx.db.scalar(
            select(ctx.reg.user_model).where(ctx.reg.user_model.username == username)
        )
        encoded = user.password_hash if user else _DUMMY_HASH
        valid = await asyncio.to_thread(check_hash, password, encoded)
        return user if user and valid else None

    async def set_password(self, ctx: Context, user: User, password: str) -> None:
        user.password_hash = await asyncio.to_thread(passwords.hash, password)


class User(Model):
    __tablename__ = "obox_user"
    __public_fields__ = {"id", "username", "display_name"}
    username: Mapped[str] = col(unique=True)
    email: Mapped[str | None]
    display_name: Mapped[str]
    password_hash: Mapped[str] = col(hidden=True)
    is_active: Mapped[bool] = col(default=True)
    is_superuser: Mapped[bool] = col(default=False)
    session_version: Mapped[int] = col(default=1, hidden=True)
    created_at: Mapped[datetime] = col(default=utcnow, readonly=True)
    last_login_at: Mapped[datetime | None] = col(readonly=True)

    def __str__(self):
        return self.display_name


def get_user_model(path: str = "obox.auth.User") -> type[User]:
    model = import_string(path)
    if not isinstance(model, type) or not issubclass(model, User):
        raise ValueError("AUTH_USER_MODEL must extend obox.auth.User")
    return model


def fk_user(**kw: Any):
    return fk(User, **kw)


class Role(Model):
    __tablename__ = "obox_role"
    name: Mapped[str] = col(unique=True)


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


@route
class Users(CrudView):
    model = User
    actions = ("list", "read", "update")
    fields = ["username", "display_name", "email", "is_active"]


@route
class Roles(CrudView):
    model = Role


@route
class Grants(CrudView):
    model = RolePermission


@route
class Members(CrudView):
    model = UserRole


async def sync(reg: Registry):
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
                continue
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
