"""Shared templates and navigation for optional applications."""

from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import sqlalchemy as sa
from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader, PackageLoader

from obox.apps import AppConfig
from obox.db.query import field_kind, filter_operators
from obox.middleware.csrf import get_token
from obox.runtime.config import RuntimeConfig
from obox.runtime.context import Context


async def template_context(app: Any, request: Request, ctx: Context) -> dict[str, Any]:
    from obox.web.i18n import context as translation_context
    from obox.web.navigation import navigation

    return {
        **translation_context(request),
        "site_title": app.app.title,
        "navigation": await navigation(app, request, ctx),
        "principal": ctx.principal,
        "auth": app.auth,
        "csrf_token": get_token(request),
    }


def create_templates(settings: RuntimeConfig, apps: Sequence[AppConfig] = ()) -> Jinja2Templates:
    directories = [*settings.template_dirs, *(Path(app.path) / "templates" for app in apps)]
    loader = ChoiceLoader(
        [
            FileSystemLoader(directories),
            PackageLoader("obox"),
            PackageLoader("obox.contrib.auth"),
            PackageLoader("obox.contrib.files"),
            PackageLoader("obox.contrib.analytics"),
        ]
    )
    env = Environment(loader=loader, autoescape=True, extensions=["jinja2.ext.i18n"])
    cast(Any, env).install_null_translations()
    env.globals["base_template"] = "obox/base.html"
    return Jinja2Templates(env=env)


def filter_columns(builder: Any, ctx: Context, requested: Sequence[str]) -> list[dict[str, Any]]:
    readable = set(builder.readable(ctx))
    columns = []
    for name in requested:
        if name not in builder.filter_fields or name not in readable:
            continue
        column_type = builder.specs[name].column.type
        kind = field_kind(builder.specs[name].column)
        choices = list(column_type.enums) if isinstance(column_type, sa.Enum) else []
        columns.append(
            {
                "name": name,
                "label": name.replace("_", " ").capitalize(),
                "kind": kind,
                "choices": choices,
                "operators": (
                    ["is_empty", "is_not_empty"]
                    if "obox_files" in builder.specs[name].column.info
                    else filter_operators(kind)
                ),
            }
        )
    return columns
