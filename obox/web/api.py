import contextlib
from inspect import Parameter, signature
from typing import Any, get_type_hints
from urllib.parse import quote

from fastapi import Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError, create_model
from pydantic.alias_generators import to_camel
from starlette.responses import JSONResponse

from obox.apps.routes import ModelRoute, Route
from obox.contrib.auth import csrf_check
from obox.contrib.comments.web import comment_contract, comments_route
from obox.contrib.history.service import HistoryPage
from obox.core.callbacks import invoke
from obox.core.errors import RequestError
from obox.query.state import QueryState, parse_query
from obox.resource.service import Records
from obox.web.context import Context

from .http import body


def action_schema(route: ModelRoute) -> tuple[type[BaseModel], str, Any]:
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


async def run_api(route: ModelRoute, ctx: Context, records: Records) -> Response:
    if route.method not in {"GET", "HEAD"} and route.action != "query":
        csrf_check(ctx.csrf_token, ctx.request.headers.get("X-CSRF-Token", ""))
    if route.custom:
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


class Listed[T](BaseModel):
    data: list[T]
    meta: dict[str, int]


def api_contract(route: Route) -> tuple[Any, dict[str, Any]]:
    if route.surface == "api" and comments_route(route):
        return comment_contract(route)
    if not isinstance(route, ModelRoute) or route.surface != "api":
        return None, {}

    resource = route.resource
    read_schema = resource.schemas["read"]
    model: type[BaseModel] | None = None
    response_model: Any = None if route.action == "delete" else read_schema
    extra: dict[str, Any] = {}
    if "{item_id}" in route.path:
        extra["parameters"] = [
            {
                "name": "item_id",
                "in": "path",
                "required": True,
                "schema": TypeAdapter(resource.pk.python_type).json_schema(),
            }
        ]
    if route.custom:
        model, _, return_type = action_schema(route)
        response_model = (
            return_type
            if isinstance(return_type, type) and issubclass(return_type, BaseModel)
            else None
        )
    elif route.action == "query":
        model = QueryState
        response_model = Listed[dict[str, Any]]
        extra["responses"] = {
            code: {"description": description}
            for code, description in (
                ("400", "Invalid query"),
                ("401", "Unauthorized"),
                ("403", "Forbidden"),
                ("422", "Query too complex"),
                ("500", "Internal error"),
            )
        }
    elif route.action == "list":
        response_model = Listed.__class_getitem__(read_schema)
    elif route.action == "history":
        response_model = HistoryPage
        extra.setdefault("parameters", []).append(
            {
                "name": "before",
                "in": "query",
                "required": False,
                "schema": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1},
            }
        )
    elif route.action in {"create", "update"}:
        model = resource.schemas[route.action]

    if (
        model is not None
        and (model.model_fields or route.action == "create")
        and route.method != "GET"
    ):
        schema = model.model_json_schema()
        if "$defs" in schema:
            # Keep nested refs independent of the router prefix with a URL-compatible base.
            schema_id = quote(f"{route.method}:{route.path}", safe="")
            schema["$id"] = f"https://obox.invalid/schemas/{schema_id}"
        extra["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": schema}},
        }
    return response_model, extra
