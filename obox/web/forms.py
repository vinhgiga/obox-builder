import json
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from types import UnionType
from typing import Annotated, TypeAliasType, Union, get_args, get_origin

from pydantic import ValidationError
from sqlalchemy import select
from starlette.datastructures import FormData
from starlette.responses import Response

from obox.apps.registry import HOME_ROUTE, Route
from obox.contrib.auth import csrf_check
from obox.contrib.files.fields import ACCESS
from obox.contrib.files.web import display_files, file_url, upload_urls
from obox.core.callbacks import invoke
from obox.core.errors import RequestError, forbidden
from obox.core.i18n import gettext_noop
from obox.db import Base
from obox.db.types import FieldName, field_name
from obox.query.state import Json, is_array
from obox.resource.service import InlineChanges, Records
from obox.schema import Schema
from obox.schema.choices import choice_options
from obox.schema.registry import field_type_for, widgets
from obox.web.context import Context
from obox.widgets import Autocomplete, Select

from .grid import action_links, action_routes, display_value, field_kind, field_label
from .http import navigate
from .inlines import Inline, InlineRow, load_inlines, read_inline_tables
from .render import Renderer, label


def accepts_list(annotation: object) -> bool:
    origin = get_origin(annotation) or annotation
    if isinstance(origin, TypeAliasType):
        return accepts_list(origin.__value__)
    if origin is Annotated:
        return accepts_list(get_args(annotation)[0])
    if origin in (Union, UnionType):
        return any(map(accepts_list, get_args(annotation)))
    return origin is list


async def standalone_form_route(route: Route, ctx: Context, renderer: Renderer) -> Response:
    assert route.form is not None
    form = route.form()
    schema: type[Schema] = form.schema
    status = 200
    error = ""
    values: dict[str, object]
    if route.method == "POST":
        submitted = await ctx.request.form()
        csrf_check(ctx.csrf_token, str(submitted.get("_csrf", "")))
        values = {name: value for name, value in submitted.items() if name != "_csrf"}
        for name, field in schema.model_fields.items():
            if accepts_list(field.annotation):
                values[name] = submitted.getlist(name)
        try:
            data = schema.model_validate(values, by_name=True, by_alias=False)
        except ValidationError as exc:
            issue = exc.errors(include_input=False)[0]
            field_name = ".".join(map(str, issue["loc"]))
            message = ctx.locale.gettext(issue["msg"])
            error = f"{ctx.locale.gettext(label(field_name))}: {message}" if field_name else message
            status = 422
        else:
            handle = getattr(form, "handle", None)
            assert handle is not None
            await invoke(handle, ctx, data)
            return navigate(ctx.request, ctx.url(form.success_url))
    else:
        values = {
            name: field.get_default(
                call_default_factory=not field.default_factory_takes_validated_data
            )
            for name, field in schema.model_fields.items()
            if not field.is_required()
        }

    get_context = getattr(form, "get_context", None)
    context: Mapping[str, object] = (
        await invoke(get_context, ctx) if get_context is not None else {}
    )
    fields = {
        name: {
            "name": name,
            "label": ctx.locale.gettext(field.title or label(name)),
            "value": values.get(name),
        }
        for name, field in schema.model_fields.items()
    }
    return await renderer.page(
        ctx,
        form.template,
        ctx.locale.gettext(label(route.path.rsplit("/", 1)[-1])),
        route=route,
        status=status,
        **{**context, "fields_by_name": fields, "error": error},
    )


