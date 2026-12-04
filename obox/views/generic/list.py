from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from hashlib import sha256
from typing import Any, ClassVar, Literal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import Request, Response
from sqlalchemy.sql import operators
from starlette.datastructures import URL

from obox.conf import settings
from obox.core.exceptions import ImproperlyConfigured, InvalidQuery, NotFound, PermissionDenied
from obox.db.filters import FilterGroup
from obox.db.query import CollectionQuery, field_kind, filter_operators
from obox.resources import ModelResource
from obox.views.base import TemplateView
from obox.views.generic._model import model_page
from obox.web.dates import format_temporal_value
from obox.web.i18n import language_url, resolve_language, translate
from obox.web.query import parameters

SummaryMetric = Literal["count", "sum", "avg", "min", "max"]
_AGGREGATES = {name: getattr(sa.func, name) for name in ("count", "sum", "avg", "min", "max")}


class GridView(TemplateView):
    name = "Grid View"
    template_name = "obox/generic/grid.html"
    page_size: int | None = None
    field: Sequence[str] | None = None
    filter: FilterGroup | None = None
    sort: ClassVar[Sequence[str]] = []
    group: ClassVar[Sequence[str]] = []
    summaries: ClassVar[Mapping[str, SummaryMetric]] = {}

    @classmethod
    def validate(cls, resource: ModelResource[Any]) -> None:
        fields = resource.readable if cls.field is None else cls.field
        if isinstance(fields, str) or set(fields) - set(resource.readable):
            raise ImproperlyConfigured("Grid fields must be readable resource fields.")
        if cls.page_size is not None and (
            type(cls.page_size) is not int or not 1 <= cls.page_size <= 100
        ):
            raise ImproperlyConfigured("Choose a page size between 1 and 100.")
        if isinstance(cls.sort, str) or isinstance(cls.group, str):
            raise ImproperlyConfigured("Use sequences of fields for grid sort and group.")
        try:
            resource.collection(
                {"ordering": ",".join(cls.sort), "group": ",".join(cls.group)},
                default_filter=cls.filter,
                zone=ZoneInfo(settings.TIME_ZONE) if settings.configured else UTC,
            )
        except (InvalidQuery, TypeError) as exc:
            raise ImproperlyConfigured("Invalid grid filter, sort or group.") from exc
        for name, metric in cls.summaries.items():
            if name not in fields or metric not in _AGGREGATES:
                raise ImproperlyConfigured(f"Invalid grid summary for {name!r}.")
            column = resource.specs[name].column
            kind = field_kind(column)
            if (
                "obox_files" in column.info
                or isinstance(column.type, sa.JSON)
                or (metric in {"sum", "avg"} and kind != "number")
                or (
                    metric in {"min", "max"}
                    and kind not in {"number", "text", "date", "datetime", "time"}
                )
            ):
                raise ImproperlyConfigured(f"Summary {metric!r} cannot be used for {name!r}.")

    async def _summarize(
        self, resource: ModelResource[Any], state: CollectionQuery
    ) -> dict[str, Any]:
        if not self.summaries:
            return {}
        query = await resource._list_query(state)
        identities = query.order_by(None).with_only_columns(resource.pk, maintain_column_froms=True)
        aggregates = [
            _AGGREGATES[metric](getattr(resource.model, name))
            for name, metric in self.summaries.items()
        ]
        totals = await resource._session().execute(
            sa.select(*aggregates).where(resource.pk.in_(identities))
        )
        return {
            name: {"metric": metric, "value": value}
            for (name, metric), value in zip(self.summaries.items(), totals.one(), strict=True)
        }

    async def get(self, request: Request) -> Response:
        model = model_page(request, self.ctx)
        resource = model.resource
        params = parameters(
            request.query_params.multi_items(),
            {"page", "q", "filter", "ordering", "group", "grid_rows"},
        )
        fragment = params.pop("grid_rows", None)
        if fragment is not None and fragment != "1":
            raise NotFound("Invalid grid request.")
        if self.sort:
            params.setdefault("ordering", ",".join(self.sort))
        if self.group:
            params.setdefault("group", ",".join(self.group))
        zone = ZoneInfo(settings.TIME_ZONE) if settings.configured else UTC
        state = resource.collection(params, default_filter=self.filter, zone=zone)
        order = state.sort
        if "ordering" not in params:
            order = []
            for term in resource.get_queryset()._order_by_clauses or resource.get_ordering():
                column = getattr(term, "element", term)
                name = getattr(column, "key", None)
                if (
                    name in resource.query_fields["ordering"]
                    and getattr(column, "table", None) is resource.specs[name].column.table
                ):
                    order.append(
                        {
                            "field": name,
                            "descending": getattr(term, "modifier", None) is operators.desc_op,
                        }
                    )
        try:
            number = int(params.get("page", "1"))
        except ValueError as exc:
            raise NotFound("Invalid page.") from exc
        page = await resource.paginate(
            number, page_size=self.page_size or min(resource.page_size or 50, 100), collection=state
        )
        groups = [term["field"] for term in state.group]
        counts = await resource.group_counts(state, page)
        selected = list(dict.fromkeys(resource.readable if self.field is None else self.field))
        fields = {}
        for name in resource.readable:
            spec = resource.specs[name]
            kind = field_kind(spec.column)
            fields[name] = {
                "name": name,
                "kind": kind,
                "label": name.replace("_", " ").capitalize(),
                "choices": spec.choices,
                "nullable": spec.nullable,
                "required": spec.required,
                "operators": ["is_empty", "is_not_empty"]
                if "obox_files" in spec.column.info
                else filter_operators(kind),
            }

        language = resolve_language(request)
        use_tz = settings.USE_TZ if settings.configured else True

        def value(obj: Any, name: str) -> Any:
            raw = getattr(obj, name)
            if isinstance(raw, (date, datetime, time)):
                return format_temporal_value(raw, language, zone, use_tz=use_tz)
            return resource.specs[name].serialize(raw)

        rows = []
        previous: tuple[Any, ...] = ()
        for obj in page.items:
            keys = tuple(getattr(obj, name) for name in groups)
            headers = [
                {
                    "depth": i,
                    "key": sha256(repr(keys[:i]).encode()).hexdigest(),
                    "count": counts.get(keys[:i], 1),
                    "label": fields[name]["label"],
                    "value": value(obj, name),
                }
                for i, name in enumerate(groups, 1)
                if keys[:i] != previous[:i]
            ]
            previous = keys
            url = model.url(request, "read", obj)
            if url:
                try:
                    await resource.check_permission("retrieve", obj)
                except (NotFound, PermissionDenied):
                    url = None
            else:
                url = await model.write_url(request, "update", obj)
            rows.append(
                {
                    "pk": getattr(obj, resource.pk_name),
                    "groups": headers,
                    "values": [value(obj, name) for name in selected],
                    "url": url,
                }
            )

        def collection_url(url: URL = request.url, **updates: int) -> str:
            return str(
                url.include_query_params(**{**request.query_params, **updates}).remove_query_params(
                    "grid_rows"
                )
            )

        return await self.render(
            request,
            title=resource.model.__name__,
            grid_name=translate(request, self.name),
            resource=resource,
            object_list=page.items,
            page=page,
            rows=rows,
            total=page.total,
            columns=[{**fields[name], "primary": i == 0} for i, name in enumerate(selected)],
            query={
                "filter": state.filter,
                "sort": order,
                "group": state.group,
                "search": state.search,
                "searchable": bool(resource.query_fields["search"]),
                "fields": [fields[name] for name in resource.query_fields["filter"]],
                "ordering_fields": [fields[name] for name in resource.query_fields["ordering"]],
                "group_fields": [fields[name] for name in resource.query_fields["group"]],
            },
            grid_rows=bool(fragment),
            row_indexes=page.is_paginated and not groups,
            summary_values={} if fragment else await self._summarize(resource, state),
            add_url=None if fragment else await model.write_url(request, "create"),
            language_url=lambda code: collection_url(URL(language_url(request, code))),
            previous_url=collection_url(page=number - 1) if page.has_previous else None,
            next_url=collection_url(page=number + 1) if page.has_next else None,
        )
