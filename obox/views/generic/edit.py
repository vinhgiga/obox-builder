from contextlib import nullcontext
from typing import Any, Generic, Literal

import sqlalchemy as sa
from fastapi import Request, Response
from pydantic import ValidationError

from obox.core.exceptions import (
    BuilderValidationError,
    PermissionDenied,
    ResourceConflict,
    RuleViolation,
)
from obox.forms import Form, JSONField
from obox.resources import ModelResource
from obox.views.base import TemplateView
from obox.views.generic._model import ModelT, model_page
from obox.views.generic._nested import nested_fields
from obox.web.http import form_media_type


class FormView(TemplateView, Generic[ModelT]):
    template_name = "obox/generic/form.html"
    form_class: type[Form[Any]] = Form
    resource: type[ModelResource[ModelT]] | None = None
    _action: Literal["create", "update"] | None = None

    @classmethod
    def validate(cls, resource: ModelResource[Any], *, creating: bool) -> None:
        if creating:
            resource.check_create()
        if schema := cls.form_class.schema:
            cls.form_class()
            nested_fields(resource, schema, creating=creating)

    async def submit(self, request: Request, form: Form[Any]) -> Response:
        return Response(status_code=204)

    async def get(self, request: Request) -> Response:
        return await self._handle(request)

    async def post(self, request: Request) -> Response:
        return await self._handle(request)

    async def _handle(self, request: Request) -> Response:
        action = self._action
        page = model_page(request, self.ctx, self.resource) if action or self.resource else None
        resource = page.resource if page else None
        form_schema = self.form_class.schema
        schema = form_schema or (resource.input_schema if resource else None)
        data = None
        if request.method == "POST":
            if form_media_type(request) not in {
                "application/x-www-form-urlencoded",
                "multipart/form-data",
            }:
                raise BuilderValidationError({"__all__": ["Use form data."]})
            data = await request.form()

        obj = await page.record(request, "update") if page and action == "update" else None
        initial: dict[str, Any] = {}
        nested = {}
        if action and resource and schema:
            if action == "create":
                await resource.check_permission("create")
            nested = (
                nested_fields(resource, form_schema, creating=action == "create")
                if form_schema
                else {}
            )
            if obj is not None and nested:
                await self.ctx.session.refresh(obj, attribute_names=list(nested))
                initial.update({name: rows.values(obj) for name, rows in nested.items()})
            for name in schema.model_fields.keys() - nested.keys():
                spec = resource.specs[name]
                if obj is not None:
                    initial[name] = spec.serialize(getattr(obj, name))
                elif (default := spec.column.default) is not None and default.is_scalar:
                    initial[name] = default.arg

        form = self.form_class(data, schema=schema, initial=initial)
        if resource and action:
            allowed = await resource.writable_fields(action, obj)
            relationships = sa.inspect(resource.model).relationships
            for name, field in list(form.fields.items()):
                if name in nested:
                    form.fields[name] = JSONField(label=field.label, required=field.required)
                    if data is not None and len(data.getlist(name)) > 1:
                        raise BuilderValidationError({name: ["Submit one list of rows."]})
                elif name not in resource.writable:
                    del form.fields[name]
                elif name not in allowed:
                    field.disabled = True
                elif name in relationships:
                    if control := relationships[name].info.get("obox_form_control"):
                        form.fields[name] = await control(resource.model, name, obj, self.ctx)
                elif isinstance(resource.specs[name].column.type, sa.JSON):
                    field.parse_json = True
            if data is not None and data.keys() - {"csrfmiddlewaretoken"} - {
                name for name, field in form.fields.items() if not field.disabled
            }:
                raise PermissionDenied("These fields cannot be written.")

        nested_errors: dict[str, list[str]] = {}
        if data is not None:
            if action and resource and page:
                values = await form.input_data(partial=form_schema is None)
                if not form.errors:
                    try:
                        rows = {}
                        if form_schema:
                            parsed = form_schema.model_validate(
                                {**initial, **values}, by_name=True, by_alias=False
                            )
                            names = values.keys() if obj is not None else form.fields.keys()
                            values = {
                                name: getattr(parsed, name)
                                for name in names & form.fields.keys()
                                if not form.fields[name].disabled
                            }
                            rows = {
                                name: values.pop(name) for name in nested.keys() & values.keys()
                            }
                        async with resource._write() if rows else nullcontext():
                            saved = await (
                                resource.create(values)
                                if obj is None
                                else resource.update(obj, values)
                            )
                            for name, children in rows.items():
                                await nested[name].save(self.ctx.session, saved, children)
                            if rows:
                                await self.ctx.session.flush()
                        return page.success(request)
                    except ValidationError as exc:
                        for error in exc.errors(include_input=False, include_url=False):
                            name = ".".join(map(str, error["loc"])) or "__all__"
                            nested_errors.setdefault(name, []).append(error["msg"])
                    except (BuilderValidationError, RuleViolation, ResourceConflict) as exc:
                        nested_errors = (
                            exc.errors
                            if isinstance(exc, BuilderValidationError)
                            else {"__all__": [str(exc)]}
                        )
                        if obj is not None:
                            obj = await resource.reload(obj)
                for path, messages in nested_errors.items():
                    name, _, subpath = path.partition(".")
                    if (
                        name in nested
                        and subpath.partition(".")[2] in nested[name].schema.model_fields
                    ):
                        continue
                    form.add_error(
                        name if name in form.fields and not form.fields[name].disabled else None,
                        messages,
                    )
            elif await form.is_valid():
                return await self.submit(request, form)

        return await self.render(
            request,
            status_code=422 if data is not None else 200,
            title=resource.model.__name__ if resource else "Form",
            object=obj,
            form=form,
            nested_rows={
                name: relation.context(form, nested_errors) for name, relation in nested.items()
            },
        )


class CreateView(FormView[ModelT]):
    _action = "create"


class UpdateView(FormView[ModelT]):
    _action = "update"


class DeleteView(TemplateView):
    template_name = "obox/generic/confirm_delete.html"

    async def get(self, request: Request) -> Response:
        return await self._confirm(request)

    async def post(self, request: Request) -> Response:
        if form_media_type(request) != "application/x-www-form-urlencoded":
            raise BuilderValidationError({"__all__": ["Use form data."]})
        return await self._confirm(request, delete=True)

    async def _confirm(self, request: Request, *, delete: bool = False) -> Response:
        page = model_page(request, self.ctx)
        obj = await page.record(request, "delete")
        errors: list[str] = []
        status = 200
        if delete:
            try:
                await page.resource.destroy(obj)
            except (BuilderValidationError, RuleViolation, ResourceConflict) as exc:
                obj = await page.resource.reload(obj)
                errors = (
                    [message for messages in exc.errors.values() for message in messages]
                    if isinstance(exc, BuilderValidationError)
                    else [str(exc)]
                )
                status = 409 if isinstance(exc, ResourceConflict) else 422
            else:
                return page.success(request)
        return await self.render(
            request,
            status_code=status,
            resource=page.resource,
            object=obj,
            errors=errors,
            list_url=page.url(request, "list"),
        )
