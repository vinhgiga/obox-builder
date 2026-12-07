from functools import cache
from types import get_original_bases
from typing import Any, ClassVar, Generic, cast, get_args, get_origin

from pydantic_settings import BaseSettings
from typing_extensions import TypeVar

from obox.views import FormView

SettingsT = TypeVar("SettingsT", bound=BaseSettings, default=BaseSettings)


@cache
def app_settings(cls: type[BaseSettings]) -> BaseSettings:
    return cls()


class AppConfig(Generic[SettingsT]):
    name: ClassVar[str]
    depends_on: ClassVar[list[str]] = []
    forms: ClassVar[list[tuple[str, type[FormView[Any]]]]] = []
    scripts: ClassVar[list[str]] = []
    styles: ClassVar[list[str]] = []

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
