"""Shared form body parsing for native requests."""

from fastapi import Request
from starlette.datastructures import FormData

from obox.core.exceptions import BuilderValidationError


def form_media_type(request: Request) -> str:
    return request.headers.get("content-type", "").split(";", 1)[0].strip().lower()


async def read_form(request: Request) -> FormData:
    if form_media_type(request) != "application/x-www-form-urlencoded":
        raise BuilderValidationError({"__all__": ["Use a URL-encoded form."]})
    return await request.form()
