from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import UTC
from typing import Any, ClassVar, Literal, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, TypeAdapter
from pydantic import ValidationError as SchemaError
from sqlalchemy.orm import Mapper
from starlette.datastructures import URL

from obox.conf import settings
from obox.core.async_utils import invoke
from obox.core.exceptions import (
    BuilderValidationError,
    ImproperlyConfigured,
    InvalidQuery,
    PermissionDenied,
    ResourceConflict,
    RuleViolation,
)
from obox.forms import Form, JSONField
from obox.resources import ModelResource, WriteAction
from obox.views.generic._model import GRID_CONTEXT_PARAMS, GRID_PAGE_SIZE_PARAM, ModelT
from obox.views.generic.base import TemplateResponseMixin
from obox.views.generic.detail import SingleObjectTemplateResponseMixin
from obox.web.http import form_media_type


class FormView(TemplateResponseMixin):
    initial: ClassVar[dict[str, Any]] = {}
    form_class: type[Form[Any]] = Form
    success_url: str | None = None
    prefix: str | None = None

    def check(self) -> None:
        super().check()
        if type(self).get_form is FormView.get_form:
            self.form_class()
        if (
            not self.success_url
            and type(self).get_success_url is FormView.get_success_url
            and type(self).form_valid is FormView.form_valid
        ):
            raise ImproperlyConfigured("Provide a success_url.")

    async def get_form(self) -> Form[Any]:
        return await self._form()

    async def _form(
        self, *, schema: type[BaseModel] | None = None, initial: dict[str, Any] | None = None
    ) -> Form[Any]:
        if self.request.method == "POST":
            if form_media_type(self.request) not in {
                "application/x-www-form-urlencoded",
                "multipart/form-data",
            }:
                raise BuilderValidationError({"__all__": ["Use form data."]})
            data = await self.request.form()
        else:
            data = None
        return self.form_class(
            data,
            schema=schema,
            initial={**(initial or {}), **deepcopy(self.initial)},
            prefix=self.prefix,
        )

    def get_success_url(self) -> str:
        if not self.success_url:
            raise ImproperlyConfigured("No URL to redirect to. Provide a success_url.")
        if self.success_url.startswith(("/", "http://", "https://")):
            return self.success_url
        return str(self.reverse(self.success_url))

    async def form_valid(self, form: Form[Any]) -> Response:
        return RedirectResponse(await invoke(self.get_success_url), status_code=303)

    async def form_invalid(self, form: Form[Any]) -> Response:
        return await self._render_to_response(
            await invoke(self.get_context_data, form=form), status_code=422
        )

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        if "form" not in kwargs:
            kwargs["form"] = await self.get_form()
        return cast(dict[str, Any], await invoke(super().get_context_data, **kwargs))

    async def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        return await self._render_to_response(await invoke(self.get_context_data))

    async def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        form = await self.get_form()
        return cast(
            Response,
            await invoke(self.form_valid if await form.is_valid() else self.form_invalid, form),
        )


