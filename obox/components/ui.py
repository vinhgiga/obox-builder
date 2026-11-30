"""HTML adapters for template-declared components."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from markupsafe import Markup
from starlette.types import Receive, Scope, Send

from obox.components.declarations import ComponentQuery, ComponentRecords
from obox.core.exceptions import BuilderValidationError, ImproperlyConfigured
from obox.db.filters import FilterGroup, FilterTerm, parse_filter
from obox.runtime.context import Context
from obox.web.dependencies import permission_required
from obox.web.i18n import context as translation_context
from obox.web.i18n import localize, translate
from obox.web.rendering import render_template, template_response
from obox.web.routes import ApiRoute
from obox.web.ui import filter_columns, template_context

if TYPE_CHECKING:
    from obox.components.service import ComponentService
    from obox.runtime.runtime import _Runtime


class ComponentDataRoute(ApiRoute):
    cache_control = "private, no-store"

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        language = scope.get("state", {}).get("language")
        if language:
            scope = dict(
                scope,
                headers=[
                    (key, value) for key, value in scope["headers"] if key != b"accept-language"
                ]
                + [(b"accept-language", language.encode())],
            )
        await super().handle(scope, receive, send)


def endpoint(service: ComponentService, action: str) -> str:
    return f"obox_component_{service.app_label}_{service.name}_{action}_ui"


def _query(request: Request, service: ComponentService, *, records: bool = False) -> ComponentQuery:
    obox = request.app.state.obox
    prefixes = tuple(name + "." for label, name in obox.components if label == service.app_label)
    prefix = service.name + "."
    pairs, selection = [], {}
    for key, value in request.query_params.multi_items():
        if len(request.query_params.getlist(key)) != 1:
            raise BuilderValidationError({key: ["Supply this parameter once."]})
        if key in {"row", "column", "selector", "offset", "limit"}:
            if not records:
                raise BuilderValidationError({key: ["Unknown query parameter."]})
            try:
                selection[key] = json.loads(value) if key in {"row", "column"} else value
            except ValueError as exc:
                raise BuilderValidationError({key: ["Use a JSON selection key."]}) from exc
        elif key.startswith(prefix):
            pairs.append((key.removeprefix(prefix), value))
        elif not key.startswith(prefixes):
            raise BuilderValidationError({key: ["Use a declared component filter prefix."]})
    if service.dataset is not None:
        filters, operators, predicate, search = {}, {}, None, None
        for key, value in pairs:
            if key == "search":
                search = value
            elif key == "filter":
                predicate = parse_filter(value)
            elif key.startswith("filter."):
                filters[key[7:]] = value
            elif key.startswith("filter_op."):
                operators[key[10:]] = value
            else:
                raise BuilderValidationError({key: ["Unknown query parameter."]})
        if set(operators) - set(filters):
            raise BuilderValidationError({"filter": ["Filter operator has no value."]})
        terms: list[FilterGroup | FilterTerm] = [
            FilterTerm(name, operators.get(name, "is"), value)
            for name, value in filters.items()
            if value != "" or operators.get(name) in {"is_empty", "is_not_empty"}
        ]
        if predicate is not None:
            terms.append(predicate)
        selection.update(filter=FilterGroup(children=tuple(terms)).to_dict(), search=search or "")
    elif pairs:
        raise BuilderValidationError({"filter": ["This component has no source."]})
    from pydantic import ValidationError

    try:
        model = ComponentRecords if records else ComponentQuery
        return model.model_validate(selection)
    except ValidationError as exc:
        raise BuilderValidationError({"query": [error["msg"] for error in exc.errors()]}) from exc


def build_component_ui(
    obox: _Runtime, app_label: str, services: Sequence[ComponentService]
) -> APIRouter:
    router = APIRouter(
        include_in_schema=False,
        dependencies=[Depends(permission_required(f"{app_label}.components.access"))],
    )
    dependency = Depends(obox.context_dependency("ui"), scope="function")
    if any(service.definition.plugin == "analytics" for service in services) and not any(
        getattr(route, "name", None) == "obox_analytics_components_static"
        for route in obox.app.routes
    ):
        obox.mount_static(
            "/_components/static",
            namespace="analytics",
            name="obox_analytics_components_static",
        )

    def add(service: ComponentService) -> None:
        path = f"/_components/{service.name}"

        async def data(request: Request, ctx: Context = dependency) -> Any:
            value = await service.query(_query(request, service), ctx=ctx)
            payload = value.model_dump(mode="json", by_alias=True)
            if service.definition.plugin == "analytics" and service.definition.kind != "pivot":
                payload["config"] = (await service.describe(ctx=ctx)).presentation
            return payload

        router.add_api_route(
            path + "/data",
            data,
            methods=["GET"],
            name=endpoint(service, "data"),
            route_class_override=ComponentDataRoute,
        )
        if not getattr(service.definition, "drill", False):
            return

        async def records(request: Request, ctx: Context = dependency) -> HTMLResponse:
            query = cast(ComponentRecords, _query(request, service, records=True))
            result = await service.records(query, ctx=ctx)
            columns = list(dict.fromkeys(key for record in result.records for key in record))
            rows = [
                {"values": [record.get(key) for key in columns], "url": None}
                for record in result.records
            ]
            base = request.url.remove_query_params("offset")
            config = obox.apps[app_label]
            back = localize(request, config.ui_path())
            return cast(
                HTMLResponse,
                await template_response(
                    obox.templates,
                    request=request,
                    name="obox_analytics/records.html",
                    context={
                        **await template_context(obox, request, ctx),
                        "title": translate(request, service.definition.title),
                        "columns": columns,
                        "rows": rows,
                        "back_url": back,
                        "previous": str(
                            base.include_query_params(offset=max(0, query.offset - query.limit))
                        )
                        if query.offset
                        else None,
                        "following": str(
                            base.include_query_params(offset=query.offset + query.limit)
                        )
                        if result.has_more
                        else None,
                    },
                ),
            )

        router.add_api_route(
            path + "/records",
            records,
            methods=["GET"],
            name=endpoint(service, "records"),
            route_class_override=ComponentDataRoute,
        )

    for service in services:
        add(service)
    return router


async def render_components(
    obox: _Runtime,
    bindings: Sequence[ComponentService],
    request: Request,
    ctx: Context,
) -> dict[str, Any]:
    from obox.contrib.analytics.charts import ChartSpec

    markup: dict[str, Markup] = {}
    widget_config: dict[str, Any] = {}
    labels = {
        "empty": translate(request, "Empty"),
        "total": translate(request, "Total"),
        "loading": translate(request, "Loading…"),
        "noData": translate(request, "No records found."),
        "error": translate(request, "Unable to load data. Try again."),
        "value": translate(request, "Value"),
        "series": translate(request, "Series"),
        "records": translate(request, "View records"),
        "chartOptions": translate(request, "Chart options"),
        "viewAsTable": translate(request, "View as table"),
        "viewAsChart": translate(request, "View as chart"),
        "expand": translate(request, "Expand"),
        "close": translate(request, "Close"),
        "allRecords": translate(request, "All records"),
    }

    for service in bindings:
        markup[service.name] = Markup()
        if not await service.permitted(ctx):
            continue
        definition, spec = service.definition, service.spec
        item: dict[str, Any] = {
            "key": service.name,
            "title": translate(request, definition.title),
            "filters": [],
            "search_enabled": False,
            "prefix": service.name + ".",
        }
        if definition.template:
            values = await service.context(ctx=ctx)
            html = await render_template(
                obox.templates.env,
                definition.template,
                {
                    **values,
                    "request": request,
                    "principal": ctx.principal,
                    "title": item["title"],
                },
            )
            markup[service.name] = Markup(html)  # noqa: S704
            continue
        if definition.plugin != "analytics":
            raise ImproperlyConfigured(
                f"Component {service.name!r} requires a template or analytics renderer."
            )
        description = (await service.describe(ctx=ctx)).presentation
        if service.dataset is not None:
            builder = service.dataset.dataset
            readable = set(builder.readable(ctx))
            item.update(
                filters=filter_columns(
                    builder,
                    ctx,
                    [name for name in builder.filter_fields if name in readable],
                ),
                search_enabled=any(name in readable for name in builder.search_fields),
            )
        chart = spec if isinstance(spec, ChartSpec) else None
        widget_config[service.name] = {
            "slug": service.name,
            "title": item["title"],
            "kind": definition.kind,
            "description": definition.description,
            "drill": description.get("drill", False),
            "height": description.get("height", "md"),
            "filterPrefix": item["prefix"],
            "url": localize(
                request, str(request.url_for(endpoint(service, "data")).path), rooted=True
            ),
            "recordsUrl": localize(
                request, str(request.url_for(endpoint(service, "records")).path), rooted=True
            )
            if description.get("drill", False)
            else "",
            "rowLabel": chart.dimension.label or chart.dimension.field if chart is not None else "",
            "rowTotals": description.get("rowTotals", True),
            "columnTotals": description.get("columnTotals", True),
        }
        module = obox.templates.env.get_template("obox_analytics/components.html").make_module(
            {
                **translation_context(request),
                "widget_config": widget_config,
                "labels": labels,
                "request": request,
            }
        )
        markup[service.name] = Markup(cast(Any, module).widget(service.name, item))  # noqa: S704
    return {
        "components": markup,
        "widget_config": widget_config,
        "labels": labels,
        "component_assets": {"analytics": bool(widget_config)},
    }
