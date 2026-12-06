from dataclasses import dataclass

SUPERUSER_PERMISSION = "admin.auth.superuser"


def valid_permission(name: str) -> bool:
    parts = name.split(".")
    return len(parts) == 3 and all(part.isidentifier() for part in parts)


@dataclass(frozen=True, slots=True)
class Principal:
    id: int
    username: str
    is_superuser: bool = False
    permissions: frozenset[str] = frozenset()

    def has_perm(self, permission: str) -> bool:
        return valid_permission(permission) and (
            self.is_superuser
            or (permission != SUPERUSER_PERMISSION and permission in self.permissions)
        )
