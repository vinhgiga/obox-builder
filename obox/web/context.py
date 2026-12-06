from dataclasses import dataclass

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from obox.core.context import UserIdentity


@dataclass(frozen=True, slots=True)
class Context:
    request: Request
    session: AsyncSession
    user: UserIdentity | None
    permissions: frozenset[str]
    csrf_token: str = ""

    def allows(self, permission: str) -> bool:
        return self.user is not None and (self.user.superuser or permission in self.permissions)
