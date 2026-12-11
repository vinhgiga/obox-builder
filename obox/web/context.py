from dataclasses import dataclass, field
from urllib.parse import quote

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from obox.apps.registry import ASSET_ROUTE, HOME_PATH, HOME_ROUTE, STATIC_ROUTE, Route
from obox.core.principal import Principal
from obox.web.i18n import Localizer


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

    def url_for(self, route: str | Route, /, **params: object) -> str:
        name = route.route_name if isinstance(route, Route) else route
        encoded = {
            key: quote(value, safe="") if isinstance(value, str) else value
            for key, value in params.items()
        }
        return self.request.url_for(name, **encoded).path

    def asset(self, filename: str, *, app: str | None = None) -> str:
        asset = quote(filename, safe="/")
        if app is None:
            return self.request.url_for(ASSET_ROUTE, asset=asset).path
        return self.request.url_for(STATIC_ROUTE, app=quote(app, safe=""), asset=asset).path

    @property
    def permissions(self) -> frozenset[str]:
        return self.user.permissions if self.user is not None else frozenset()

    def allows(self, permission: str) -> bool:
        return self.user is not None and self.user.has_perm(permission)
