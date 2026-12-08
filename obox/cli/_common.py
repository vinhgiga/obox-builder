from collections.abc import Callable

import typer
from alembic.util import CommandError
from sqlalchemy.exc import SQLAlchemyError

from obox.apps.registry import Registry
from obox.conf import settings
from obox.core.errors import RequestError


def registry_for(ctx: typer.Context) -> Registry:
    return Registry(settings.get(ctx.find_root().obj))


def run_operation(operation: Callable[[], object]) -> None:
    try:
        operation()
    except (
        OSError,
        ValueError,
        TypeError,
        ImportError,
        CommandError,
        SQLAlchemyError,
        RequestError,
    ) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
