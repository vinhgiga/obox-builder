from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from obox.apps.config import AppConfig
from obox.core.names import url_slug
from obox.resource.meta import Resource
from obox.views import BaseView, ModelView, PageView, Slot
from obox.widgets import Widget

HOME_PATH = "/obox"
HOME_ROUTE = "obox-home"
OBOX_STATIC_ROUTE = "obox:static"


@dataclass(slots=True)
class InstalledApp:
    config: AppConfig[Any]
    path: Path
    package: str
    navigation: list[list[Route]] = field(default_factory=list[list["Route"]], repr=False)

    @property
    def name(self) -> str:
        return self.config.name or self.package.rsplit(".", 1)[-1]

    @property
    def slug(self) -> str:
        return url_slug(self.name)

    @property
    def home_path(self) -> str:
        return f"{HOME_PATH}/apps/{self.slug}"

    def page_path(self, name: str) -> str:
        return f"/{self.slug}/{url_slug(name)}"


@dataclass(slots=True)
class ModelPage:
    app: InstalledApp
    view: type[ModelView[Any]]
    resource: Resource
    name: str
    routes: list[ModelRoute] = field(default_factory=list["ModelRoute"], repr=False)
    slots: dict[str, Slot] = field(default_factory=dict[str, Slot])

    @property
    def path(self) -> str:
        return self.app.page_path(self.name)


class PageTitle(Protocol):
    @property
    def title(self) -> str: ...


@dataclass(frozen=True, slots=True)
class Route:
    method: str
    path: str
    surface: str
    action: str
    permission: str
    public: bool = False
    app: InstalledApp | None = None
    authenticated_only: bool = False
    name: str = ""
    target: type[BaseView] | PageTitle | None = None

    @property
    def route_name(self) -> str:
        return self.name or route_name(self.method, self.path)


@dataclass(frozen=True, slots=True)
class BoundView:
    view: type[PageView]
    resource: Resource
    path: str
    grid: str = ""
    where: dict[str, Any] = field(default_factory=dict[str, Any], hash=False)
    widgets: dict[str, Widget] = field(default_factory=dict[str, Widget], hash=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRoute(Route):
    page: ModelPage
    screen: BoundView | None = None
    custom: str = ""

    @property
    def resource(self) -> Resource:
        return self.screen.resource if self.screen is not None else self.page.resource


def route_name(method: str, path: str) -> str:
    return f"{method.lower()}_{path}"


INDEX_ROUTE = Route("GET", HOME_PATH, "html", "index", "", True, name=HOME_ROUTE)
