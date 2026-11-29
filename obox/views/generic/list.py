from __future__ import annotations

from collections.abc import Sequence
from csv import QUOTE_ALL, writer
from datetime import UTC, date, datetime, time
from io import StringIO
from typing import Any, Literal
from unicodedata import normalize
from zoneinfo import ZoneInfo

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
from obox.db.query import CollectionQuery, OrderTerm
from obox.resources import ModelResource
from obox.views.generic._model import (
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
    export_csv = False
    object_list: Sequence[ModelT]

    def check(self) -> None:
        super().check()
        if not isinstance(self.view, ViewConfig):
            raise ImproperlyConfigured("Provide a ViewConfig for view.")
        if self.page_size is not None and (
            type(self.page_size) is not int or not 1 <= self.page_size <= 100
        ):
            raise ImproperlyConfigured("Choose a page size between 1 and 100.")

    def _collection_url(self, url: URL | None = None, **updates: int) -> str:
        params = {**self.request.query_params, **updates}
        target = self.request.url if url is None else url
        return str(target.include_query_params(**params))

    async def _rows(
        self,
        resource: ModelResource[ModelT],
        page: Page[ModelT],
        columns: Sequence[str],
        groups: tuple[str, ...],
        counts: dict[tuple[Any, ...], int],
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
                    "url": url,
                    "groups": headers,
                }
            )
        return rows

    def get_template_names(self) -> list[str]:
        return self.model_template_names(self.bound_resource().model, "grid")

    async def get_columns(self, resource: ModelResource[ModelT]) -> dict[str, Column]:
        return field_options(resource)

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
        if self.export_csv:
            query_keys.add("format")
        params = parameters(request.query_params.multi_items(), query_keys)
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
        rows = await self._rows(resource, page, columns, groups, counts)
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
            "layout": self.layout,
            "export_url": str(request.url.include_query_params(format="csv"))
            if self.export_csv
            else None,
            "total": page.total,
            "add_url": await self.write_url("create", resource),
            "language_url": lambda code: self._collection_url(URL(language_url(request, code))),
            "previous_url": self._collection_url(page=number - 1) if page.has_previous else None,
            "next_url": self._collection_url(page=number + 1) if page.has_next else None,
        }
        return self.render_to_response(await invoke(self.get_context_data, **context))
