from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from obox.db.base import NAMING


class AuthBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


user_roles = Table(
    "obox_user_role",
    AuthBase.metadata,
    Column("user_id", Integer, ForeignKey("obox_user.id", ondelete="CASCADE"), primary_key=True),
    Column("role_id", Integer, ForeignKey("obox_role.id", ondelete="CASCADE"), primary_key=True),
)

role_permissions = Table(
    "obox_role_permission",
    AuthBase.metadata,
    Column("role_id", Integer, ForeignKey("obox_role.id", ondelete="CASCADE"), primary_key=True),
    Column("permission", String(200), primary_key=True),
)


class User(AuthBase):
    __tablename__ = "obox_user"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(512))
    active: Mapped[bool] = mapped_column(default=True)
    superuser: Mapped[bool] = mapped_column(default=False)


class Role(AuthBase):
    __tablename__ = "obox_role"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150), unique=True)


class LoginSession(AuthBase):
    __tablename__ = "obox_login_session"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("obox_user.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    expires: Mapped[int] = mapped_column(index=True)
