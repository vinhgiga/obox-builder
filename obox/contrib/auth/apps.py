from obox.apps.config import AppConfig
from obox.apps.registry import Route
from obox.conf import Settings
from obox.contrib.auth.models import AuthBase
from obox.core.principal import SUPERUSER_PERMISSION


class AuthConfig(AppConfig):
    name = "obox.contrib.auth"
    migration_metadata = AuthBase.metadata

    def routes(self, settings: Settings) -> list[Route]:
        routes = [
            Route(method, path, surface, action, "", True)
            for method, path, surface, action in (
                ("GET", "/_obox/auth/login", "html", "login"),
                ("POST", "/_obox/auth/login", "html", "login"),
                ("POST", "/_obox/auth/logout", "html", "logout"),
                ("GET", "/v0/auth/csrf", "api", "csrf"),
                ("POST", "/v0/auth/login", "api", "login"),
                ("POST", "/v0/auth/logout", "api", "logout"),
            )
        ]
        if settings.admin_enabled:
            routes.extend(
                Route(method, "/_obox/admin", "html", "admin", SUPERUSER_PERMISSION)
                for method in ("GET", "POST")
            )
        return routes
