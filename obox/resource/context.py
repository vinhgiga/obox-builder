from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from obox.core.context import UserIdentity


class ResourceContext(Protocol):
    @property
    def session(self) -> AsyncSession: ...

    @property
    def user(self) -> UserIdentity | None: ...

    @property
    def permissions(self) -> frozenset[str]: ...

    def allows(self, permission: str) -> bool: ...
