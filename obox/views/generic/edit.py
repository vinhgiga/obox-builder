from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from copy import deepcopy
from typing import Any, ClassVar, Literal, cast
from uuid import uuid4

import sqlalchemy as sa
from fastapi import Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, TypeAdapter
from pydantic import ValidationError as SchemaError
from sqlalchemy.orm import Mapper

from obox.core.async_utils import invoke
from obox.core.exceptions import (
    BuilderValidationError,
    ImproperlyConfigured,
    PermissionDenied,
    ResourceConflict,
    RuleViolation,
)
from obox.forms import Form, JSONField
from obox.views.generic._model import ModelPage, ModelT
from obox.views.generic._nested import NestedRows, nested_fields
from obox.views.generic.base import TemplateView
from obox.web.http import form_media_type


class FormView(TemplateView):
    initial: ClassVar[dict[str, Any]] = {}
    form_class: type[Form[Any]] = Form
    success_url: str | None = None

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


class _ModelFormView(FormView, ModelPage[ModelT]):
    def check(self) -> None:
        super().check()
        if (
            not self.success_url
            and not self.route_names.get("list")
            and type(self).get_success_url is _ModelFormView.get_success_url
        ):
            raise ImproperlyConfigured("Provide a success_url.")

    def get_success_url(self) -> str:
        if not self.success_url and (url := self.route_url("list")):
            return url
        return super().get_success_url()

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("title", self.bound_resource().model.__name__)
        return await super().get_context_data(**kwargs)


