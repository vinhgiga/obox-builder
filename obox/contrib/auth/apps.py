from typing import TYPE_CHECKING

from obox.apps.config import AppConfig
from obox.apps.routes import InstalledApp, Route
from obox.contrib.auth.models import AuthBase
from obox.core.principal import SUPERUSER_PERMISSION
from obox.views import BaseView

if TYPE_CHECKING:
    from obox.apps.registry import Registry

AUTH_APP = "auth"
LOGIN_PATH = "/obox/auth/login"
LOGIN_ROUTE = "obox-login"
ADMIN_PATHS = {"admin_user": "/user", "admin_role": "/role"}
PROFILE_PATH = "/profile"
RESET_PATH = "/reset-password"
USER_PATH = ADMIN_PATHS["admin_user"] + "/{user_id}"


class _AuthRoutes(BaseView):
    @classmethod
    def bind_routes(cls, registry: "Registry", app: InstalledApp) -> list[Route]:
        routes = [
            Route("GET", "/v0/auth/csrf", "api", "csrf", "", True),
            Route("GET", LOGIN_PATH, "html", "login", "", True, name=LOGIN_ROUTE),
            Route("POST", LOGIN_PATH, "html", "login", "", True, name="obox-login-submit"),
            Route("POST", "/v0/auth/login", "api", "login", "", True),
            Route("POST", "/obox/auth/logout", "html", "logout", "", True, name="obox-logout"),
            Route("POST", "/v0/auth/logout", "api", "logout", "", True),
            Route(
                "GET",
                PROFILE_PATH,
                "html",
                "profile",
                "",
                authenticated_only=True,
                name="obox-profile",
            ),
            Route(
                "GET",
                RESET_PATH,
                "html",
                "reset_password",
                "",
                authenticated_only=True,
                name="obox-reset-password",
            ),
            Route("POST", RESET_PATH, "html", "reset_password", "", authenticated_only=True),
        ]
        if registry.settings.admin_enabled:
            admin = [
                (
                    method,
                    path,
                    action,
                    f"obox-{action.replace('_', '-')}{'-submit' if method == 'POST' else ''}",
                )
                for action, path in ADMIN_PATHS.items()
                for method in ("GET", "POST")
            ]
            admin.extend(
                [
                    ("GET", USER_PATH, "admin_user", "obox-admin-user-detail"),
                    ("GET", USER_PATH + RESET_PATH, "reset_password", "obox-admin-user-reset"),
                    ("POST", USER_PATH + RESET_PATH, "reset_password", ""),
                ]
            )
            routes.extend(
                Route(method, path, "html", action, SUPERUSER_PERMISSION, name=name)
                for method, path, action, name in admin
            )
        return routes


class AuthConfig(AppConfig):
    name = AUTH_APP
    bundled = True
    migration_metadata = AuthBase.metadata
    routes = [_AuthRoutes]
