import ast
import re
from importlib import import_module
from importlib.util import find_spec, resolve_name
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from sqlalchemy.orm import configure_mappers

from obox.apps.config import AppConfig
from obox.apps.routes import (
    ASSET_ROUTE,
    HOME_PATH,
    HOME_ROUTE,
    INDEX_ROUTE,
    STATIC_ROUTE,
    InstalledApp,
    ModelPage,
    Route,
)
from obox.conf import Settings
from obox.core.errors import forbidden
from obox.core.imports import import_object
from obox.core.names import IDENTIFIER, snake_case, url_slug
from obox.core.principal import SUPERUSER_PERMISSION, valid_permission
from obox.db import Base
from obox.db.types import field_name, model_argument
from obox.resource import ModelResource
from obox.resource.context import ResourceContext
from obox.resource.meta import Resource
from obox.schema import Schema
from obox.views import Action, AppPage, FormView, GridView, HomeView, ModelView, Slot

__all__ = [
    "ASSET_ROUTE",
    "HOME_PATH",
    "HOME_ROUTE",
    "INDEX_ROUTE",
    "STATIC_ROUTE",
    "InstalledApp",
    "ModelPage",
    "Registry",
    "Route",
]

ACTIONS = frozenset({"list", "query", "read", "create", "update", "delete"})
PUBLIC = ACTIONS - {"update", "delete"}
SLUG = re.compile(r"[a-z][a-z0-9_-]*")


def optional_module(name: str) -> ModuleType | None:
    return import_module(name) if find_spec(name) else None


def local_subclasses(module: ModuleType | None, base: type) -> list[type]:
    return (
        [
            value
            for value in vars(module).values()
            if isinstance(value, type)
            and value is not base
            and issubclass(value, base)
            and value.__module__ == module.__name__
        ]
        if module is not None
        else []
    )


def load_app_config(entry: str) -> tuple[AppConfig[Any], ModuleType]:
    try:
        package = import_module(entry)
    except ModuleNotFoundError as error:
        if error.name is None or not (entry == error.name or entry.startswith(error.name + ".")):
            raise
        if "." not in entry:
            raise
        candidate = import_object(entry)
        if not isinstance(candidate, type) or not issubclass(candidate, AppConfig):
            raise ValueError(f"{entry}: expected an AppConfig class") from None
        config = cast(AppConfig[Any], candidate())
        return config, import_module(config.name)
    configs = local_subclasses(optional_module(f"{entry}.apps"), AppConfig)
    if len(configs) != 1:
        raise ValueError(f"{entry}: expected exactly one AppConfig in apps.py")
    config = cast(AppConfig[Any], configs[0]())
    if config.name != entry:
        raise ValueError(f"{entry}: AppConfig.name must match the package name")
    return config, package


