from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from csv import QUOTE_ALL, writer
from datetime import UTC, date, datetime, time
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from typing import Any, Literal
from unicodedata import normalize
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm.attributes import InstrumentedAttribute
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import UnaryExpression
from starlette.datastructures import URL

from obox.conf import settings
from obox.core.async_utils import invoke
from obox.core.exceptions import ImproperlyConfigured, NotFound, PermissionDenied
from obox.core.pagination import Page
from obox.db.query import CollectionQuery, OrderTerm, field_kind
from obox.resources import ModelResource
from obox.views.generic._model import (
    GRID_PAGE_SIZE_PARAM,
    Column,
    ModelContextMixin,
    ModelT,
    ModelTemplateMixin,
    field_options,
)
from obox.views.generic._query import ViewConfig
from obox.web.dates import format_temporal_value
from obox.web.i18n import language_url, resolve_language
from obox.web.query import parameters

SummaryMetric = Literal[
    "empty",
    "filled",
    "unique",
    "percent-empty",
    "percent-filled",
    "percent-unique",
    "sum",
    "average",
    "minimum",
    "maximum",
]
_SUMMARY_METRICS = frozenset(
    {
        "empty",
        "filled",
        "unique",
        "percent-empty",
        "percent-filled",
        "percent-unique",
        "sum",
        "average",
        "minimum",
        "maximum",
    }
)
_NUMERIC_SUMMARIES = frozenset({"sum", "average", "minimum", "maximum"})


def _sort_term(resource: ModelResource[Any], term: Any) -> OrderTerm | None:
    descending = False
    if isinstance(term, str):
        field = term.removeprefix("-")
        descending = term.startswith("-")
    else:
        if isinstance(term, UnaryExpression):
            if term.modifier not in {operators.asc_op, operators.desc_op}:
                return None
            descending = term.modifier is operators.desc_op
            term = term.element
        if isinstance(term, InstrumentedAttribute):
            key: Any = term.key
            field = (
                key if isinstance(key, str) and getattr(resource.model, key, None) is term else ""
            )
        else:
            key = getattr(term, "key", None)
            table = getattr(term, "table", None)
            field = next(
                (
                    name
                    for name, spec in resource.specs.items()
                    if spec.column.key == key and spec.column.table is table
                ),
                "",
            )
    if field not in resource.query_fields["ordering"]:
        return None
    return {"field": field, "descending": descending}


