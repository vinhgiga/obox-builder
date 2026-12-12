from functools import cache
from types import get_original_bases
from typing import TYPE_CHECKING, ClassVar, Generic, cast, get_args, get_origin

from pydantic_settings import BaseSettings
from sqlalchemy import MetaData
from typing_extensions import TypeVar

from obox.views import BaseView, HomeView

if TYPE_CHECKING:
    from obox.apps.registry import Registry
    from obox.apps.routes import ModelPage, ModelRoute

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
    routes: ClassVar[list[type[BaseView]]] = []
    home_view: ClassVar[type[HomeView]] = HomeView

    def model_routes(
        self,
        registry: "Registry",
        page: "ModelPage",
        action: str,
        base: str,
        surface: str,
        public: bool,
    ) -> list["ModelRoute"]:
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