class Registry:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.apps = self.load_apps(settings.apps)
        configs = {app.name: app.config for app in self.apps}
        features: dict[str, AppConfig[Any]] = {}
        self.model_actions: dict[str, AppConfig[Any]] = {}
        for config in configs.values():
            for feature in config.features:
                if feature in features:
                    raise ValueError(f"Duplicate provider for {feature}")
                features[feature] = config
            for action in config.model_actions:
                if action in ACTIONS or action in self.model_actions:
                    raise ValueError(f"Duplicate model action {action}")
                self.model_actions[action] = config
        self.auth_config = features.get("auth")
        self.auth_enabled = self.auth_config is not None
        self.history_enabled = "history" in features
        self.files_enabled = "files" in features
        self.comments_enabled = "comments" in features
        if settings.admin_enabled and not self.auth_enabled:
            raise ValueError("admin_enabled requires an auth provider in Settings.apps")
        self.pages: list[ModelPage] = []
        self.by_model: dict[type[Base], list[ModelPage]] = {}
        self.routes: list[Route] = []
        self.warnings: list[str] = []
        self._route_shapes: set[tuple[str, str]] = set()
        for app in self.apps:
            optional_module(f"{app.name}.models")
        view_modules = [(app, optional_module(f"{app.name}.views")) for app in self.apps]
        configure_mappers()
        if any(table.name.startswith("obox_") for table in Base.metadata.tables.values()):
            raise ValueError("Table prefix obox_ is reserved for framework tables")
        for app, module in view_modules:
            homes = local_subclasses(module, HomeView)
            if len(homes) > 1:
                raise ValueError(f"{app.name}: expected at most one HomeView in views.py")
            if homes:
                app.home_view = cast(type[HomeView], homes[0])
            for view in local_subclasses(module, ModelView):
                self.add_page(app, cast(type[ModelView[Any]], view))
        self.validate_fields()
        self.check_imports()
        for page in self.pages:
            for enabled, feature in [
                (bool(page.resource.attachments), "files"),
                (bool(page.resource.history), "history"),
                (page.resource.config.comments, "comments"),
            ]:
                if enabled and feature not in features:
                    raise ValueError(
                        f"{page.resource.key}: {feature} requires a provider in Settings.apps"
                    )
            self.add_page_routes(page)
            operations = {route.action for route in self.routes if route.page is page}
            for operation in operations & {"create", "update", "delete"}:
                for name, schema in page.resource.inlines(operation).items():
                    relation = page.resource.relations[name].relation
                    if relation is not None:
                        target = self.relation(relation.mapper.class_).resource
                        page.resource.inline_fields(name, schema, target, operation)
        for app in self.apps:
            for name, form in app.config.forms:
                self.add_form_routes(app, name, form)
            for view in cast("list[object]", app.config.pages):
                if not isinstance(view, type) or not issubclass(view, AppPage):
                    raise ValueError(f"{app.name}: pages requires AppPage subclasses")
                provider = configs.get(view.provider)
                if provider is None:
                    raise ValueError(f"{app.name}: pages requires {view.provider} in Settings.apps")
                for route in provider.page_routes(self, app, view):
                    self.add_route(route)
        self.add_framework_routes()

    @staticmethod
    def load_apps(names: list[str]) -> list[InstalledApp]:
        discovered: dict[str, InstalledApp] = {}
        labels: set[str] = set()
        for entry in names:
            config, package = load_app_config(entry)
            name = config.name
            if package.__file__ is None:
                raise ValueError(f"{name}: AppConfig.name must identify an application package")
            app = InstalledApp(config, Path(package.__file__).parent)
            reserved = app.label == "obox" or (
                app.label == "auth" and "auth" not in config.features
            )
            if name in discovered or app.label in labels or reserved:
                raise ValueError(f"Duplicate or reserved app name {name}")
            discovered[name] = app
            labels.add(app.label)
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
            for route in app.config.routes(self.settings):
                self.add_route(route)
        self.add_route(
            Route("GET", "/obox/assets/{asset:path}", "html", "asset", "", True, name=ASSET_ROUTE)
        )
        self.add_route(
            Route(
                "GET",
                "/obox/static/{app}/{asset:path}",
                "html",
                "static",
                "",
                True,
                name=STATIC_ROUTE,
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
                f"Invalid permission {route.permission!r}: expected app.resource.action"
            )
        if route.page is not None and route.permission == SUPERUSER_PERMISSION:
            raise ValueError(f"Permission {route.permission!r} is reserved for the framework")
        self._route_shapes.add(shape)
        self.routes.append(route)

    def add_form_routes(self, app: InstalledApp, name: object, form: object) -> None:
        key = f"{app.label}.{name}"
        if (
            not isinstance(name, str)
            or not IDENTIFIER.fullmatch(name)
            or not isinstance(form, type)
            or not issubclass(form, FormView)
        ):
            raise ValueError(f"{key}: expected a form name and a FormView subclass")
        form = cast(type[FormView[Any]], form)
        schema = getattr(form, "schema", None)
        if not isinstance(schema, type) or not issubclass(schema, Schema):
            raise ValueError(f"{key}: form schema must be an Obox Schema subclass")
        template = getattr(form, "template", "")
        if not isinstance(template, str) or not template or template == FormView.template:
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
        for method in ("GET", "POST"):
            self.add_route(Route(method, path, "html", "submit", permission, form=form, app=app))

    def add_page(self, app: InstalledApp, view: type[ModelView[Any]]) -> None:
        model = model_argument(view, ModelView)
        name = view.name or snake_case(view.__name__.removesuffix("View"))
        if not IDENTIFIER.fullmatch(name) or any(
            page.app is app and page.name == name for page in self.pages
        ):
            raise ValueError(f"Invalid or duplicate view {app.label}.{name}")
        config = getattr(view, "resource", ModelResource)
        if config is not ModelResource and model_argument(config, ModelResource) is not model:
            raise ValueError(f"{view.__name__}: resource model does not match view model")
        resource = Resource(model, config, f"{app.label}.{name}")
        page = ModelPage(app, view, resource, name)
        for grid in view.views:
            if grid == "list":
                grid = GridView
            if not isinstance(grid, type) or not issubclass(grid, GridView):
                continue
            grid_cls = cast(type[GridView[Any]], grid)
            if grid_cls is not GridView and model_argument(grid_cls, GridView) is not model:
                raise ValueError(f"{grid_cls.__name__}: grid model does not match view model")
            grid_name = grid_cls.name
            if (grid_name and not SLUG.fullmatch(grid_name)) or grid_name in page.grids:
                raise ValueError(f"{name}: invalid or duplicate grid {grid_name!r}")
            page.grids[grid_name] = grid_cls
            declared: dict[str, Slot] = {}
            for parent in reversed(grid_cls.__mro__):
                for attr, spec in vars(parent).items():
                    if isinstance(spec, Slot):
                        declared[spec.name or attr] = spec
            page.slots[grid_name] = declared
            resource.relation_names.update(
                set(map(field_name, grid_cls.fields)) & resource.relations.keys()
            )
            for attr, spec in declared.items():
                if (
                    attr in resource.columns
                    or attr in resource.relations
                    or attr in resource.hidden
                ):
                    raise ValueError(f"{name}: slot collides with field {attr}")
                if not spec.sql:
                    if spec.filterable or spec.sortable or spec.groupable:
                        raise ValueError(f"{name}: Python slots cannot be queried")
                    continue
                if attr in resource.computed:
                    raise ValueError(f"{name}: duplicate computed field {attr}")
                expr = spec.function(grid_cls()) if spec.function else spec.expression
                resource.computed[attr] = expr
                for op in ("filter", "sort", "group"):
                    if getattr(spec, f"{op}able"):
                        resource.allowed[op].add(attr)
        self.pages.append(page)
        self.by_model.setdefault(model, []).append(page)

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
            available = (
                resource.aliases.keys() | resource.relations.keys() | resource.computed.keys()
            )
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
            for grid_name, grid in page.grids.items():
                fields = set(map(field_name, [*grid.fields, *grid.pin_left]))
                if fields - available - page.slots[grid_name].keys() or fields & resource.hidden:
                    raise ValueError(f"{resource.key}: invalid grid fields {sorted(fields)}")
                if {field_name(item).removeprefix("-") for item in grid.sort} - resource.allowed[
                    "sort"
                ]:
                    raise ValueError(f"{resource.key}: invalid grid sort")
                grid_group = set(map(field_name, grid.group))
                if len(grid_group) > 3 or grid_group - resource.allowed["group"]:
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
        permission = f"{page.resource.key}.{action}"
        routes = [
            route for route in self.routes if route.page is page and route.permission == permission
        ]
        if not routes or not (
            ctx.allows(permission)
            or (
                action in {"list", "read"}
                and any(route.public and route.surface == surface for route in routes)
            )
        ):
            raise forbidden()
        return page.resource

    def add_page_routes(self, page: ModelPage) -> None:
        view, resource = page.view, page.resource
        html = page.path
        api = f"/v0{html}"
        if set(view.public_apis) - set(view.apis) or set(view.public_views) - set(view.views):
            raise ValueError(f"{resource.key}: public actions must be exposed")
        if len(set(view.apis)) != len(view.apis) or len(set(view.views)) != len(view.views):
            raise ValueError(f"{resource.key}: duplicate actions")
        custom_permissions = set(ACTIONS)

        def add(
            method: str, path: str, surface: str, action: str, public: bool = False, **extra: Any
        ) -> None:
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
            permission = extra.pop("permission", "list" if action == "query" else action)
            self.add_route(
                Route(
                    method,
                    path,
                    surface,
                    action,
                    f"{resource.key}.{permission}",
                    public,
                    page,
                    **extra,
                )
            )

        def add_model_routes(action: str, base: str, surface: str, public: bool) -> None:
            provider = self.model_actions[action]
            for route in provider.model_routes(self, page, action, base, surface, public):
                self.add_route(route)
                custom_permissions.add(route.permission.rsplit(".", 1)[-1])

        for name in view.apis:
            if name in self.model_actions:
                add_model_routes(name, api, "api", name in view.public_apis)
                continue
            if name not in ACTIONS:
                raise ValueError(f"{resource.key}: unknown API action {name}")
            method, suffix = {
                "list": ("GET", ""),
                "query": ("POST", ":query"),
                "read": ("GET", "/{item_id}"),
                "create": ("POST", ""),
                "update": ("PATCH", "/{item_id}"),
                "delete": ("DELETE", "/{item_id}"),
            }[name]
            add(method, api + suffix, "api", name, name in view.public_apis)
        shared_widgets = {field_name(name): widget for name, widget in view.form_widgets.items()}
        unused_widgets = set(shared_widgets)
        for declaration in view.views:
            public = declaration in view.public_views
            if isinstance(declaration, str) and declaration in self.model_actions:
                add_model_routes(declaration, html, "html", public)
                continue
            if declaration == "list" or (
                isinstance(declaration, type) and issubclass(declaration, GridView)
            ):
                grid = (
                    ""
                    if isinstance(declaration, str)
                    else cast(type[GridView[Any]], declaration).name
                )
                path = f"{html}/grid/{url_slug(grid)}" if grid else html
                add("GET", path, "html", "list", public, grid=grid)
                add("POST", f"{path}:query", "html", "list", public, grid=grid)
                continue
            form = None
            if not isinstance(declaration, str):
                if not issubclass(cast(type, declaration), FormView):
                    raise ValueError(f"{resource.key}: invalid view {declaration}")
                form = declaration
                if model_argument(form, FormView) is not resource.model:
                    raise ValueError(f"{form.__name__}: form model does not match view model")
                name = form.action
            else:
                name = declaration
            if name not in ("read", "create", "update", "delete"):
                raise ValueError(f"{resource.key}: unknown HTML action {name}")
            declared_fields = set(map(field_name, form.fields)) if form else set[str]()
            form_fields = declared_fields
            if name in {"create", "update"}:
                schema_fields = resource.schemas[name].model_fields.keys()
                if invalid := declared_fields - schema_fields:
                    raise ValueError(f"{resource.key}: invalid form fields {sorted(invalid)}")
                form_fields = declared_fields or set(schema_fields)
            form_widgets = (
                {key: widget for key, widget in shared_widgets.items() if key in form_fields}
                if name in {"create", "update"}
                else {}
            )
            unused_widgets.difference_update(form_widgets)
            if form:
                form_widgets.update(
                    {field_name(key): widget for key, widget in form.widgets.items()}
                )
            if invalid_widgets := form_widgets.keys() - form_fields:
                raise ValueError(
                    f"{resource.key}: invalid form widget fields {sorted(invalid_widgets)}"
                )
            unsupported = form_widgets.keys() & (
                resource.relations.keys()
                | resource.foreign_relations.keys()
                | resource.attachments.keys()
            )
            unsupported |= form_widgets.keys() - resource.columns.keys()
            if unsupported:
                raise ValueError(
                    f"{resource.key}: widgets require scalar model fields {sorted(unsupported)}"
                )
            path = (
                html
                + {
                    "read": "/{item_id}",
                    "create": "/new",
                    "update": "/{item_id}/edit",
                    "delete": "/{item_id}/delete",
                }[name]
            )
            add("GET", path, "html", name, public, form=form, form_widgets=form_widgets)
            if name != "read":
                add("POST", path, "html", name, public, form=form, form_widgets=form_widgets)
        if unused_widgets:
            raise ValueError(f"{resource.key}: invalid form widget fields {sorted(unused_widgets)}")
        for name in dir(view):
            spec = getattr(getattr(view, name), "__obox_action__", None)
            if not isinstance(spec, Action):
                continue
            slug = url_slug(spec.path or snake_case(name))
            if (
                not SLUG.fullmatch(slug)
                or not IDENTIFIER.fullmatch(spec.permission)
                or spec.permission in custom_permissions
            ):
                raise ValueError(f"{resource.key}: invalid path or duplicate permission for {name}")
            custom_permissions.add(spec.permission)
            add(
                spec.method,
                f"{api}/{slug}",
                "api",
                spec.permission,
                custom=name,
                permission=spec.permission,
            )
        if not any(route.page is page for route in self.routes):
            self.warnings.append(f"{resource.key}: view exposes no routes")

    def check_imports(self) -> None:
        names = {app.name for app in self.apps}
        for app in self.apps:
            forbidden_names = names - {app.name, *app.config.depends_on}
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
                        package = app.name if path.parent == app.path else f"{app.name}.models"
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
                        if any(
                            imported == name or imported.startswith(f"{name}.")
                            for name in forbidden_names
                        ):
                            raise ValueError(
                                f"{path}:{getattr(node, 'lineno', 0)}: "
                                f"declare depends_on for {imported}"
                            )
