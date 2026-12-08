from functools import cache
from types import get_original_bases
from typing import TYPE_CHECKING, Any, ClassVar, Generic, cast, get_args, get_origin

from pydantic_settings import BaseSettings
from sqlalchemy import MetaData
from typing_extensions import TypeVar

from obox.views import FormView

if TYPE_CHECKING:
    from obox.apps.registry import Route
    from obox.conf import Settings
    from obox.contrib.analytics.views import Dashboard

SettingsT = TypeVar("SettingsT", bound=BaseSettings, default=BaseSettings)


@cache
def app_settings(cls: type[BaseSettings]) -> BaseSettings:
    return cls()


class AppConfig(Generic[SettingsT]):
    name: ClassVar[str]
    depends_on: ClassVar[list[str]] = []
    migration_metadata: ClassVar[MetaData | None] = None
    forms: ClassVar[list[tuple[str, type[FormView[Any]]]]] = []
    pages: ClassVar[list[type["Dashboard"]]] = []
    scripts: ClassVar[list[str]] = []
    styles: ClassVar[list[str]] = []

    def routes(self, settings: "Settings") -> list["Route"]:
        return []

    @classmethod
    def get_settings(cls) -> SettingsT:
        for base in cls.__mro__:
            for original in get_original_bases(base):
                if get_origin(original) is AppConfig:
                    args = get_args(original)
                    if args and isinstance(args[0], type) and issubclass(args[0], BaseSettings):
                        return cast(SettingsT, app_settings(args[0]))
        return cast(SettingsT, app_settings(BaseSettings))

    async def on_startup(self) -> None:
        pass

    async def on_shutdown(self) -> None:
        pass
