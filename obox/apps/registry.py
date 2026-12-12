import ast
import re
from importlib import import_module
from importlib.util import find_spec, resolve_name
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol, cast, runtime_checkable

from sqlalchemy.orm import configure_mappers

from obox.apps.config import AppConfig
from obox.apps.routes import (
    HOME_PATH,
    HOME_ROUTE,
    INDEX_ROUTE,
    OBOX_STATIC_ROUTE,
    InstalledApp,
    ModelPage,
    Route,
)
from obox.conf import Settings
from obox.core.errors import forbidden
from obox.core.names import IDENTIFIER, ResourceName, snake_case, url_slug
from obox.core.principal import SUPERUSER_PERMISSION, valid_permission
from obox.db import Base
from obox.db.types import field_name, model_argument
from obox.query.compiler import kind_of
from obox.query.state import is_array, is_object
from obox.resource import ModelResource
from obox.resource.context import ResourceContext
from obox.resource.meta import Resource
from obox.schema import Schema
from obox.views import (
    Action,
    BaseView,
    CreateView,
    DeleteView,
    DetailView,
    FormView,
    GridView,
    ModelView,
    PageView,
    Slot,
    UpdateView,
)

__all__ = [
    "HOME_PATH",
    "HOME_ROUTE",
    "INDEX_ROUTE",
    "OBOX_STATIC_ROUTE",
    "InstalledApp",
    "ModelPage",
    "Registry",
    "Route",
]

HTML = {
    "grid": GridView,
    "detail": DetailView,
    "create": CreateView,
    "update": UpdateView,
    "delete": DeleteView,
}
API = {
    "list": ("GET", ""),
    "read": ("GET", "/{item_id}"),
    "create": ("POST", ""),
    "update": ("PATCH", "/{item_id}"),
    "delete": ("DELETE", "/{item_id}"),
}
ACTIONS = set(API) | {"query"}
PUBLIC = {"list", "read", "query", "create"}
SLUG = re.compile(r"[a-z][a-z0-9_-]*")


def optional_module(name: str) -> ModuleType | None:
    return import_module(name) if find_spec(name) else None


def load_app_config(entry: str) -> InstalledApp:
    package = import_module(entry)
    module = import_module(f"{entry}.apps")
    configs: list[type[AppConfig[Any]]] = [
        c
        for c in vars(module).values()
        if isinstance(c, type) and issubclass(c, AppConfig) and c.__module__ == module.__name__
    ]
    if len(configs) != 1 or not package.__file__:
        raise ValueError(f"{entry}: expected exactly one AppConfig in apps.py")
    return InstalledApp(configs[0](), Path(package.__file__).parent, entry)


@runtime_checkable
class _RouteBinding(Protocol):
    @classmethod
    def bind_routes(cls, registry: "Registry", app: InstalledApp) -> list[Route]: ...