class GridView(ModelTemplateMixin, ModelContextMixin[ModelT]):
    page_size: int | None = None
    view = ViewConfig()
    layout: Literal["grid", "gallery", "list"] = "grid"
    view_name: str | None = None
    export_csv = False
    summaries: Mapping[str, SummaryMetric] = {}
    object_list: Sequence[ModelT]

    def check(self) -> None:
        super().check()
        if not isinstance(self.view, ViewConfig):
            raise ImproperlyConfigured("Provide a ViewConfig for view.")
        if self.page_size is not None and (
            type(self.page_size) is not int or not 1 <= self.page_size <= 100
        ):
            raise ImproperlyConfigured("Choose a page size between 1 and 100.")
        if not isinstance(self.summaries, Mapping):
            raise ImproperlyConfigured("Summaries must map field names to summary metrics.")
        if self.summaries and self.layout != "grid":
            raise ImproperlyConfigured("Summaries are only available for the grid layout.")
        configured_resource = self.resource
        if isinstance(configured_resource, type):
            configured_resource = configured_resource()
        visible_fields = set(configured_resource.readable if self.fields is None else self.fields)
        for name, metric in self.summaries.items():
            if name not in configured_resource.specs or name not in visible_fields:
                raise ImproperlyConfigured(f"Summary field {name!r} must be visible in the grid.")
            if not isinstance(metric, str) or metric not in _SUMMARY_METRICS:
                raise ImproperlyConfigured(f"Unsupported summary metric {metric!r}.")
            field = configured_resource.specs[name].column
            if "obox_files" in field.info or isinstance(field.type, sa.JSON):
                raise ImproperlyConfigured(f"Summary field {name!r} has an unsupported type.")
            if metric in _NUMERIC_SUMMARIES and field_kind(field) != "number":
                raise ImproperlyConfigured(
                    f"Summary metric {metric!r} requires a numeric field: {name!r}."
                )

    def _collection_url(self, url: URL | None = None, **updates: int) -> str:
        params = {**self.request.query_params, **updates}
        params.pop("grid_rows", None)
        target = self.request.url if url is None else url
        return str(target.remove_query_params("grid_rows").include_query_params(**params))

    async def _rows(
        self,
        resource: ModelResource[ModelT],
        page: Page[ModelT],
        columns: Sequence[str],
        groups: tuple[str, ...],
        counts: dict[tuple[Any, ...], int],
        navigation_params: Mapping[str, str],
        page_size: int,
    ) -> list[dict[str, Any]]:
        rows = []
        previous: tuple[Any, ...] = ()
        zone = ZoneInfo(settings.TIME_ZONE) if settings.configured else UTC
        use_tz = settings.USE_TZ if settings.configured else True
        language = resolve_language(self.request)
        for obj in page.items:
            url = None
            if "detail" in self.route_names and self.has_model_permission(resource.model, "view"):
                try:
                    await resource.check_permission("retrieve", obj)
                except (NotFound, PermissionDenied):
                    pass
                else:
                    if "read_detail" in self.route_names:
                        if self.has_model_permission(resource.model, "read"):
                            url = self.route_url(
                                "detail", pk=str(getattr(obj, resource.lookup_name))
                            )
                    elif self.has_model_permission(resource.model, "change"):
                        url = await self.write_url("update", resource, obj)
            keys = tuple(getattr(obj, name) for name in groups)
            headers = []
            for index, name in enumerate(groups, 1):
                prefix = keys[:index]
                if prefix != previous[:index]:
                    value = keys[index - 1]
                    if isinstance(value, (date, datetime, time)):
                        value = format_temporal_value(value, language, zone, use_tz=use_tz)
                    else:
                        value = resource.specs[name].serialize(value)
                    headers.append(
                        {
                            "depth": index,
                            "key": sha256(repr(prefix).encode()).hexdigest(),
                            "count": counts.get(prefix, 1),
                            "label": name.replace("_", " ").capitalize(),
                            "value": value,
                        }
                    )
            previous = keys
            values = []
            for name in columns:
                value = self.display_value(obj, name)
                if isinstance(value, (date, datetime, time)):
                    value = format_temporal_value(value, language, zone, use_tz=use_tz)
                values.append(value)
            rows.append(
                {
                    "pk": getattr(obj, resource.pk_name),
                    "values": values,
                    "url": (
                        str(
                            URL(url).include_query_params(
                                **navigation_params, **{GRID_PAGE_SIZE_PARAM: str(page_size)}
                            )
                        )
                        if url
                        else None
                    ),
                    "groups": headers,
                }
            )
        return rows

    def get_template_names(self) -> list[str]:
        return self.model_template_names(self.bound_resource().model, "grid")

    async def get_columns(self, resource: ModelResource[ModelT]) -> dict[str, Column]:
        return field_options(resource)

    async def _summary_values(
        self,
        resource: ModelResource[ModelT],
        collection: CollectionQuery,
        columns: Sequence[str],
        total: int,
    ) -> dict[str, dict[str, str]]:
        summaries = {name: metric for name, metric in self.summaries.items() if name in columns}
        if len(summaries) != len(self.summaries):
            raise ImproperlyConfigured(
                "Summary fields must be included in the visible grid fields."
            )
        if not summaries:
            return {}

        query = await resource._list_query(collection)
        base = (
            query.order_by(None)
            .with_only_columns(
                resource.pk.label("_summary_pk"),
                *(
                    getattr(resource.model, name).label(f"_summary_{index}")
                    for index, name in enumerate(summaries)
                ),
                maintain_column_froms=True,
            )
            .distinct()
            .subquery()
        )
        expressions: list[Any] = []
        for index, (name, metric) in enumerate(summaries.items()):
            value = base.c[f"_summary_{index}"]
            spec = resource.specs[name]
            empty: sa.ColumnElement[bool] = value.is_(None)
            if isinstance(spec.column.type, sa.String) and not isinstance(
                spec.column.type, sa.Enum
            ):
                empty = sa.or_(empty, value == "")
            expression: Any
            if metric in {"empty", "percent-empty"}:
                expression = sa.func.coalesce(sa.func.sum(sa.case((empty, 1), else_=0)), 0)
            elif metric in {"filled", "percent-filled"}:
                expression = sa.func.coalesce(sa.func.sum(sa.case((sa.not_(empty), 1), else_=0)), 0)
            elif metric in {"unique", "percent-unique"}:
                expression = sa.func.count(sa.distinct(value))
            elif metric == "sum":
                expression = sa.func.sum(value)
            elif metric == "average":
                expression = sa.func.avg(value)
            elif metric == "minimum":
                expression = sa.func.min(value)
            else:
                expression = sa.func.max(value)
            expressions.append(expression)

        row = (await resource._session().execute(sa.select(*expressions).select_from(base))).one()
        values: dict[str, dict[str, str]] = {}
        for (name, metric), value in zip(summaries.items(), row, strict=True):
            if metric.startswith("percent-"):
                formatted = f"{value / total:.1%}" if total else "0%"
            elif isinstance(value, int):
                formatted = f"{value:,}"
            elif isinstance(value, float | Decimal):
                formatted = f"{value:,.2f}".rstrip("0").rstrip(".")
            elif value is None:
                formatted = ""
            else:
                formatted = str(value)
            values[name] = {"metric": metric, "value": formatted}
        return values

    def display_value(self, obj: ModelT, name: str) -> Any:
        value = getattr(obj, name)
        if isinstance(value, (date, datetime, time)):
            return value
        return self.bound_resource().specs[name].serialize(value)

    async def _csv(
        self, resource: ModelResource[ModelT], state: CollectionQuery, columns: Sequence[Column]
    ) -> Response:
        def cell(value: Any) -> Any:
            if isinstance(value, str) and normalize("NFKC", value).lstrip().startswith(
                ("=", "+", "-", "@")
            ):
                return "\t" + value
            return value

        result = await resource.list(collection=state)
        output = StringIO(newline="")
        csv = writer(output, quoting=QUOTE_ALL)
        csv.writerow([cell(column["label"]) for column in columns])
        for obj in result.items:
            csv.writerow(cell(getattr(obj, column["name"])) for column in columns)
        return Response(
            output.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="records.csv"',
                "Cache-Control": "private, no-store",
            },
        )

    async def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        resource = self.bound_resource()
        query_keys = {"page", "q", "filter", "ordering", "group"}
        if self.layout == "grid":
            query_keys.add("grid_rows")
        if self.export_csv:
            query_keys.add("format")
        params = parameters(request.query_params.multi_items(), query_keys)
        grid_rows = params.pop("grid_rows", None)
        if grid_rows is not None and (grid_rows != "1" or "format" in params):
            raise NotFound("Invalid grid request.")
        if self.view.sort:
            params.setdefault("ordering", ",".join(self.view.sort))
        if self.view.group:
            params.setdefault("group", ",".join(self.view.group))
        state = resource.collection(
            params,
            default_filter=self.view.filter,
            zone=ZoneInfo(settings.TIME_ZONE) if settings.configured else UTC,
        )
        sort = state.sort
        if "ordering" not in params:
            ordering = resource.get_queryset()._order_by_clauses or resource.ordering
            sort = [
                display_term
                for term in ordering
                if (display_term := _sort_term(resource, term)) is not None
            ]
        fields = await invoke(self.get_columns, resource)
        selected = resource.readable if self.fields is None else self.fields
        columns = tuple(name for name in dict.fromkeys(selected) if name in fields)
        if params.get("format") == "csv":
            return await self._csv(resource, state, [fields[name] for name in columns])
        if "format" in params:
            raise NotFound("Invalid format.")
        try:
            number = int(params.get("page", "1"))
        except ValueError as exc:
            raise NotFound("Invalid page.") from exc
        size = self.page_size or min(resource.page_size or 50, 100)
        page = await resource.paginate(number, page_size=size, collection=state)
        self.object_list = page.items
        groups = tuple(term["field"] for term in state.group)
        counts = await resource.group_counts(state, page)
        navigation_params = {
            "_obox_grid_page": str(number),
            "_obox_grid_filter": json.dumps(state.filter, separators=(",", ":")),
        }
        if state.search:
            navigation_params["_obox_grid_q"] = state.search
        for name in ("ordering", "group"):
            if name in params:
                navigation_params[f"_obox_grid_{name}"] = params[name]
        rows = await self._rows(
            resource, page, columns, groups, counts, navigation_params, size
        )
        summary_values = (
            await self._summary_values(resource, state, columns, page.total)
            if self.layout == "grid" and not grid_rows
            else {}
        )
        context = {
            **kwargs,
            "title": resource.model.__name__,
            "object_list": self.object_list,
            "page": page,
            "columns": [
                {**fields[name], "primary": index == 0} for index, name in enumerate(columns)
            ],
            "query": {
                "filter": state.filter,
                "sort": sort,
                "group": state.group,
                "search": state.search,
                "searchable": bool(resource.query_fields["search"]),
                "fields": [fields[name] for name in resource.query_fields["filter"]],
                "ordering_fields": [fields[name] for name in resource.query_fields["ordering"]],
                "group_fields": [
                    fields[name] for name in resource.query_fields["group"] if self.layout == "grid"
                ],
            },
            "rows": rows,
            "grid_rows": bool(grid_rows),
            "row_indexes": page.is_paginated and not groups,
            "layout": self.layout,
            "view_name": self.view_name,
            "summary_values": summary_values,
            "export_url": str(request.url.include_query_params(format="csv"))
            if self.export_csv
            else None,
            "total": page.total,
            "add_url": (
                str(
                    URL(add_url).include_query_params(
                        **navigation_params, **{GRID_PAGE_SIZE_PARAM: str(size)}
                    )
                )
                if not grid_rows and (add_url := await self.write_url("create", resource))
                else None
            ),
            "language_url": lambda code: self._collection_url(URL(language_url(request, code))),
            "previous_url": self._collection_url(page=number - 1) if page.has_previous else None,
            "next_url": self._collection_url(page=number + 1) if page.has_next else None,
        }
        return await self._render_to_response(await invoke(self.get_context_data, **context))
