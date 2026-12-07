from dataclasses import dataclass, field

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from obox.apps.registry import HOME_PATH
from obox.core.principal import Principal
from obox.web.i18n import Localizer

HOME_ROUTE = "obox-home"


def router_prefix(request: Request) -> str:
    return request.url_for(HOME_ROUTE).path.removesuffix(HOME_PATH)


@dataclass(frozen=True, slots=True)
class Context:
    request: Request
    session: AsyncSession
    user: Principal | None
    csrf_token: str = ""
    path_prefix: str = ""
    locale: Localizer = field(default_factory=Localizer)

    def url(self, path: str) -> str:
        return self.path_prefix + path

    @property
    def permissions(self) -> frozenset[str]:
        return self.user.permissions if self.user is not None else frozenset()

    def allows(self, permission: str) -> bool:
        return self.user is not None and self.user.has_perm(permission)
