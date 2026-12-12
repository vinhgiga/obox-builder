from functools import cache
from types import get_original_bases
from typing import TYPE_CHECKING, Any, ClassVar, Generic, cast, get_args, get_origin

from pydantic_settings import BaseSettings
from sqlalchemy import MetaData
from typing_extensions import TypeVar

from obox.views import AppPage, FormView, HomeView, ModelView

if TYPE_CHECKING:
    from obox.apps.registry import Registry
    from obox.apps.routes import InstalledApp, ModelPage, Route
    from obox.conf import Settings

SettingsT = TypeVar("SettingsT", bound=BaseSettings, default=BaseSettings)


@cache
def app_settings(cls: type[BaseSettings]) -> BaseSettings:
    return cls()


class AppConfig(Generic[SettingsT]):
    name: ClassVar[str] = ""
    bundled: ClassVar[bool] = False
    depends_on: ClassVar[list[str]] = []
    model_actions: ClassVar[list[str]] = []
    migration_metadata: ClassVar[MetaData | None] = None
    routes: ClassVar[list[type[ModelView[Any] | AppPage | FormView]]] = []
    home_view: ClassVar[type[HomeView]] = HomeView
    scripts: ClassVar[list[str]] = []
    styles: ClassVar[list[str]] = []

    def extra_routes(self, settings: "Settings") -> list["Route"]:
        return []

    def page_routes(
        self, registry: "Registry", app: "InstalledApp", view: type[AppPage]
    ) -> list["Route"]:
        raise ValueError(f"{app.name}: {self.name} cannot register {view.__name__}")

    def model_routes(
        self,
        registry: "Registry",
        page: "ModelPage",
        action: str,
        base: str,
        surface: str,
        public: bool,
    ) -> list["Route"]:
        raise ValueError(f"{page.resource.key}: {self.name} cannot register {action}")

    @classmethod
    def get_settings(cls) -> SettingsT:
        for base in cls.__mro__:
            for original in get_original_bases(base):
                if get_origin(original) is AppConfig:
                    args = get_args(original)
                    if args and isinstance(args[0], type) and issubclass(args[0], BaseSettings):
                        return cast(SettingsT, app_settings(args[0]))
        return cast(SettingsT, app_settings(BaseSettings))

    async def startup(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass
