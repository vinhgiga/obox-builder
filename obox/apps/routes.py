from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from obox.apps.config import AppConfig
from obox.core.names import url_slug
from obox.resource.meta import Resource
from obox.views import FormView, GridView, HomeView, IndexView, ModelView, Slot
from obox.widgets import Widget

HOME_PATH = "/obox"
HOME_ROUTE = "obox-home"
ASSET_ROUTE = "obox-assets"
STATIC_ROUTE = "obox-app-static"


@dataclass(slots=True)
class InstalledApp:
    config: AppConfig[Any]
    path: Path
    home_view: type[HomeView] = HomeView

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def label(self) -> str:
        return self.name.rsplit(".", 1)[-1]

    @property
    def slug(self) -> str:
        return url_slug(self.label)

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
    grids: dict[str, type[GridView[Any]]] = field(default_factory=dict[str, type[GridView[Any]]])
    slots: dict[str, dict[str, Slot]] = field(default_factory=dict[str, dict[str, Slot]])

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
    form: type[FormView[Any]] | None = None
    custom: str = ""
    app: InstalledApp | None = None
    index_view: type[IndexView] = IndexView
    dashboard: PageTitle | None = None
    authenticated_only: bool = False
    form_widgets: dict[str, Widget] = field(default_factory=dict[str, Widget], hash=False)
    name: str = ""

    @property
    def route_name(self) -> str:
        return self.name or f"{self.method.lower()}_{self.path}"


INDEX_ROUTE = Route("GET", HOME_PATH, "html", "index", "", True, name=HOME_ROUTE)