async def form_route(route: Route, ctx: Context, renderer: Renderer, records: Records) -> Response:
    resource = records.resource
    item = (
        await records.get(ctx.request.path_params["item_id"])
        if "item_id" in ctx.request.path_params
        else None
    )
    operation = route.action
    record_id = str(getattr(item, resource.pk.name)) if item is not None else None
    routes = action_routes(renderer, route, ctx)
    actions = action_links(ctx, routes, record_id)
    if operation == "read":
        assert item is not None
        assert record_id is not None
        assert route.page is not None
        record = (await records.serialize(resource, [item]))[0]
        tables, inline_kinds = read_inline_tables(records, record)
        return await renderer.page(
            ctx,
            "obox/detail.html",
            ctx.locale.gettext(label(route.page.name)),
            route=route,
            operation=operation,
            record=record,
            fields=await readonly_fields(ctx, records, record, record_id),
            inlines=[(title, rows) for title, _, rows in tables if rows],
            inline_tables=tables,
            inline_kinds=inline_kinds,
            display_value=display_value,
            actions=actions,
        )

    submit = (
        route
        if route.method == "POST"
        else next(
            candidate
            for candidate in renderer.registry.routes
            if candidate.page is route.page
            and candidate.surface == route.surface
            and candidate.method == "POST"
            and candidate.action == operation
        )
    )
    form_action = (
        ctx.url_for(submit, item_id=record_id) if record_id is not None else ctx.url_for(submit)
    )
    title = ctx.locale.gettext(route.action.title())
    if route.page:
        message = {
            "create": gettext_noop("Create {resource}"),
            "update": gettext_noop("Update {resource}"),
            "delete": gettext_noop("Delete {resource}"),
        }[operation]
        title = ctx.locale.gettext(
            message, resource=ctx.locale.gettext(route.page.name.replace("_", " "))
        )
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
    inline_names = resource.inlines(operation)
    names = [
        name
        for name in names
        if name not in inline_names
        and (
            name not in resource.attachments
            or (ctx.allows(ACCESS) and (operation == "create" or name in resource.aliases))
        )
    ]
    form_data: FormData | None = None
    if ctx.request.method == "POST":
        form_data = await ctx.request.form()
        csrf_check(ctx.csrf_token, str(form_data.get("_csrf", "")))
    inlines = await load_inlines(records, operation, item, renderer.registry.permissions, form_data)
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
                if name in resource.attachments and value is None:
                    continue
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
                            schema is not None
                            and choice_options(schema.model_fields[name].annotation)[1]
                        )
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
                for name, widget in route.form_widgets.items():
                    value = form_data.get(name)
                    if isinstance(widget, Select) and (
                        not isinstance(value, str) or value not in widget.options
                    ):
                        raise RequestError(
                            422,
                            "INVALID_INPUT",
                            gettext_noop("Select a valid option"),
                            name,
                        )
                changes: dict[str, InlineChanges] = {}
                if operation != "delete":
                    for inline in inlines:
                        data[inline.name], changes[inline.name] = inline.input(form_data)
                item = await records.persist(
                    operation, data, item, by_name=True, inline_changes=changes
                )
            except RequestError as error:
                if error.status != 422:
                    raise
                await ctx.session.rollback()
                rows = await form_fields(ctx, route, records, names, None, record_id, data=data)
                submitted: list[tuple[Inline, list[InlineRow]]] = []
                for inline in inlines:
                    try:
                        submitted.append((inline, inline.rows(form_data)))
                    except RequestError:
                        if item is not None:
                            inlines = await load_inlines(
                                records,
                                operation,
                                await records.get(ctx.request.path_params["item_id"]),
                                renderer.registry.permissions,
                            )
                        submitted = [(section, section.rows()) for section in inlines]
                        break
                return await renderer.page(
                    ctx,
                    template,
                    title,
                    route=route,
                    fields=rows,
                    inlines=submitted,
                    operation=route.action,
                    form_action=form_action,
                    error=str(error),
                    actions=actions,
                    status=422,
                )
        destination = "read"
        if operation in {"create", "update"}:
            save_action = form_data.get("_save")
            if save_action == "create" and "create" in actions:
                destination = "create"
            elif save_action == "update" and "update" in actions and item is not None:
                destination = "update"
        target_route = routes.get(destination) if operation != "delete" else None
        if target_route is not None and destination == "create":
            target = ctx.url_for(target_route)
        elif target_route is not None and item is not None:
            target = ctx.url_for(target_route, item_id=str(getattr(item, resource.pk.name)))
        else:
            target = actions.get("list") or ctx.url_for(HOME_ROUTE)
        return navigate(ctx.request, target)

    rows = await form_fields(ctx, route, records, names, item, record_id)
    tables = []
    inline_kinds = []
    if operation == "delete" and item is not None and "read" in actions:
        try:
            record = (await records.serialize(resource, [item]))[0]
        except RequestError as error:
            if error.status != 403:
                raise
        else:
            for name in inline_names:
                record.pop(resource.public_name(name), None)
            tables, inline_kinds = read_inline_tables(records, record)
            rows = await readonly_fields(ctx, records, record, record_id)
    return await renderer.page(
        ctx,
        template,
        title,
        route=route,
        fields=rows,
        inlines=[(inline, inline.rows(read_only=operation == "delete")) for inline in inlines],
        inline_tables=tables,
        inline_kinds=inline_kinds,
        operation=route.action,
        form_action=form_action,
        actions=actions,
    )


