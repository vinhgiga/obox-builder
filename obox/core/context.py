from __future__ import annotations

import logging
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import urlencode

from sqlalchemy import Select, and_, delete, event, select, true, tuple_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import with_loader_criteria
from starlette.datastructures import FormData, QueryParams
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from obox.core.middleware import AuthMiddleware, CSRFMiddleware
from obox.core.pipeline import SAFE_METHODS, Endpoint, wants_json
from obox.core.plugins import LOGIN, AppConfig, RouteSpec, menu_groups
from obox.data.filters import encode, where
from obox.data.listing import DataSource
from obox.data.model import Model, SoftDeleteMixin, label, run_orphan_cleaners
from obox.data.service import get_service, scoped_models
from obox.infra import theme
from obox.infra.assets import route_url, static_url
from obox.infra.i18n import Localizer, gettext_noop
from obox.infra.runtime import LoginRequired, UnitOfWork, call, current
from obox.infra.sessions import SessionData

_actions_factory: Callable[[Context], Any] | None = None


def register_actions_factory(fn: Callable[[Context], Any]) -> None:
    global _actions_factory
    _actions_factory = fn


class Context:
    spec: RouteSpec
    base_queryset: Any = None
    queryset: Any = None
    obj: Any = None
    total: int | None = None
    readonly = False
    can_delete = True
    tabs: dict[str, list[tuple[str, list[RouteSpec]]]]
    queries: int = 0

    def __init__(
        self, reg: Any, db: AsyncSession | None = None, request: Request | None = None
    ) -> None:
        self.reg = reg
        self._db: AsyncSession | None = db
        self.owns_db: bool = db is None
        self.active_uow: UnitOfWork | None = None
        self._request = request
        self.settings, self.database = reg.settings, reg.database
        self.locale: Localizer = (
            getattr(request.state, "obox_locale", reg.localization.default)
            if request
            else reg.localization.default
        )
        self.session: SessionData | None = (
            cast("SessionData | None", request.scope.get("session"))
            if request and isinstance(request.scope.get("session"), SessionData)
            else None
        )
        self.user: Any = SimpleNamespace(id=None, is_superuser=False)
        self.api_token: Any = None
        self.token_restricted: bool = False
        self.grants: set[str] = set()
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._on_commit_callbacks: list[Callable[[], Any]] = []
        self.created: list[Path] = []
        self.removed: list[Path] = []
        self.created_storage_keys: list[str] = []
        self.removed_storage_keys: list[str] = []
        self.paths: dict[str, str] = {}
        self.memo: dict[Any, Any] = {}
        self.values = SimpleNamespace()
        self.elevated = False
        self.tabs = {}
        self.params = QueryParams()
        self.hx = self.fragment = False
        self.form = FormData()
        if request is not None:
            self.bind_request(request)
        if self._db is not None:
            event.listen(self._db.sync_session, "after_flush", self.collect)

    def bind_request(self, request: Request) -> None:
        self._request = request
        self.params = request.query_params
        self.hx = bool(request.headers.get("HX-Request"))
        self.fragment = (
            self.hx
            and not request.headers.get("HX-Boosted")
            and not request.headers.get("HX-History-Restore-Request")
        )

    @property
    def has_db(self) -> bool:
        return self._db is not None

    @property
    def db(self) -> AsyncSession:
        if self._db is None:
            session: AsyncSession = self.database.session()
            self._db = session
            self.owns_db = True
            event.listen(session.sync_session, "after_flush", self.collect)
        return self._db

    async def close_db(self) -> None:
        if self._db is not None and self.owns_db:
            await self._db.close()
            self._db = None

    def on_commit(self, callback: Callable[[], Any]) -> None:
        self._on_commit_callbacks.append(callback)

    def clear_on_commit(self) -> None:
        self._on_commit_callbacks.clear()

    async def run_on_commit(self) -> None:
        callbacks = list(self._on_commit_callbacks)
        self._on_commit_callbacks.clear()
        for cb in callbacks:
            await call(cb)

    def add_message(self, level: str, text: str) -> None:
        translated = self.locale.gettext(text)
        if self.session is not None:
            self.session.add_message(level, translated)
        self.emit("obox:toast", message=translated, color=level)

    def pop_messages(self) -> list[dict[str, str]]:
        return self.session.pop_messages() if self.session is not None else []

    @property
    def actions(self) -> Any:
        if _actions_factory is None:
            raise RuntimeError("UI actions factory not initialized")
        return _actions_factory(self)

    def view_instance[T](self, cls: type[T]) -> T:
        key = ("view", cls)
        if key not in self.memo:
            self.memo[key] = cls()
        return cast("T", self.memo[key])

    @property
    def has_request(self) -> bool:
        return self._request is not None

    @property
    def request(self) -> Request:
        if self._request is None:
            raise RuntimeError("No HTTP request")
        return self._request

    @property
    def app_config(self) -> type[AppConfig] | None:
        spec = getattr(self, "spec", None)
        app = (
            spec.name.split(".", 1)[0]
            if spec
            else next((name for name in self.reg.apps if name != "auth"), "auth")
        )
        return cast("type[AppConfig] | None", self.reg.apps.get(app))

    def text(self, name: str) -> str:
        value = self.form.get(name, "")
        if not isinstance(value, str):
            raise HTTPException(422, name)
        return value

    async def check_password(self, password: str, user: Any = None) -> list[str]:
        checker = getattr(self.reg, "check_password_hook", None)
        if checker is not None:
            return cast("list[str]", await checker(self, password, user))
        return []

    def now(self) -> datetime:
        return datetime.now(self.locale.timezone)

    def local(self, value: datetime) -> datetime:
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(
            self.locale.timezone
        )

    def today(self) -> date:
        return self.now().date()

    def has_perm(self, p: Any) -> bool:
        if type(p).__name__ == "AnyOf":
            return any(map(self.has_perm, p))
        if type(p).__name__ == "AllOf":
            return all(map(self.has_perm, p))
        if p is None or self.elevated:
            return True
        if not self.user.id:
            return False
        if p == LOGIN:
            return True
        if self.user.is_superuser and not self.token_restricted:
            return True
        return any(
            g == p or g == "*" or (g.endswith(".*") and p.startswith(g[:-1])) for g in self.grants
        )

    def unit_of_work(self, *, owns_db: bool | None = None) -> UnitOfWork:
        return UnitOfWork(self, owns_db=owns_db)

    async def authenticate(self) -> None:
        await AuthMiddleware.authenticate(self)

    async def verify_csrf(self, ep: Endpoint) -> None:
        if self.has_request and self.request.method not in SAFE_METHODS:
            await CSRFMiddleware.verify(self, required=ep.csrf)

    def require(self, p: Any, *, api: bool = False) -> None:
        if not self.has_perm(p):
            if not getattr(self.user, "id", None):
                if not api and self.has_request and not wants_json(self.request):
                    raise LoginRequired
                raise HTTPException(401, gettext_noop("Authentication required"))
            raise HTTPException(403)

    def require_user(self) -> Any:
        if not getattr(self.user, "id", None):
            raise HTTPException(403)
        return self.user

    def _scope_condition(self, m: type[Model], rule: Any) -> Any:
        if rule is None:
            return true()
        if isinstance(rule, Mapping):
            return where(m, rule, self)
        if isinstance(rule, Select):
            pk = sa_inspect(m).primary_key
            key = pk[0] if len(pk) == 1 else tuple_(*pk)
            return key.in_(rule.with_only_columns(*pk).correlate(None))
        return rule

    def scope(self, m: type[Model], *, include_deleted: bool = False) -> Any:
        if self.elevated:
            return true()
        clauses: list[Any] = []
        if (service_rule := get_service(m, ctx=self).scope(self.user)) is not None:
            clauses.append(self._scope_condition(m, service_rule))
        if issubclass(m, SoftDeleteMixin) and not include_deleted:
            clauses.append(m.deleted_at.is_(None))
        return and_(*clauses) if clauses else true()

    def apply_scope(self, stmt: Any, m: type[Model], *, include_deleted: bool = False) -> Any:
        if not self.elevated:
            stmt = stmt.where(self.scope(m, include_deleted=include_deleted))
            for target in self.reg.guarded | scoped_models():
                if target is not m:
                    stmt = stmt.options(
                        with_loader_criteria(target, self.scope(target), loader_only=True)
                    )
        return stmt

    def q(self, m: type[Model], *, include_deleted: bool = False) -> Any:
        return self.apply_scope(select(m), m, include_deleted=include_deleted)

    def source(self, m: type[Model], *, allowed: Sequence[str] = ()) -> DataSource:
        return DataSource(self, m, self.q(m), frozenset(allowed))

    def add(self, obj: Any) -> Any:
        self.db.add(obj)
        return obj

    async def delete(self, m: type[Model], clause: Any) -> Any:
        stmt = delete(m).where(self.scope(m), where(m, clause, self))
        result = await self.db.execute(stmt)
        keys = await self.db.run_sync(lambda s: run_orphan_cleaners(self.database, s))
        self.removed_storage_keys.extend(keys)
        return result

    @contextmanager
    def system(self) -> Generator[Context, None, None]:
        logging.getLogger(__name__).info("system context user=%s", self.user.id)
        old, self.elevated = self.elevated, True
        try:
            yield self
        finally:
            self.elevated = old

    def collect(self, session: Any, *args: Any) -> None:
        for verb, changes in (
            ("created", session.new),
            ("updated", session.dirty),
            ("deleted", session.deleted),
        ):
            for obj in changes:
                if verb == "updated" and not session.is_modified(obj, include_collections=False):
                    continue
                if not obj.__tablename__.startswith("obox_"):
                    self.emit(f"{label(obj.__class__)}.{obj.__resource__}.{verb}", obj=obj)

    async def notify(self) -> dict[str, Any]:
        topics: dict[str, Any] = {}
        batch = self.events
        for _ in range(8):
            if not batch:
                break
            self.events = []
            for name, payload in batch:
                topics[name] = {}
                if name == "obox:saved":
                    topics[name] = {
                        k: payload[k]
                        for k in ("next_url", "next_list", "redirect")
                        if payload.get(k)
                    }
                elif name == "obox:toast":
                    topics[name] = {
                        "message": payload.get("message", ""),
                        "color": payload.get("color", "success"),
                    }
                for handler in self.reg.handlers.get(name, []):
                    start = len(self.events)
                    try:
                        await call(handler, SimpleNamespace(name=name, **payload), self)
                        if self.has_db:
                            await UnitOfWork.commit_session(self.db)
                    except Exception:
                        if self.has_db:
                            await self.db.rollback()
                        del self.events[start:]
                        topics["obox:warning"] = {}
                        logging.getLogger(__name__).exception("Observer failed %s", name)
            batch = self.events
        if batch:
            logging.getLogger(__name__).warning("Event depth limit exceeded")
        if topics:
            topics["obox:event"] = {"names": list(topics)}
        return topics

    def emit(self, name: str, **payload: Any) -> None:
        self.events.append((name, payload))

    def toast(self, message: str, *, color: theme.Color = "success") -> None:
        self.emit("obox:toast", message=self.locale.gettext(message), color=color)

    def action_url(self, name: str) -> str:
        url = self.request.url
        base = url.path.split("/_a/")[0].split("/_c/")[0] + "/_a/" + name
        return base + ("?" + url.query if url.query else "")

    def component_url(
        self,
        name: str,
        *,
        options: bool = False,
        page: int | None = None,
        sort: str | None = None,
    ) -> str:
        url = self.request.url
        base_path = f"{url.path.split('/_c/')[0]}/_c/{name}{'/options' if options else ''}"
        updates = {
            k: v for k, v in ((f"{name}_page", page), (f"{name}_sort", sort)) if v is not None
        }
        if updates:
            url = url.include_query_params(**updates)
        return base_path + ("?" + url.query if url.query else "")

    def url(self, name: str, **kw: Any) -> str:
        if name in ("static", "project_static") and "path" in kw:
            resolved = self.static(str(kw.pop("path")))
            return resolved + (
                ("&" if "?" in resolved else "?") + urlencode(kw, doseq=True) if kw else ""
            )
        route_params: dict[str, tuple[str, ...]] = getattr(
            self.request.app.state, "route_params", {}
        )
        if name not in route_params:
            for r in self.request.app.routes:
                if getattr(r, "name", None) == name:
                    keys = tuple(cast("dict[str, Any]", getattr(r, "param_convertors", {})))
                    if hasattr(r, "app") and "path" not in keys:
                        keys = (*keys, "path")
                    route_params[name] = keys
                    break
        names = route_params.get(name, ("id", "path"))
        params = {k: kw.pop(k) for k in names if k in kw}
        if params:
            route = str(self.request.app.url_path_for(name, **params))
        else:
            if name not in self.paths:
                self.paths[name] = str(self.request.app.url_path_for(name))
            route = self.paths[name]
        if "where" in kw:
            kw["where"] = encode(kw["where"])
        url = route + ("?" + urlencode(kw, doseq=True) if kw else "")
        return route_url(self.request, name, url)

    def link(self, m: type[Model], action: str, pk: Any = None, **kw: Any) -> str | None:
        spec = self.reg.find(m, action)
        if not spec or not self.has_perm(spec.perm):
            return None
        return self.url(spec.name, **({"id": pk} if pk else {}), **kw)

    def related_route(self, m: type[Model], action: str) -> RouteSpec | None:
        mode = self.spec.action
        prefix = self.spec.name.rsplit(".", 1)[0] if self.spec.name.endswith("." + mode) else None
        if prefix is not None:
            spec = self.reg.routes.get(f"{prefix}.{action}") or (
                self.reg.routes.get(f"{prefix}.list") if action == "grid" else None
            )
        else:
            spec = self.reg.find(m, action)
        return (
            spec
            if (spec and spec.action == action and getattr(spec.view, "model", None) is m)
            else None
        )

    def static(self, path_str: str) -> str:
        root_path = self._request.scope.get("root_path", "") if self._request else ""
        return self.reg.static_resolver.url(path_str, root_path=root_path)

    def redirect(self, url: str) -> HTMLResponse | RedirectResponse:
        if self.hx and not self.request.headers.get("HX-Boosted"):
            return HTMLResponse("", headers={"HX-Redirect": url})
        return RedirectResponse(url, 303)

    def build_navigation(self) -> None:
        if "navigation_built" in self.memo:
            return
        self.tabs = {}
        for app, config in self.reg.apps.items():
            groups: list[tuple[str, list[RouteSpec]]] = []
            for menu_group in menu_groups(config):
                links = [
                    spec
                    for name in menu_group.routes
                    if name in self.reg.routes
                    and (
                        (spec := self.reg.routes[name]).action
                        in ("grid", "calendar", "analytics", "view")
                        or (
                            spec.handler is not None
                            and "GET" in spec.methods
                            and "{" not in spec.path
                        )
                    )
                    and self.has_perm(spec.perm)
                ]
                if links:
                    groups.append((menu_group.title, links))
            if groups:
                self.tabs[app] = groups
        for item in self.reg.plugin_menu_items:
            p_links = [
                spec
                for name in getattr(item, "routes", ())
                if name in self.reg.routes and self.has_perm((spec := self.reg.routes[name]).perm)
            ]
            if p_links:
                self.tabs.setdefault("_plugins", []).append(
                    (getattr(item, "title", "Plugins"), p_links)
                )
        self.memo["navigation_built"] = True

    def page_navigation(self) -> tuple[list[tuple[str, list[RouteSpec]]], list[RouteSpec]]:
        spec, v = self.spec, self.spec.view
        empty: list[RouteSpec] = []
        empty_tabs: list[tuple[str, list[RouteSpec]]] = []
        tabs = next(
            (t for t in self.tabs.values() if any(spec in links for _, links in t)),
            self.tabs.get(spec.name.split(".")[0], empty_tabs),
        )
        sidebar = next((links for _, links in tabs if spec in links), empty)
        if not sidebar and hasattr(v, "model"):
            sidebar = next(
                (
                    links
                    for _, links in tabs
                    if any(getattr(s.view, "model", None) == v.model for s in links)
                ),
                empty,
            )
        return tabs, sidebar

    def render_page(self, template: str, *, status_code: int = 200, **kw: Any) -> HTMLResponse:
        tabs, sidebar = self.page_navigation()
        return HTMLResponse(
            self.render(
                template,
                spec=self.spec,
                view=self.spec.view,
                tabs=tabs,
                sidebar=sidebar,
                fragment=self.fragment,
                parts=[],
                **kw,
            ),
            status_code=status_code,
        )

    def csrf_token(self) -> str:
        if self.session is not None:
            return str(self.session.get("csrf", ""))
        if self._request is not None and isinstance(
            raw := self._request.scope.get("session"), Mapping
        ):
            return str(cast("Mapping[str, Any]", raw).get("csrf", ""))
        return ""

    def render(self, template: str, **kw: Any) -> str:
        csrf_token = self.csrf_token()
        flash_messages = self.pop_messages() if not self.fragment else []
        return str(
            self.reg.env.get_template(template).render(
                ctx=self,
                request=self._request,
                user=self.user,
                menu=self.tabs,
                csrf=csrf_token,
                csrf_token=csrf_token,
                messages=flash_messages,
                static=self.static,
                url_for=self.url,
                static_url=partial(static_url, self._request) if self._request else self.static,
                _=self.locale.gettext,
                pgettext=self.locale.pgettext,
                ngettext=self.locale.ngettext,
                localize=self.locale.format,
                button_classes=theme.button_classes,
                badge_classes=theme.badge_classes,
                input_classes=theme.input_classes,
                **kw,
            )
        )


def url_for(name: str, **kwargs: Any) -> str:
    return cast("Context", current.get()).url(name, **kwargs)


def get_request() -> Request:
    return cast("Context", current.get()).request


def get_user() -> Any:
    return cast("Context", current.get()).user


def get_db() -> AsyncSession:
    return cast("Context", current.get()).db


def get_locale() -> Localizer:
    return cast("Context", current.get()).locale


def get_timezone() -> Any:
    return cast("Context", current.get()).locale.timezone


def on_commit(callback: Callable[[], Any]) -> None:
    cast("Context", current.get()).on_commit(callback)


def add_message(level: str, text: str) -> None:
    cast("Context", current.get()).add_message(level, text)
