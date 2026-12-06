from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from obox.core.principal import Principal


class ResourceContext(Protocol):
    @property
    def session(self) -> AsyncSession: ...

    @property
    def user(self) -> Principal | None: ...

    @property
    def permissions(self) -> frozenset[str]: ...

    def allows(self, permission: str) -> bool: ...
