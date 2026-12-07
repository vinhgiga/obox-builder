import os
import sys
from functools import cache
from importlib import import_module
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OBOX_", env_file=".env", extra="ignore")

    apps: list[str] = Field(default_factory=list)
    database_url: str = "sqlite+aiosqlite:///obox.sqlite3"
    admin_enabled: bool = False
    secure_cookies: bool = True
    session_seconds: int = Field(default=28800, gt=0)
    media_root: Path = Path("media")
    default_locale: str = "en"
    supported_locales: list[str] = Field(default_factory=list)
    timezone: str = "UTC"


@cache
def load_settings(module: str) -> Settings:
    cwd = str(Path.cwd())
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    source = import_module(module)
    cls = getattr(source, "Settings", None)
    if not isinstance(cls, type) or not issubclass(cls, Settings):
        raise TypeError(f"{module}.Settings must extend obox.conf.Settings")
    return cls()


class SettingsProxy:
    def get(self, module: str | None = None) -> Settings:
        return load_settings(module or os.getenv("OBOX_SETTINGS_MODULE", "settings"))

    def __getattr__(self, name: str) -> object:
        return getattr(self.get(), name)


settings = SettingsProxy()

__all__ = ["Settings", "settings"]