class _RecordFormView(SingleObjectTemplateResponseMixin[ModelT], FormView):
    action: WriteAction
    fieldsets: Sequence[tuple[str | None, dict[str, Any]]] = ()
    template_name_suffix = "form"
    idempotent = False
    submit_action: Literal["save", "add_another", "continue"] = "save"

    def check(self) -> None:
        super().check()
        if (
            not self.success_url
            and not self.route_names.get("list")
            and type(self).get_success_url is _RecordFormView.get_success_url
        ):
            raise ImproperlyConfigured("Provide a success_url.")

    def get_success_url(self) -> str:
        if not self.success_url and (url := self.route_url("list")):
            return self._list_url() or url
        return super().get_success_url()

    def _form_query_params(self, *, include_grid_page_size: bool = False) -> dict[str, str]:
        names = set(GRID_CONTEXT_PARAMS)
        if include_grid_page_size:
            names.add(GRID_PAGE_SIZE_PARAM)
        return {
            name: values[0]
            for name in names
            if len(values := self.request.query_params.getlist(name)) == 1
        }

    def _list_url(self) -> str | None:
        if (url := self.route_url("list")) is None:
            return None
        params = self._form_query_params()
        return str(
            URL(url).include_query_params(
                **{
                    list_name: params[form_name]
                    for form_name, list_name in GRID_CONTEXT_PARAMS.items()
                    if form_name in params
                }
            )
        )

    def _form_url(self, url: str) -> str:
        params = self._form_query_params(include_grid_page_size=True)
        return str(URL(url).include_query_params(**params))

    async def _record_navigation(
        self, resource: ModelResource[ModelT]
    ) -> dict[str, str | None]:
        if self.action != "update" or self.object is None:
            return {"previous_url": None, "next_url": None}
        context_names = {*GRID_CONTEXT_PARAMS, GRID_PAGE_SIZE_PARAM}
        if any(len(self.request.query_params.getlist(name)) > 1 for name in context_names):
            return {"previous_url": None, "next_url": None}
        raw = self._form_query_params(include_grid_page_size=True)
        if not {GRID_PAGE_SIZE_PARAM, "_obox_grid_page", "_obox_grid_filter"}.issubset(raw):
            return {"previous_url": None, "next_url": None}
        try:
            page_number = int(raw["_obox_grid_page"])
            page_size = int(raw[GRID_PAGE_SIZE_PARAM])
            if not 1 <= page_number < 2**31 or not 1 <= page_size <= 100:
                return {"previous_url": None, "next_url": None}
            collection = resource.collection(
                {
                    list_name: raw[form_name]
                    for form_name, list_name in GRID_CONTEXT_PARAMS.items()
                    if form_name in raw and list_name != "page"
                },
                zone=ZoneInfo(settings.TIME_ZONE) if settings.configured else UTC,
            )
            current = await resource.list(
                offset=(page_number - 1) * page_size,
                limit=page_size,
                collection=collection,
            )
        except (ValueError, BuilderValidationError, InvalidQuery, PermissionDenied):
            return {"previous_url": None, "next_url": None}

        object_id = getattr(self.object, resource.pk_name)
        index = next(
            (
                i
                for i, obj in enumerate(current.items)
                if getattr(obj, resource.pk_name) == object_id
            ),
            None,
        )
        if index is None:
            return {"previous_url": None, "next_url": None}

        previous = current.items[index - 1] if index else None
        previous_page = page_number
        if previous is None and page_number > 1:
            adjacent = await resource.list(
                offset=(page_number - 2) * page_size,
                limit=page_size,
                collection=collection,
            )
            if adjacent.items:
                previous = adjacent.items[-1]
                previous_page -= 1

        following = current.items[index + 1] if index + 1 < len(current.items) else None
        next_page = page_number
        if following is None and current.has_more:
            adjacent = await resource.list(
                offset=page_number * page_size,
                limit=page_size,
                collection=collection,
            )
            if adjacent.items:
                following = adjacent.items[0]
                next_page += 1

        async def url_for(obj: ModelT | None, number: int) -> str | None:
            if obj is None or (url := await self.write_url("update", resource, obj)) is None:
                return None
            params = self._form_query_params(include_grid_page_size=True)
            params["_obox_grid_page"] = str(number)
            return str(URL(url).include_query_params(**params))

        return {
            "previous_url": await url_for(previous, previous_page),
            "next_url": await url_for(following, next_page),
        }

    async def get_form(self) -> Form[Any]:
        resource = self.bound_resource()
        self.object = obj = None if self.action == "create" else await self.get_object()
        if obj is None:
            await resource.check_permission("create")
        if self.action == "delete":
            return await self._form(schema=_DeleteInput)
        initial = {}
        for name in resource.input_schema.model_fields:
            spec = resource.specs[name]
            default = spec.column.default
            if obj is not None:
                initial[name] = spec.serialize(getattr(obj, name))
            elif default is not None and default.is_scalar:
                initial[name] = default.arg
        form = await self._form(schema=resource.input_schema, initial=initial)
        allowed = await resource.writable_fields(self.action, obj)
        relationships = cast("Mapper[ModelT]", sa.inspect(resource.model)).relationships
        for name, field in form.fields.items():
            if name not in allowed:
                field.disabled = True
            elif name in relationships:
                control = relationships[name].info.get("obox_form_control")
                if control is not None:
                    form.fields[name] = await control(
                        resource.model, name, obj, self.request.state.obox_context
                    )
            elif isinstance(resource.specs[name].column.type, sa.JSON) and not isinstance(
                field, JSONField
            ):
                form.fields[name] = JSONField(required=field.required, widget=field.widget)
        permitted = {
            form.add_prefix(name) for name, field in form.fields.items() if not field.disabled
        }
        controls = {"csrfmiddlewaretoken"}
        controls.add("_obox_action")
        if self.idempotent:
            controls.add("obox_submission")
        if form.data.keys() - permitted - controls:
            raise PermissionDenied("These fields cannot be written.")
        return form

    async def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        form = await self.get_form()
        if self.action != "delete":
            getlist = getattr(form.data, "getlist", None)
            actions = getlist("_obox_action") if getlist else []
            if len(actions) > 1 or (
                actions and actions[0] not in {"save", "add_another", "continue"}
            ):
                raise BuilderValidationError({"__all__": ["Choose a valid save action."]})
            self.submit_action = actions[0] if actions else "save"
        return cast(Response, await invoke(self.form_valid, form))

    async def form_valid(self, form: Form[Any]) -> Response:
        data = await form.input_data(partial=True)
        if form.errors:
            return await self.form_invalid(form)
        resource = self.bound_resource()
        try:
            if self.object is None:
                self.object = await resource.create(data)
            elif self.action == "delete":
                await resource.destroy(self.object)
            else:
                self.object = await resource.update(self.object, data)
        except (BuilderValidationError, RuleViolation, ResourceConflict) as exc:
            if self.object is not None:
                self.object = await resource.reload(self.object)
            errors = (
                exc.errors if isinstance(exc, BuilderValidationError) else {"__all__": [str(exc)]}
            )
            for name, messages in errors.items():
                field = name.partition(".")[0]
                form.add_error(
                    field if field in form.fields and not form.fields[field].disabled else None,
                    messages,
                )
            response = await self.form_invalid(form)
            if isinstance(exc, ResourceConflict) and self.action == "delete":
                response.status_code = 409
            return response
        if (
            self.action != "delete"
            and self.submit_action == "add_another"
            and (url := await self.write_url("create", resource))
        ):
            return RedirectResponse(self._form_url(url), status_code=303)
        if (
            self.action != "delete"
            and self.submit_action == "continue"
            and self.object is not None
            and (url := await self.write_url("update", resource, self.object))
        ):
            return RedirectResponse(self._form_url(url), status_code=303)
        return await super().form_valid(form)

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        if "form" not in kwargs:
            kwargs["form"] = await self.get_form()
        context = await super().get_context_data(**kwargs)
        resource = self.bound_resource()
        can_add_another = (
            await self.write_url("create", resource) is not None
            if self.action != "delete"
            else False
        )
        context.update(
            {
                "back_url": self._list_url(),
                "can_add_another": can_add_another,
                **await self._record_navigation(resource),
            }
        )
        form = context["form"]
        readonly = {
            name: getattr(self.object, name, "") if self.object is not None else ""
            for name in resource.readable
            if name not in form.fields or form.fields[name].disabled
        }
        return {
            "title": resource.model.__name__,
            "fieldsets": [
                {
                    "title": title,
                    "description": options.get("description"),
                    "fields": [name for name in options["fields"] if name in resource.readable],
                }
                for title, options in self.fieldsets
            ],
            "readonly_fields": readonly.keys(),
            "readonly_values": readonly,
            "delete_url": await self.write_url("delete", resource, self.object)
            if self.object is not None and self.action != "delete"
            else None,
            **context,
        }


