import json
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import get_origin

from sqlalchemy import select
from starlette.datastructures import FormData
from starlette.responses import Response

from obox.apps.registry import HOME_PATH, Route
from obox.auth import csrf_check
from obox.core.callbacks import invoke
from obox.core.errors import RequestError, forbidden
from obox.db import Base
from obox.db.types import FieldName, field_name
from obox.query.state import Json, is_array
from obox.resource.service import Records
from obox.schema.registry import field_type_for, widgets
from obox.web.context import Context

from .grid import links
from .http import navigate
from .inlines import Inline, InlineRow, load_inlines
from .render import Renderer


async def form_route(route: Route, ctx: Context, renderer: Renderer, records: Records) -> Response:
    resource = records.resource
    item = (
        await records.get(ctx.request.path_params["item_id"])
        if "item_id" in ctx.request.path_params
        else None
    )
    title = (
        f"{route.action.title()} {route.page.name.replace('_', ' ')}"
        if route.page
        else route.action.title()
    )
    actions = links(renderer, route, ctx)
    template = route.form.template if route.form else "obox/form.html"
    fields: Sequence[FieldName] = route.form.fields if route.form else []
    names = (
        list(map(field_name, fields))
        if fields
        else list(
            resource.schemas[route.action].model_fields
            if route.action in {"create", "update"}
            else (),
        )
    )
    if not fields:
        names = [name for name in names if resource.foreign_relations.get(name) not in names]
    declarations = route.form.inlines if route.form else {}
    names = [name for name in names if name not in declarations]
    form_data: FormData | None = None
    if ctx.request.method == "POST":
        form_data = await ctx.request.form()
        csrf_check(ctx.csrf_token, str(form_data.get("_csrf", "")))
    inlines = await load_inlines(
        renderer.registry, records, declarations, item, form_data, deleting=route.action == "delete"
    )
    if form_data is not None:
        handler = getattr(route.form(), "handle", None) if route.form else None
        if handler is not None:
            result = await invoke(handler, ctx, form_data, item)
            if isinstance(result, Response):
                return result
        else:
            data: Json = {}
            schema = resource.schemas.get(route.action)
            for name in names:
                column = resource.columns.get(name)
                relation = resource.relations.get(name)
                value = form_data.get(name)
                if (
                    relation is not None
                    and relation.relation is not None
                    and relation.relation.uselist
                ):
                    data[name] = form_data.getlist(name)
                elif (
                    isinstance(value, str)
                    and value == ""
                    and (
                        relation is not None
                        or (
                            column is not None
                            and column.column is not None
                            and column.column.nullable
                            and column.python_type is not str
                        )
                    )
                ):
                    data[name] = None
                elif column is not None and column.python_type is bool:
                    data[name] = value == "true"
                elif isinstance(value, str):
                    if column is not None and (
                        get_origin(column.python_type) or column.python_type
                    ) in (list, dict):
                        try:
                            data[name] = json.loads(value)
                        except ValueError:
                            data[name] = value
                    elif (
                        value == ""
                        and schema is not None
                        and not schema.model_fields[name].is_required()
                        and column
                        and column.python_type in (int, float, Decimal, date, datetime)
                        and route.action == "create"
                    ):
                        continue
                    else:
                        data[name] = value
            try:
                if inlines:
                    async with ctx.session.begin_nested():
                        if route.action == "delete" and item is not None:
                            for inline in inlines:
                                await inline.save(item, resource.pk.name, form_data, "delete")
                        saved = await records.persist(route.action, data, item, by_name=True)
                        if route.action != "delete":
                            for inline in inlines:
                                await inline.save(saved, resource.pk.name, form_data, route.action)
                    item = saved
                else:
                    item = await records.persist(route.action, data, item, by_name=True)
            except RequestError as error:
                if error.status != 422:
                    raise
                rows = await form_fields(route, records, names, None, data=data)
                submitted: list[tuple[Inline, list[InlineRow]]] = []
                for inline in inlines:
                    try:
                        submitted.append((inline, inline.rows(form_data)))
                    except RequestError:
                        if item is not None:
                            inlines = await load_inlines(
                                renderer.registry,
                                records,
                                declarations,
                                await records.get(ctx.request.path_params["item_id"]),
                            )
                        submitted = [(section, section.rows()) for section in inlines]
                        break
                return await renderer.page(
                    ctx,
                    template,
                    title,
                    fields=rows,
                    inlines=submitted,
                    operation=route.action,
                    error=str(error),
                    actions=actions,
                    status=422,
                )
        key = getattr(item, resource.pk.name) if item is not None else ""
        target = actions.get("read", "").replace("{item_id}", str(key))
        if route.action == "delete" or not target:
            target = actions.get("list", ctx.url(HOME_PATH))
        return navigate(ctx.request, target)

    rows = await form_fields(route, records, names, item)
    return await renderer.page(
        ctx,
        template,
        title,
        fields=rows,
        inlines=[(inline, inline.rows()) for inline in inlines],
        operation=route.action,
        actions=actions,
    )


async def form_fields(
    route: Route, records: Records, names: list[str], item: Base | None, *, data: Json | None = None
) -> list[Json]:
    resource = records.resource
    schema = resource.schemas.get(route.action)
    result: list[Json] = []
    for name in names:
        value = (data or {}).get(
            name, None if item is None or name in resource.relations else getattr(item, name, None)
        )
        column = resource.columns.get(name)
        relation_name = resource.foreign_relations.get(name, name)
        relation = resource.relations.get(relation_name)
        kind, options, multiple = "text", [], False
        if relation is not None and relation.relation is not None:
            kind = "select"
            multiple = bool(relation.relation.uselist)
            target = records.fields.target(resource, relation_name, f"form.{name}")
            choices = (
                await records.ctx.session.scalars(
                    select(target.model)
                    .where(*await target.scope(records.ctx))
                    .order_by(target.pk.attribute)
                )
            ).all()
            if target.pk.name not in target.aliases:
                raise forbidden()
            label = target.config.relation_label
            if label not in target.aliases or label not in target.columns:
                label = target.pk.name
            options = [
                (
                    getattr(option, target.pk.name),
                    getattr(option, label, getattr(option, target.pk.name)),
                )
                for option in choices
            ]
            if item is not None and data is None and column is None:
                related = await records.related(resource, name, [item])
                value = [
                    getattr(child, target.pk.name)
                    for child in related.get(getattr(item, resource.pk.name), [])
                ]
        elif column is not None:
            kind = {
                int: "number",
                float: "number",
                Decimal: "number",
                bool: "checkbox",
                date: "date",
                datetime: "datetime-local",
            }.get(column.python_type, "text")
            if column.column is not None:
                spec = field_type_for(column.column.type)
                if spec is not None:
                    kind = spec.widget
            if kind == "datetime-local" and isinstance(value, datetime):
                value = value.isoformat()[:19]
            if isinstance(value, (list, dict)):
                value = json.dumps(value, ensure_ascii=False)
        result.append(
            {
                "name": name,
                "label": resource.config.labels.get(name, name.replace("_", " ").title()),
                "kind": kind,
                "value": value,
                "options": options,
                "multiple": multiple,
                "selected": list(map(str, value))
                if kind == "select" and is_array(value)
                else [str(value)],
                "required": schema is not None and schema.model_fields[name].is_required(),
                "template": widgets.get(kind, widgets["text"]),
            }
        )
    return result
