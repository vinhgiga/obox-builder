from collections.abc import Mapping
from typing import TYPE_CHECKING, ClassVar

from sqlalchemy.ext.asyncio import AsyncSession

from obox.apps.config import AppConfig
from obox.apps.routes import Route
from obox.conf import Settings
from obox.contrib.auth import authenticate, default_password_validator
from obox.contrib.auth.models import AuthBase, User
from obox.core.errors import RequestError
from obox.core.principal import SUPERUSER_PERMISSION, Principal

if TYPE_CHECKING:
    from obox.apps.registry import Registry

AUTH_APP = "obox.contrib.auth"
LOGIN_PATH = "/obox/auth/login"
LOGIN_ROUTE = "obox-login"
ADMIN_PATHS = {"admin_user": "/user", "admin_role": "/role"}
PROFILE_PATH = "/profile"
RESET_PATH = "/reset-password"
USER_PATH = ADMIN_PATHS["admin_user"] + "/{user_id}"


class AuthConfig(AppConfig):
    name = AUTH_APP
    bundled = True
    features = ["auth"]
    migration_metadata = AuthBase.metadata
    password_login: ClassVar[bool] = True
    login_template: ClassVar[str] = "obox/login.html"
    login_links: ClassVar[list[tuple[str, str]]] = []
    login_router: ClassVar[str | None] = None
    request_auth: ClassVar[str | None] = None
    logout_route: ClassVar[str | None] = None

    @property
    def password_login_enabled(self) -> bool:
        return self.password_login and self.request_auth is None

    @property
    def login_enabled(self) -> bool:
        return self.password_login_enabled or bool(self.login_links)

    async def authenticate_credentials(
        self, session: AsyncSession, credentials: Mapping[str, object]
    ) -> User | None:
        username, password = credentials.get("username"), credentials.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            raise RequestError(422, "INVALID_INPUT", "Username and password are required")
        return await authenticate(session, username, password)

    async def validate_password(self, password: str, *, username: str) -> str | None:
        return await default_password_validator(password, username=username)

    async def login_destination(self, session: AsyncSession, principal: Principal) -> str | None:
        return None

    def routes(self, settings: Settings) -> list[Route]:
        if self.name != AUTH_APP:
            raise ValueError(f"{self.__class__.__name__}: AuthConfig must configure {AUTH_APP}")
        routes = [Route("GET", "/v0/auth/csrf", "api", "csrf", "", True)]
        if self.login_enabled:
            routes.append(Route("GET", LOGIN_PATH, "html", "login", "", True, name=LOGIN_ROUTE))
        if self.password_login_enabled:
            routes.extend(
                [
                    Route("POST", LOGIN_PATH, "html", "login", "", True, name="obox-login-submit"),
                    Route("POST", "/v0/auth/login", "api", "login", "", True),
                ]
            )
        if self.request_auth is None:
            routes.extend(
                [
                    Route(
                        "POST", "/obox/auth/logout", "html", "logout", "", True, name="obox-logout"
                    ),
                    Route("POST", "/v0/auth/logout", "api", "logout", "", True),
                ]
            )
        routes.append(
            Route(
                "GET",
                PROFILE_PATH,
                "html",
                "profile",
                "",
                authenticated_only=True,
                name="obox-profile",
            )
        )
        if self.password_login_enabled:
            routes.append(
                Route(
                    "GET",
                    RESET_PATH,
                    "html",
                    "reset_password",
                    "",
                    authenticated_only=True,
                    name="obox-reset-password",
                )
            )
            routes.append(
                Route("POST", RESET_PATH, "html", "reset_password", "", authenticated_only=True)
            )
        if settings.admin_enabled:
            routes.extend(
                Route(
                    method,
                    path,
                    "html",
                    action,
                    SUPERUSER_PERMISSION,
                    name=f"obox-{action.replace('_', '-')}{'-submit' if method == 'POST' else ''}",
                )
                for action, path in ADMIN_PATHS.items()
                for method in ("GET", "POST")
            )
            routes.append(
                Route(
                    "GET",
                    USER_PATH,
                    "html",
                    "admin_user",
                    SUPERUSER_PERMISSION,
                    name="obox-admin-user-detail",
                )
            )
            reset_path = USER_PATH + RESET_PATH
            routes.extend(
                Route(
                    method,
                    reset_path,
                    "html",
                    "reset_password",
                    SUPERUSER_PERMISSION,
                    name="obox-admin-user-reset" if method == "GET" else "",
                )
                for method in ("GET", "POST")
            )
        return routes


def get_auth_config(registry: "Registry") -> AuthConfig | None:
    config = registry.auth_config
    if config is not None and not isinstance(config, AuthConfig):
        raise ValueError(f"{config.name}: auth routes require an AuthConfig")
    return config