class Registry:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.apps = self.load_apps(settings.apps)
        configs = {app.name: app.config for app in self.apps}
        self.model_actions: dict[str, AppConfig[Any]] = {}
        for config in configs.values():
            for action in config.model_actions:
                if action in ACTIONS or action in self.model_actions:
                    raise ValueError(f"Duplicate model action {action}")
                self.model_actions[action] = config
        self.auth_enabled = "auth" in configs
        self.history_enabled = "history" in configs
        self.files_enabled = "files" in configs
        self.comments_enabled = "comments" in configs
        if settings.admin_enabled and not self.auth_enabled:
            raise ValueError("admin_enabled requires an auth provider in Settings.apps")
        self.pages: list[ModelPage] = []
        self.by_model: dict[type[Base], list[ModelPage]] = {}
        self.routes: list[Route] = []
        self.warnings: list[str] = []
        self._route_shapes: set[tuple[str, str]] = set()
        for app in self.apps:
            optional_module(f"{app.package}.models")
        configure_mappers()
        if any(table.name.startswith("obox_") for table in Base.metadata.tables.values()):
            raise ValueError("Table prefix obox_ is reserved for framework tables")
        for app in self.apps:
            for view in cast("list[object]", app.config.routes):
                if not isinstance(view, type) or not issubclass(view, BaseView):
                    raise ValueError(f"{app.name}: invalid route declaration {view!r}")
                if issubclass(view, ModelView):
                    self.add_page(app, cast(type[ModelView[Any]], view))
        self.validate_fields()
        self.check_imports()
        for page in self.pages:
            for enabled, feature in [
                (bool(page.resource.attachments), "files"),
                (bool(page.resource.history), "history"),
                (page.resource.config.comments, "comments"),
            ]:
                if enabled and feature not in configs:
                    raise ValueError(
                        f"{page.resource.key}: {feature} requires a provider in Settings.apps"
                    )
            self.add_page_routes(page)
        for route in self.routes:
            if (
                route.page
                and route.method in {"POST", "PATCH", "DELETE"}
                and route.action in {"create", "update", "delete"}
            ):
                resource = route.bound or route.page.resource
                for name, schema in resource.inlines(route.action).items():
                    relation = resource.relations[name].relation
                    if relation is not None:
                        target = self.relation(relation.mapper.class_).resource
                        resource.inline_fields(name, schema, target, route.action)
        for app in self.apps:
            pages = {p.view: p for p in self.pages if p.app is app}
            for view in app.config.routes:
                if issubclass(view, ModelView):
                    routes = [
                        r
                        for r in pages[view].routes
                        if r.method == "GET"
                        and (r.action == "list" or (r.surface == "html" and r.action == "create"))
                    ]
                    routes.sort(key=lambda r: (r.surface != "html", r.action != "list"))
                else:
                    if issubclass(view, FormView):
                        routes = self.form_routes(app, view)
                    elif issubclass(view, _RouteBinding):
                        routes = view.bind_routes(self, app)
                    else:
                        routes = [self.template_route(app, view)]
                    for route in routes:
                        self.add_route(route)
                    routes = [
                        route
                        for route in routes
                        if route.app is app and route.method == "GET" and route.surface == "html"
                    ][:1]
                app.navigation.append(routes)
        self.add_framework_routes()

    @staticmethod
    def load_apps(names: list[str]) -> list[InstalledApp]:
        discovered: dict[str, InstalledApp] = {}
        for entry in names:
            app = load_app_config(entry)
            name = app.name
            reserved = name == "obox" or (
                name in {"auth", "history", "comments", "files", "analytics", "jobs"}
                and not app.config.bundled
            )
            if not IDENTIFIER.fullmatch(name) or name in discovered or reserved:
                raise ValueError(f"Duplicate or reserved app name {name}")
            discovered[name] = app
        ordered: dict[str, InstalledApp] = {}

        def visit(name: str, stack: tuple[str, ...] = ()) -> None:
            if name in stack:
                raise ValueError(f"App dependency cycle: {' -> '.join((*stack, name))}")
            if name in ordered:
                return
            if name not in discovered:
                raise ValueError(f"Unknown app dependency {name!r} required by {stack[-1]}")
            app = discovered[name]
            for dependency in app.config.depends_on:
                visit(dependency, (*stack, name))
            ordered[name] = app

        for name in discovered:
            visit(name)
        return list(ordered.values())

    @property
    def permissions(self) -> frozenset[str]:
        return frozenset(route.permission for route in self.routes if route.permission)

    def add_framework_routes(self) -> None:
        self.add_route(INDEX_ROUTE)
        for app in self.apps:
            if not app.config.bundled:
                self.add_route(Route("GET", app.home_path, "html", "home", "", True, app=app))
        self.add_route(
            Route(
                "GET",
                "/static/obox/{path:path}",
                "html",
                "static",
                "",
                True,
                name=OBOX_STATIC_ROUTE,
            )
        )
        for app in self.apps:
            self.add_route(
                Route(
                    "GET",
                    f"/static/{app.slug}/{{path:path}}",
                    "html",
                    "static",
                    "",
                    True,
                    app=app,
                    name=f"{app.slug}:static",
                )
            )

    def add_route(self, route: Route) -> None:
        shape = (route.method, re.sub(r"\{[^}]+\}", "{}", route.path))
        if shape in self._route_shapes:
            raise ValueError(f"Duplicate route {route.method} {route.path}")
        if not route.permission and not route.public and not route.authenticated_only:
            raise ValueError(f"Route {route.path} requires a permission or explicit public access")
        if route.authenticated_only and (
            route.public or route.permission or route.page is not None
        ):
            raise ValueError(f"Route {route.path}: invalid authenticated-only route")
        if route.permission and not valid_permission(route.permission):
            raise ValueError(
                f"Invalid permission {route.permission!r}: expected service.resource.action"
            )
        if route.page is not None and route.permission == SUPERUSER_PERMISSION:
            raise ValueError(f"Permission {route.permission!r} is reserved for the framework")
        self._route_shapes.add(shape)
        self.routes.append(route)
        if route.page:
            route.page.routes.append(route)

    @staticmethod
    def template_route(app: InstalledApp, view: type[BaseView]) -> Route:
        name = getattr(view, "name", "")
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name):
            raise ValueError(f"{app.name}: {view.__name__} requires a valid view name")
        template = getattr(view, "template_name", "")
        if not isinstance(template, str) or not template.strip():
            raise ValueError(f"{app.name}.{name}: template view requires a template_name")
        public = view.public is True
        permission = "" if public else ResourceName(app.name, name).permission("view")
        return Route(
            "GET",
            app.page_path(name),
            "html",
            "view",
            permission,
            public,
            app=app,
            template_view=view,
        )

    @staticmethod
    def form_routes(app: InstalledApp, form: type[FormView]) -> list[Route]:
        name = getattr(form, "name", "")
        key = f"{app.name}.{name}"
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name):
            raise ValueError(f"{key}: expected a form name and a FormView subclass")
        schema = getattr(form, "schema", None)
        if not isinstance(schema, type) or not issubclass(schema, Schema):
            raise ValueError(f"{key}: form schema must be an Obox Schema subclass")
        template = getattr(form, "template_name", "")
        if not isinstance(template, str) or not template:
            raise ValueError(f"{key}: standalone form requires a template")
        url = getattr(form, "success_url", "")
        if (
            not isinstance(url, str)
            or not url.startswith("/")
            or url.startswith("//")
            or "\\" in url
            or not url.isprintable()
        ):
            raise ValueError(f"{key}: success_url must be an application path")
        if not callable(getattr(form, "handle", None)):
            raise ValueError(f"{key}: standalone form requires a handle method")
        path, permission = app.page_path(name), f"{key}.submit"
        return [
            Route(method, path, "html", "submit", permission, form=form, app=app)
            for method in ("GET", "POST")
        ]

    def add_page(self, app: InstalledApp, view: type[ModelView[Any]]) -> None:
        declaration = getattr(view, "resource", ModelResource)
        if not isinstance(declaration, type) or not issubclass(declaration, ModelResource):
            raise ValueError(f"{view.__name__}: invalid ModelResource")
        config = cast(type[ModelResource[Any]], declaration)
        inferred = model_argument(view, ModelView)
        model = inferred if config is ModelResource else getattr(config, "model", None)
        if not isinstance(model, type) or not issubclass(model, Base):
            raise ValueError(f"{view.__name__}: specify ModelView[Model] or resource.model")
        if inferred and inferred is not model:
            raise ValueError(f"{view.__name__}: resource.model conflicts with ModelView")
        name = view.name or snake_case(model.__name__)
        if not IDENTIFIER.fullmatch(name) or any(
            p.app is app and p.name == name for p in self.pages
        ):
            raise ValueError(f"Invalid or duplicate view {app.name}.{name}")
        schemas = {
            "read": view.read_schema,
            "create": view.create_schema,
            "update": view.update_schema,
        }
        resource = Resource(model, config, ResourceName(app.name, name), schemas, view.labels)
        page = ModelPage(app, view, resource, name)
        for attr in dir(view):
            spec = getattr(view, attr)
            if not isinstance(spec, Slot):
                continue
            key = spec.name or attr
            if (
                not IDENTIFIER.fullmatch(key)
                or key in page.slots
                or key in resource.columns
                or key in resource.relations
            ):
                raise ValueError(f"{resource.key}: invalid or duplicate field {key}")
            page.slots[key] = spec
            if spec.function:
                continue
            resource.computed[key] = spec.expression
            for op, allowed in resource.allowed.items():
                if getattr(config, op) is None and (
                    op != "search" or kind_of(spec.expression) is str
                ):
                    allowed.add(key)
        self.validate_slots(page, resource)
        self.pages.append(page)
        self.by_model.setdefault(model, []).append(page)

    @staticmethod
    def validate_slots(page: ModelPage, resource: Resource) -> None:
        names = [*resource.aliases.values(), *(resource.public_name(k) for k in page.slots)]
        if len(set(names)) < len(names):
            raise ValueError(f"{resource.key}: duplicate column alias")

    def relation(self, model: type[Base]) -> ModelPage:
        pages = self.by_model.get(model, [])
        if len(pages) == 1:
            return pages[0]
        if pages:
            canonical = [page for page in pages if page.name == snake_case(model.__name__)]
            if len(canonical) == 1:
                return canonical[0]
        raise forbidden()

    def validate_fields(self) -> None:
        for page in self.pages:
            resource = page.resource
            for name, relation in resource.relations.items():
                rel = relation.relation
                if rel is None or rel.uselist or name in resource.hidden:
                    continue
                targets = self.by_model.get(rel.mapper.class_, [])
                if len(targets) == 1:
                    target = targets[0].resource
                    label = target.config.relation_label
                    if label in target.aliases and label in target.columns:
                        for op in ("filter", "sort"):
                            if getattr(resource.config, op) is None:
                                resource.allowed[op].add(f"{name}.{label}")
            for op, fields in resource.allowed.items():
                for configured_field in fields:
                    segments = configured_field.split(".")
                    metadata = resource
                    for segment in segments[:-1]:
                        rel_field = metadata.relations.get(segment)
                        if (
                            rel_field is None
                            or rel_field.relation is None
                            or segment in metadata.hidden
                        ):
                            raise ValueError(
                                f"{resource.key}: unknown {op} field {configured_field!r}"
                            )
                        metadata = self.relation(rel_field.relation.mapper.class_).resource
                    last = segments[-1]
                    if op != "filter" and last in metadata.attachments:
                        raise ValueError(f"{resource.key}: attachments only support filtering")
                    queryable = (
                        metadata.columns.keys() & metadata.aliases.keys()
                        | metadata.computed.keys()
                        | metadata.relations.keys()
                    )
                    if last in metadata.hidden or last not in queryable:
                        raise ValueError(f"{resource.key}: unknown {op} field {configured_field!r}")

    def seed_filter(self, resource: Resource, where: object, depth: int = 0) -> dict[str, Any]:
        if not is_object(where) or depth > 5:
            raise ValueError(f"{resource.key}: invalid grid filter or excessive depth")
        result: dict[str, Any] = {}
        for name, value in where.items():
            if name in {"AND", "OR", "NOT"}:
                clauses = value if is_array(value) else [value]
                result[name] = [self.seed_filter(resource, part, depth + 1) for part in clauses]
                continue
            if name not in resource.allowed["filter"] and not any(
                k.startswith(name + ".") for k in resource.allowed["filter"]
            ):
                raise ValueError(f"{resource.key}: invalid grid filter {name}")
            target = resource
            path: list[str] = []
            for part in name.split("."):
                path.append(target.public_name(part))
                rel = target.relations.get(part)
                if rel and rel.relation is not None:
                    target = self.relation(rel.relation.mapper.class_).resource
            if name in resource.relations:
                if not is_object(value):
                    raise ValueError(f"{resource.key}: invalid grid relation filter {name}")
                value = {
                    op: self.seed_filter(target, arg, depth + 1) if arg is not None else None
                    for op, arg in value.items()
                }
            result[".".join(path)] = value
        return result

    @staticmethod
    def validate_grid(page: ModelPage, resource: Resource, grid: type[GridView]) -> None:
        Registry.validate_slots(page, resource)
        available = (
            resource.aliases.keys()
            | (resource.relations.keys() - resource.hidden)
            | resource.computed.keys()
        )
        fields = set(map(field_name, [*grid.fields, *grid.pin_left]))
        if fields - available - page.slots.keys():
            raise ValueError(f"{resource.key}: invalid grid fields {sorted(fields)}")
        resource.relation_names.update(fields & resource.relations.keys())
        if {field_name(item).removeprefix("-") for item in grid.sort} - resource.allowed["sort"]:
            raise ValueError(f"{resource.key}: invalid grid sort")
        if len(grid.group) > 3 or set(map(field_name, grid.group)) - resource.allowed["group"]:
            raise ValueError(f"{resource.key}: invalid grid groups")
        for name, metric in grid.summaries.items():
            if name not in available or metric not in {
                "count",
                "sum",
                "avg",
                "average",
                "min",
                "max",
            }:
                raise ValueError(f"{resource.key}: invalid grid summary {name!r}")

    def resolve_relation(
        self, model: type[Base], action: str, *, ctx: ResourceContext, surface: str
    ) -> Resource:
        page = self.relation(model)
        permission = page.resource.identity.permission(action)
        for route in page.routes:
            if route.permission != permission:
                continue
            if ctx.allows(permission):
                return page.resource
            if route.public and route.surface == surface and action in {"list", "read"}:
                return route.bound or page.resource
        raise forbidden()

    def add_page_routes(self, page: ModelPage) -> None:
        view, resource = page.view, page.resource
        html = page.path
        api = f"/v0{html}"
        if set(view.public_apis) - set(view.apis) or set(view.public_views) - set(view.views):
            raise ValueError(f"{resource.key}: public actions must be exposed")
        if len(set(view.apis)) != len(view.apis) or len(set(view.views)) != len(view.views):
            raise ValueError(f"{resource.key}: duplicate actions")
        custom_permissions = ACTIONS | self.model_actions.keys() | {"comment"}

        def add(
            method: str, path: str, surface: str, action: str, public: bool = False, **extra: Any
        ) -> None:
            resource: Resource = extra.get("bound", page.resource)
            if public and (
                action not in PUBLIC
                or resource.explicit["read"] is None
                or (action == "create" and resource.explicit["create"] is None)
            ):
                raise ValueError(f"{resource.key}: public {action} requires explicit schemas")
            if public and action == "create" and resource.inlines("create"):
                raise ValueError(f"{resource.key}: inline creation requires an authenticated route")
            if (
                public
                and action == "create"
                and resource.attachments.keys() & resource.schemas["create"].model_fields.keys()
            ):
                raise ValueError(
                    f"{resource.key}: attachment writes require an authenticated route"
                )
            if public and action == "create" and not self.auth_enabled:
                raise ValueError(
                    f"{resource.key}: public create requires an auth provider for CSRF"
                )
            permission = "list" if action == "query" else action
            self.add_route(
                Route(
                    method,
                    path,
                    surface,
                    action,
                    resource.identity.permission(permission),
                    public,
                    page,
                    **extra,
                )
            )

        def add_model_routes(action: str, base: str, surface: str, public: bool) -> None:
            provider = self.model_actions[action]
            for route in provider.model_routes(self, page, action, base, surface, public):
                self.add_route(route)

        for name in view.apis:
            public = name in view.public_apis
            if name in self.model_actions:
                add_model_routes(name, api, "api", public)
            elif name in API:
                method, suffix = API[name]
                add(method, api + suffix, "api", name, public)
                if name == "list":
                    add("POST", api + ":query", "api", "query", public)
            else:
                spec = getattr(getattr(view, name, None), "__obox_action__", None)
                if not isinstance(spec, Action):
                    raise ValueError(f"{resource.key}: unknown API action {name}")
                slug = url_slug(spec.path or snake_case(name))
                if (
                    not SLUG.fullmatch(slug)
                    or not IDENTIFIER.fullmatch(spec.permission)
                    or spec.permission in custom_permissions
                    or spec.method not in {"GET", "POST", "PATCH", "DELETE"}
                    or public
                ):
                    raise ValueError(f"{resource.key}: invalid custom action {name}")
                custom_permissions.add(spec.permission)
                add(spec.method, f"{api}/{slug}", "api", spec.permission, custom=name)

        unused_widgets = set(view.widgets)
        for declaration in cast("list[object]", view.views):
            public = declaration in view.public_views
            if isinstance(declaration, str) and declaration in self.model_actions:
                add_model_routes(declaration, html, "html", public)
                continue
            cls: object = HTML.get(declaration) if isinstance(declaration, str) else declaration
            if not isinstance(cls, type) or not issubclass(cls, PageView):
                raise ValueError(f"{resource.key}: invalid HTML view {declaration}")
            if issubclass(cls, GridView):
                grid_name = (
                    (cls.name or snake_case(cls.__name__.removesuffix("Grid")))
                    if page.grids
                    else ""
                )
                if (page.grids and not SLUG.fullmatch(grid_name)) or grid_name in page.grids:
                    raise ValueError(f"{resource.key}: invalid or duplicate grid {grid_name!r}")
                page.grids[grid_name] = cls
                path = f"{html}/grid/{url_slug(grid_name)}" if grid_name else html
                bound = resource.for_view("read", cls.schema, cls.labels)
                self.validate_grid(page, bound, cls)
                where = self.seed_filter(bound, cls.where or {})
                for method, suffix in [("GET", ""), ("POST", ":query")]:
                    add(
                        method,
                        path + suffix,
                        "html",
                        "list",
                        public,
                        grid=grid_name,
                        bound=bound,
                        html_view=cls,
                        where=where,
                    )
                continue
            action = next((key for key, base in HTML.items() if issubclass(cls, base)), None)
            if not action:
                raise ValueError(f"{resource.key}: invalid HTML view {cls}")
            action = "read" if action == "detail" else action
            bound = resource.for_view(
                action if action in {"create", "update"} else "read", cls.schema, cls.labels
            )
            widgets = {}
            if action in {"create", "update"}:
                schema_fields = bound.schemas[action].model_fields.keys()
                fields = set(map(field_name, cls.fields)) or set(schema_fields)
                if invalid := fields - schema_fields:
                    raise ValueError(f"{resource.key}: invalid form fields {sorted(invalid)}")
                widgets = {k: v for k, v in view.widgets.items() if k in fields} | cls.widgets
                unused_widgets.difference_update(widgets)
                if invalid := widgets.keys() - fields:
                    raise ValueError(
                        f"{resource.key}: invalid form widget fields {sorted(invalid)}"
                    )
                if widgets.keys() - bound.columns.keys() or widgets.keys() & (
                    bound.foreign_relations.keys() | bound.attachments.keys()
                ):
                    raise ValueError(f"{resource.key}: widgets require scalar model fields")
            path = (
                html
                + {
                    "read": "/{item_id}",
                    "create": "/new",
                    "update": "/{item_id}/edit",
                    "delete": "/{item_id}/delete",
                }[action]
            )
            for method in ["GET"] if action == "read" else ["GET", "POST"]:
                add(
                    method,
                    path,
                    "html",
                    action,
                    public,
                    html_view=cls,
                    bound=bound,
                    form_widgets=widgets,
                )
        if unused_widgets:
            raise ValueError(f"{resource.key}: invalid form widget fields {sorted(unused_widgets)}")
        if not page.routes:
            self.warnings.append(f"{resource.key}: view exposes no routes")

    def check_imports(self) -> None:
        names = {app.name: app.package for app in self.apps}
        for app in self.apps:
            forbidden_names = {
                names[n]: n for n in names.keys() - {app.name, *app.config.depends_on}
            }
            for path in [
                app.path / "apps.py",
                app.path / "models.py",
                app.path / "views.py",
                *sorted((app.path / "models").glob("*.py")),
            ]:
                if not path.is_file():
                    continue
                for node in ast.walk(
                    ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
                ):
                    imports: list[str] = []
                    if isinstance(node, ast.Import):
                        imports = [alias.name for alias in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        package = (
                            app.package if path.parent == app.path else f"{app.package}.models"
                        )
                        module = (
                            resolve_name(
                                "." * node.level + (node.module or ""),
                                package,
                            )
                            if node.level
                            else node.module
                        )
                        if module:
                            imports = [module, *(f"{module}.{alias.name}" for alias in node.names)]
                    for imported in imports:
                        for package, service in forbidden_names.items():
                            if imported != package and not imported.startswith(f"{package}."):
                                continue
                            raise ValueError(
                                f"{path}:{getattr(node, 'lineno', 0)}: "
                                f"declare depends_on for {service}"
                            )
