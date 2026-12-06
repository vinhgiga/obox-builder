from dataclasses import dataclass

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from obox.core.principal import Principal


@dataclass(frozen=True, slots=True)
class Context:
    request: Request
    session: AsyncSession
    user: Principal | None
    csrf_token: str = ""

    @property
    def permissions(self) -> frozenset[str]:
        return self.user.permissions if self.user is not None else frozenset()

    def allows(self, permission: str) -> bool:
        return self.user is not None and self.user.has_perm(permission)
