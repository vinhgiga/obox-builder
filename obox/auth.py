from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import Registry
    from .db import Model
from datetime import datetime
from importlib import import_module

from pwdlib import PasswordHash
from sqlalchemy import select

from .db import Mapped, Model, col, fk, utcnow
from .views import CrudView, route

passwords = PasswordHash.recommended()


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
    module, name = path.rsplit(".", 1)
    model = getattr(import_module(module), name)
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
