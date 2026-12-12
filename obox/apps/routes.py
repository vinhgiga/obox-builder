from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from obox.apps.config import AppConfig
from obox.core.names import url_slug
from obox.resource.meta import Resource
from obox.views import BaseView, FormView, GridView, IndexView, ModelView, PageView, Slot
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
    grids: dict[str, type[GridView]] = field(default_factory=dict[str, type[GridView]])
    routes: list[Route] = field(default_factory=list["Route"], repr=False)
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
    page: ModelPage | None = None
    grid: str = ""
    where: dict[str, Any] = field(default_factory=dict[str, Any], hash=False)
    form: type[FormView] | None = None
    html_view: type[PageView] | None = None
    bound: Resource | None = None
    custom: str = ""
    app: InstalledApp | None = None
    index_view: type[IndexView] = IndexView
    dashboard: PageTitle | None = None
    authenticated_only: bool = False
    form_widgets: dict[str, Widget] = field(default_factory=dict[str, Widget], hash=False)
    name: str = ""
    template_view: type[BaseView] | None = None

    @property
    def submit(self) -> Route:
        if self.page is None:
            raise ValueError("Expected a model page")
        return next(
            r
            for r in self.page.routes
            if r.method == "POST"
            and r.action == self.action
            and r.grid == self.grid
            and r.surface == "html"
        )

    @property
    def route_name(self) -> str:
        return self.name or f"{self.method.lower()}_{self.path}"


INDEX_ROUTE = Route("GET", HOME_PATH, "html", "index", "", True, name=HOME_ROUTE)
