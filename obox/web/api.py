import contextlib
from inspect import Parameter, signature
from typing import Any, get_type_hints

from fastapi import Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError, create_model
from pydantic.alias_generators import to_camel
from starlette.responses import JSONResponse

from obox.apps.registry import Route
from obox.core.callbacks import invoke
from obox.core.errors import RequestError
from obox.query.state import QueryState, parse_query
from obox.resource.service import Records
from obox.web.context import Context

from .http import body


def action_schema(route: Route) -> tuple[type[BaseModel], str, Any]:
    assert route.page is not None
    function = getattr(route.page.view, route.custom)
    annotations = get_type_hints(function)
    fields: dict[str, Any] = {}
    for name, param in signature(function).parameters.items():
        if name == "self" or annotations.get(name) is Context:
            continue
        if name not in annotations or param.kind in {
            Parameter.VAR_KEYWORD,
            Parameter.VAR_POSITIONAL,
        }:
            raise ValueError(
                f"Custom action {function.__qualname__}: parameters require annotations"
            )
        fields[name] = (
            annotations[name],
            ... if param.default is Parameter.empty else param.default,
        )
    if len(fields) == 1:
        name, (annotation, _) = next(iter(fields.items()))
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            return annotation, name, annotations.get("return")
    schema = create_model(
        f"{route.page.view.__name__}{route.custom.title()}Input",
        __config__=ConfigDict(alias_generator=to_camel, extra="forbid"),
        **fields,
    )
    return schema, "", annotations.get("return")


async def run_api(route: Route, ctx: Context, records: Records) -> Response:
    if route.custom:
        assert route.page is not None
        schema, arg, return_type = action_schema(route)
        args: dict[str, Any] = {}
        if schema.model_fields:
            raw = (
                dict(ctx.request.query_params) if route.method == "GET" else await body(ctx.request)
            )
            try:
                value = schema.model_validate(raw)
            except ValidationError as error:
                first = error.errors()[0]
                raise RequestError(
                    422, "INVALID_INPUT", first["msg"], ".".join(map(str, first["loc"]))
                ) from error
            args = (
                {arg: value}
                if arg
                else {name: getattr(value, name) for name in schema.model_fields}
            )
        function = getattr(route.page.view(ctx), route.custom)
        args.update(
            {name: ctx for name, kind in get_type_hints(function).items() if kind is Context}
        )
        output = await invoke(function, **args)
        if isinstance(output, Response):
            return output
        if return_type is not None:
            output = TypeAdapter(return_type).validate_python(output)
        return JSONResponse(jsonable_encoder(output))
    if route.action in {"list", "query"}:
        if route.action == "query":
            query = parse_query(await body(ctx.request, query=True))
        else:
            data: dict[str, Any] = dict(ctx.request.query_params)
            for key in ("skip", "take"):
                if key in data:
                    with contextlib.suppress(ValueError):
                        data[key] = int(data[key])
            if data.get("withTotal") in {"true", "false"}:
                data["withTotal"] = data["withTotal"] == "true"
            query = parse_query(data)
        result, _, _ = await records.query(query)
        return JSONResponse(jsonable_encoder(result))
    item = (
        await records.get(ctx.request.path_params["item_id"])
        if "item_id" in ctx.request.path_params
        else None
    )
    if route.action != "read":
        raw = await body(ctx.request) if route.action in {"create", "update"} else None
        item = await records.persist(route.action, raw, item)
    if route.action == "delete":
        return Response(status_code=204)
    assert item is not None
    result = await records.serialize(records.resource, [item])
    return JSONResponse(
        jsonable_encoder(result[0]), status_code=201 if route.action == "create" else 200
    )


def api_contract(route: Route, definitions: dict[str, Any]) -> dict[str, Any]:
    if route.page is None or route.surface != "api":
        return {}
    page = route.page
    read_schema = page.resource.schemas["read"]
    model: type[BaseModel] | None = None
    status = "201" if route.action == "create" else "204" if route.action == "delete" else "200"
    extra: dict[str, Any] = {}

    def reference(schema: type[BaseModel], mode: Any) -> dict[str, str]:
        key = f"{page.app.label}_{page.name}_{schema.__name__}_{mode}"
        raw = schema.model_json_schema(mode=mode, ref_template="#/components/schemas/{model}")
        for name, definition in raw.pop("$defs", {}).items():
            definitions.setdefault(name, definition)
        definitions[key] = raw
        return {"$ref": f"#/components/schemas/{key}"}

    output: Any = {}
    if route.custom:
        model, _, return_type = action_schema(route)
        if (
            return_type is not None
            and isinstance(return_type, type)
            and issubclass(return_type, BaseModel)
        ):
            output = reference(return_type, "serialization")
    elif route.action == "query":
        model = QueryState
        output = {
            "type": "object",
            "required": ["data", "meta"],
            "properties": {
                "data": {"type": "array", "items": {"type": "object"}},
                "meta": {"type": "object"},
            },
        }
    elif route.action == "list":
        output = {
            "type": "object",
            "required": ["data", "meta"],
            "properties": {
                "data": {"type": "array", "items": reference(read_schema, "serialization")},
                "meta": {"type": "object"},
            },
        }
    elif route.action != "delete":
        output = reference(read_schema, "serialization")
        if route.action in {"create", "update"}:
            model = route.page.resource.schemas[route.action]
    if status != "204":
        extra["responses"] = {
            status: {
                "description": "Success",
                "content": {
                    "application/json": {"schema": output},
                },
            }
        }
    if model is not None and model.model_fields and route.method != "GET":
        extra["requestBody"] = {
            "required": True,
            "content": {
                "application/json": {"schema": reference(model, "validation")},
            },
        }
    if route.action == "query":
        extra.setdefault("responses", {}).update(
            {
                str(code): {"description": description}
                for code, description in [
                    (400, "Invalid query"),
                    (401, "Unauthorized"),
                    (403, "Forbidden"),
                    (422, "Query too complex"),
                    (500, "Internal error"),
                ]
            }
        )
    return extra