class _RecordFormView(_ModelFormView[ModelT]):
    action: Literal["create", "update"]
    schema: type[BaseModel] | None = None
    _nested: dict[str, NestedRows] = {}
    _nested_errors: dict[str, list[str]] = {}
    fieldsets: Sequence[tuple[str | None, dict[str, Any]]] = ()
    template_name_suffix = "form"
    idempotent = False
    submit_action: Literal["save", "add_another", "continue"] = "save"

    def check(self) -> None:
        super().check()
        if self.schema is not None:
            if not isinstance(self.schema, type) or not issubclass(self.schema, BaseModel):
                raise ImproperlyConfigured("Form schema must be a Pydantic model.")
            resource = self.resource() if isinstance(self.resource, type) else self.resource
            nested_fields(resource, self.schema, creating=self.action == "create")

    async def get_form(self) -> Form[Any]:
        resource = self.bound_resource()
        self.object = obj = None if self.action == "create" else await self.get_object()
        if obj is None:
            await resource.check_permission("create")
        schema = self.schema or resource.input_schema
        self._nested = (
            nested_fields(resource, schema, creating=self.action == "create")
            if self.schema is not None
            else {}
        )
        initial = {}
        for name in schema.model_fields:
            if name in self._nested:
                if obj is not None:
                    await self.session.refresh(obj, attribute_names=[name])
                    initial[name] = self._nested[name].values(obj)
                continue
            spec = resource.specs[name]
            default = spec.column.default
            if obj is not None:
                initial[name] = spec.serialize(getattr(obj, name))
            elif default is not None and default.is_scalar:
                initial[name] = default.arg
        form = await self._form(schema=schema, initial=initial)
        allowed = await resource.writable_fields(self.action, obj)
        relationships = cast("Mapper[ModelT]", sa.inspect(resource.model)).relationships
        for name, field in tuple(form.fields.items()):
            if name in self._nested:
                form.fields[name] = JSONField(label=field.label, required=field.required)
                if form.is_bound and self.request.method == "POST":
                    values = (await self.request.form()).getlist(name)
                    if len(values) > 1 or (values and not isinstance(values[0], str)):
                        raise BuilderValidationError({name: ["Submit one list of rows."]})
            elif name not in resource.writable:
                del form.fields[name]
            elif name not in allowed:
                field.disabled = True
            elif name in relationships:
                control = relationships[name].info.get("obox_form_control")
                if control is not None:
                    form.fields[name] = await control(
                        resource.model, name, obj, self.request.state.obox_context
                    )
            elif isinstance(resource.specs[name].column.type, sa.JSON):
                field.parse_json = True
        permitted = {name for name, field in form.fields.items() if not field.disabled}
        controls = {"csrfmiddlewaretoken", "_obox_action"}
        if self.idempotent:
            controls.add("obox_submission")
        if form.data.keys() - permitted - controls:
            raise PermissionDenied("These fields cannot be written.")
        return form

    async def post(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        form = await self.get_form()
        getlist = getattr(form.data, "getlist", None)
        actions = getlist("_obox_action") if getlist else []
        if len(actions) > 1 or (actions and actions[0] not in {"save", "add_another", "continue"}):
            raise BuilderValidationError({"__all__": ["Choose a valid save action."]})
        self.submit_action = actions[0] if actions else "save"
        return cast(Response, await invoke(self.form_valid, form))

    async def form_valid(self, form: Form[Any]) -> Response:
        data = await form.input_data(partial=self.schema is None)
        if form.errors:
            return await self.form_invalid(form)
        resource = self.bound_resource()
        try:
            nested = {}
            if self.schema is not None:
                try:
                    parsed = self.schema.model_validate(data, by_name=True, by_alias=False)
                except SchemaError as exc:
                    errors: dict[str, list[str]] = {}
                    for error in exc.errors(include_input=False, include_url=False):
                        name = ".".join(map(str, error["loc"])) or "__all__"
                        errors.setdefault(name, []).append(error["msg"])
                    raise BuilderValidationError(errors) from exc
                names = parsed.model_fields_set if self.object is not None else set(form.fields)
                data = {
                    name: getattr(parsed, name)
                    for name in names & form.fields.keys()
                    if not form.fields[name].disabled
                }
                nested = {name: data.pop(name) for name in self._nested if name in data}
            async with resource._write() if nested else nullcontext():
                if self.object is None:
                    obj = await resource.create(data)
                else:
                    obj = await resource.update(self.object, data)
                if nested:
                    for name, rows in nested.items():
                        await self._nested[name].save(self.session, obj, rows)
                    await self.session.flush()
            self.object = obj
        except (BuilderValidationError, RuleViolation, ResourceConflict) as exc:
            if self.object is not None:
                self.object = await resource.reload(self.object)
            errors = (
                exc.errors if isinstance(exc, BuilderValidationError) else {"__all__": [str(exc)]}
            )
            self._nested_errors = {}
            for name, messages in errors.items():
                field, _, path = name.partition(".")
                relation = self._nested.get(field)
                row_field = path.partition(".")[2]
                if (
                    relation
                    and row_field in relation.schema.model_fields
                    and row_field != relation.key
                ):
                    self._nested_errors[name] = messages
                    continue
                form.add_error(
                    field if field in form.fields and not form.fields[field].disabled else None,
                    messages,
                )
            return await self.form_invalid(form)
        if self.submit_action == "add_another":
            url = await self.write_url("create", resource)
        elif self.submit_action == "continue" and self.object is not None:
            url = await self.write_url("update", resource, self.object)
        else:
            url = None
        if url:
            return RedirectResponse(url, status_code=303)
        return await super().form_valid(form)

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = await super().get_context_data(**kwargs)
        resource = self.bound_resource()
        form = context["form"]
        context["can_add_another"] = await self.write_url("create", resource) is not None
        readonly = {
            name: getattr(self.object, name, "") if self.object is not None else ""
            for name in resource.readable
            if name not in form.fields or form.fields[name].disabled
        }
        return {
            "nested_rows": {
                name: relation.context(form, self._nested_errors)
                for name, relation in self._nested.items()
            },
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
            if self.object is not None
            else None,
            **context,
        }


class CreateView(_RecordFormView[ModelT]):
    action = "create"

    prefill_fields: Sequence[str] = ()

    def check(self) -> None:
        super().check()
        if self.prefill_fields:
            resource = self.resource() if isinstance(self.resource, type) else self.resource
            if not set(self.prefill_fields).issubset(resource.writable):
                raise ImproperlyConfigured("Choose writable fields for form prefills.")

    async def get_form(self) -> Form[Any]:
        form = await super().get_form()
        if not form.is_bound:
            resource = self.bound_resource()
            for name in self.prefill_fields:
                values = self.request.query_params.getlist(name)
                if name not in form.fields or form.fields[name].disabled or not values:
                    continue
                if form.fields[name].multiple:
                    value: Any = values
                elif len(values) == 1:
                    value = values[0]
                else:
                    continue
                try:
                    adapter = TypeAdapter(resource.specs[name].annotation)
                    form.initial[name] = adapter.validate_python(value)
                except SchemaError:
                    continue
        return form

    async def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = await super().get_context_data(**kwargs)
        if self.idempotent:
            context["submission_key"] = (
                getattr(self.request.state, "obox_submission", None) or uuid4().hex
            )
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


class DeleteView(_ModelFormView[ModelT]):
    action = "delete"
    template_name_suffix = "confirm_delete"

    async def get_form(self) -> Form[Any]:
        self.object = await self.get_object()
        return await self._form(schema=_DeleteInput)

    async def form_valid(self, form: Form[Any]) -> Response:
        obj = self.object
        if obj is None:
            raise ImproperlyConfigured("Load the record before deleting it.")
        resource = self.bound_resource()
        try:
            await resource.destroy(obj)
        except (BuilderValidationError, RuleViolation, ResourceConflict) as exc:
            self.object = await resource.reload(obj)
            if isinstance(exc, BuilderValidationError):
                for messages in exc.errors.values():
                    form.add_error(None, messages)
            else:
                form.add_error(None, str(exc))
            response = await self.form_invalid(form)
            if isinstance(exc, ResourceConflict):
                response.status_code = 409
            return response
        return await super().form_valid(form)