class CreateView(_RecordFormView[ModelT]):
    action = "create"
    prefill_fields: Sequence[str] = ()
    conditional_fields: ClassVar[Mapping[str, tuple[str, str]]] = {}

    def check(self) -> None:
        super().check()
        referenced = set(self.prefill_fields) | set(self.conditional_fields)
        referenced.update(control for control, _ in self.conditional_fields.values())
        if referenced:
            resource = self.resource() if isinstance(self.resource, type) else self.resource
            if not referenced.issubset(resource.writable):
                raise ImproperlyConfigured(
                    "Choose writable fields for form prefills and conditions."
                )

    async def get_form(self) -> Form[Any]:
        form = await super().get_form()
        resource = self.bound_resource()
        if not form.is_bound:
            for name in self.prefill_fields:
                values = self.request.query_params.getlist(name)
                if name not in form.fields or form.fields[name].disabled or len(values) != 1:
                    continue
                try:
                    adapter = TypeAdapter(resource.specs[name].annotation)
                    form.initial[name] = adapter.validate_python(values[0])
                except SchemaError:
                    continue
        for name, (control, expected) in self.conditional_fields.items():
            field = form.fields[name]
            if field.disabled or form.fields[control].disabled:
                continue
            active = str(form[control].value()) == expected
            value = form[name].value()
            field.required = active
            field.widget.attrs.update(
                {
                    "data-condition-source": form[control].id_for_label,
                    "data-condition-value": expected,
                }
            )
            if form.is_bound and active and (value is None or not str(value).strip()):
                form.add_error(name, "This field is required.")
            elif form.is_bound and not active and value not in (None, ""):
                form.add_error(name, "This field is unavailable for the selected value.")
        return form

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = await super().get_context_data(**kwargs)
        if self.idempotent:
            context["submission_key"] = (
                getattr(self.request.state, "obox_submission", None) or uuid4().hex
            )
        context["has_conditional_fields"] = bool(self.conditional_fields)
        return context

    async def form_valid(self, form: Form[Any]) -> Response:
        if not self.idempotent:
            return await super().form_valid(form)
        service = self.request.app.state.obox.feature("idempotency")
        if service is None:
            raise ImproperlyConfigured("Install idempotency before enabling form retries.")
        data = await self.request.form()
        keys = data.getlist("obox_submission")
        if len(keys) != 1 or not isinstance(keys[0], str) or len(keys[0]) != 32:
            raise BuilderValidationError({"__all__": ["Use a valid submission key."]})
        key = keys[0]
        self.request.state.obox_submission = key
        payload = {}
        for name in sorted(data.keys() - {"csrfmiddlewaretoken", "obox_submission"}):
            if name == "_obox_action":
                continue
            values = data.getlist(name)
            if any(not isinstance(value, str) for value in values):
                raise BuilderValidationError({"__all__": ["Form retries require text inputs."]})
            payload[name] = values
        async with self.session.begin_nested() as transaction:
            receipt, replay = await service.begin(
                payload, self.request.state.obox_context, form_key=key
            )
            if replay:
                return RedirectResponse(receipt.response["location"], status_code=303)
            response = await super().form_valid(form)
            if response.status_code == 303:
                receipt.response = {"location": response.headers["location"]}
            else:
                await transaction.rollback()
            return response


class UpdateView(_RecordFormView[ModelT]):
    action = "update"


class _DeleteInput(BaseModel):
    pass


class DeleteView(_RecordFormView[ModelT]):
    action = "delete"
    template_name_suffix = "confirm_delete"
