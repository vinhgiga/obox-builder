import re
from dataclasses import dataclass

IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")


def snake_case(name: str) -> str:
    name = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def url_slug(name: str) -> str:
    return name.replace("_", "-")


@dataclass(frozen=True, slots=True)
class ResourceName:
    service: str
    name: str

    @property
    def key(self) -> str:
        return f"{self.service}.{self.name}"

    def permission(self, action: str) -> str:
        return f"{self.key}.{action}"
