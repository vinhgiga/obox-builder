from obox.apps.config import AppConfig
from obox.apps.registry import Route
from obox.conf import Settings
from obox.contrib.auth.models import AuthBase
from obox.core.principal import SUPERUSER_PERMISSION

ADMIN_PATHS = {"admin_user": "/user", "admin_role": "/role"}


class AuthConfig(AppConfig):
    name = "obox.contrib.auth"
    migration_metadata = AuthBase.metadata

    def routes(self, settings: Settings) -> list[Route]:
        routes = [
            Route(method, path, surface, action, "", True)
            for method, path, surface, action in (
                ("GET", "/obox/auth/login", "html", "login"),
                ("POST", "/obox/auth/login", "html", "login"),
                ("POST", "/obox/auth/logout", "html", "logout"),
                ("GET", "/v0/auth/csrf", "api", "csrf"),
                ("POST", "/v0/auth/login", "api", "login"),
                ("POST", "/v0/auth/logout", "api", "logout"),
            )
        ]
        if settings.admin_enabled:
            routes.extend(
                Route(method, path, "html", action, SUPERUSER_PERMISSION)
                for action, path in ADMIN_PATHS.items()
                for method in ("GET", "POST")
            )
        return routes