async def readonly_fields(
    ctx: Context, records: Records, data: Json, record_id: str | None
) -> list[Json]:
    resource = records.resource
    names = {alias: name for name, alias in resource.aliases.items()}
    fields: list[Json] = []
    for alias, value in data.items():
        name = names.get(alias, alias)
        schema_field = resource.schemas["read"].model_fields.get(name)
        if schema_field is not None and isinstance(value, str):
            options, _ = choice_options(schema_field.annotation)
            value = options.get(value, value)
        field: Json = {
            "label": field_label(resource, name),
            "value": display_value(value) if name in resource.relations else value,
            "value_type": field_kind(resource, name),
            "template": "obox/widgets.html",
        }
        if name in resource.attachments:
            field.update(
                template=widgets["attachment"],
                url=file_url(ctx, resource, resource.public_name(name), "file_create"),
                files=await display_files(ctx, resource, name, value, record_id, editing=False),
            )
        fields.append(field)
    return fields


async def form_fields(
    ctx: Context,
    route: Route,
    records: Records,
    names: list[str],
    item: Base | None,
    record_id: str | None,
    *,
    data: Json | None = None,
) -> list[Json]:
    resource = records.resource
    schema = resource.schemas.get(route.action)
    result: list[Json] = []
    for name in names:
        value = (data or {}).get(
            name, None if item is None or name in resource.relations else getattr(item, name, None)
        )
        column = resource.columns.get(name)
        if name in resource.attachments:
            files = await display_files(ctx, resource, name, value, record_id, editing=True)
            rule = resource.attachments[name]
            user = records.ctx.user
            creating = route.action == "create"
            urls = upload_urls(
                ctx, resource, name if creating else resource.public_name(name), creating=creating
            )
            result.append(
                {
                    "name": name,
                    "label": field_label(resource, name),
                    "url": urls["create"],
                    "urls": urls,
                    "record_id": record_id,
                    "actor": str(user.id) if user else "",
                    "files": files,
                    "value": json.dumps([file["id"] for file in files]),
                    "accept": ",".join(extension for extension, _ in rule.types),
                    "max_count": rule.max_count,
                    "template": widgets["attachment"],
                }
            )
            continue
        relation_name = resource.foreign_relations.get(name, name)
        relation = resource.relations.get(relation_name)
        kind, options, multiple = "text", [], False
        widget = route.form_widgets.get(name)
        schema_field = schema.model_fields[name] if schema is not None else None
        inferred, _ = (
            choice_options(schema_field.annotation)
            if widget is None and schema_field is not None and column is not None
            else ({}, False)
        )
        select_options = widget.options if isinstance(widget, Select) else inferred or None
        if select_options is not None:
            kind = "select"
            options = list(select_options.items())
            if (
                item is None
                and data is None
                and schema_field is not None
                and route.action == "create"
                and widget is None
            ):
                default = schema_field.default
                if isinstance(default, str) and default in select_options:
                    value = default
            if value not in (None, "") and str(value) not in select_options:
                options.append((str(value), str(value)))
        elif isinstance(widget, Autocomplete):
            kind = "autocomplete"
            if widget.options is not None:
                options = list(await invoke(widget.options, ctx))
            else:
                assert column is not None
                choices = await ctx.session.scalars(
                    select(column.attribute)
                    .distinct()
                    .where(*await resource.scope(ctx))
                    .where(column.attribute.is_not(None))
                    .order_by(column.attribute)
                    .limit(200)
                )
                options = list(map(str, choices))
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
        elif column is not None and select_options is None:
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
        if isinstance(widget, Select):
            kind = "select"
        elif isinstance(widget, Autocomplete):
            kind = "autocomplete"
        result.append(
            {
                "name": name,
                "label": field_label(resource, name),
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
