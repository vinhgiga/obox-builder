import asyncio
import keyword
import os
import secrets
import sys
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path

import typer
from alembic import command
from sqlalchemy import select

from . import auth
from .core import Context, Registry
from .files import Attachment
from .migrate import config
from .migrate import migrate as upgrade

cli = typer.Typer()
db = typer.Typer()
perms = typer.Typer()
files = typer.Typer()
cli.add_typer(db, name="db")
cli.add_typer(perms, name="perms")
cli.add_typer(files, name="files")


def registry():
    return Registry(import_module("settings"))


@cli.command()
def startproject(name: str):
    if not name.isidentifier() or keyword.iskeyword(name):
        raise typer.BadParameter(name)
    root = Path(name)
    root.mkdir()
    for d in ("templates", "static", "migrations"):
        (root / d).mkdir()
    (root / ".env").write_text("DEBUG=true\nSECRET_KEY=" + secrets.token_urlsafe(48) + "\n")
    (root / ".gitignore").write_text(".env\n*.db\nmedia/\n__pycache__/\n")
    (root / "settings.py").write_text('INSTALLED_APPS = ["obox.auth", "obox.files"]\n')
    (root / "asgi.py").write_text("import settings, obox\napp = obox.create_app(settings)\n")


@cli.command()
def startapp(label: str):
    settings = Path("settings.py")
    if (
        not settings.exists()
        or not label.isidentifier()
        or keyword.iskeyword(label)
        or label == "test"
        or label.startswith("_")
        or find_spec(label)
    ):
        raise typer.BadParameter(label)
    root = Path(label)
    root.mkdir()
    for d in ("commands", "tests", "templates/" + label):
        (root / d).mkdir(parents=True)
    for f in (
        "__init__",
        "apps",
        "models",
        "views",
        "services",
        "commands/__init__",
    ):
        (root / (f + ".py")).touch()
    with settings.open("a", encoding="utf8") as f:
        f.write(f'\nINSTALLED_APPS.append("{label}")\n')


@cli.command()
def runserver(reload: bool = False, port: int = 8000, host: str = "127.0.0.1"):
    import uvicorn

    uvicorn.run("asgi:app", reload=reload, port=port, host=host)


@cli.command()
def routes(events: bool = False):
    reg = registry()
    for s in reg.routes.values():
        target = s.handler.__name__ if s.handler else s.view.__name__
        hooks = (
            []
            if s.handler
            else [
                fn.__name__
                for stage in ("before_", "after_")
                if (fn := getattr(s.view, stage + s.action, None))
            ]
        )
        typer.echo(f"{s.name} {','.join(s.methods)} {s.path} {s.perm} {target} {' '.join(hooks)}")
    if events:
        typer.echo(reg.handlers)


@cli.command()
def check(db: bool = False, graph: bool = False):
    reg = registry()
    for spec in reg.routes.values():
        if spec.perm is None:
            typer.echo("Public " + spec.path)
        if not spec.csrf and any(m not in ("GET", "HEAD", "OPTIONS") for m in spec.methods):
            typer.echo("CSRF disabled " + spec.path)
    for view, nodes in reg.nodes.items():
        for name, node in nodes.items():
            if hasattr(node, "perm") and node.perm is None:
                typer.echo(f"Public {view.__name__}.{name}")
            if graph:
                keys = [k if isinstance(k, str) else k.name for k in node.keys]
                typer.echo(f"{view.__name__}.{name} <- {keys}")
    for role, grants in reg.settings.ROLES.items():
        for grant in grants:
            if "*" in grant:
                typer.echo(f"Wildcard {role} {grant}")
    if db:
        for alias in reg.database.engines:
            if alias not in reg.database.replicas.values():
                command.current(config(reg, alias), check_heads=True)
    typer.echo(f"OK {len(reg.routes)} routes")


@db.command()
def makemigrations(
    message: str = typer.Option("schema", "-m", "--message"),
    database: str = "default",
    app: str | None = None,
):
    command.revision(config(registry(), database, app), message, autogenerate=True)


@db.command()
def migrate(target: str = "head", database: str = "default"):
    upgrade(registry(), database, target)


@db.command()
def downgrade(target: str, database: str = "default"):
    command.downgrade(config(registry(), database), target)


@db.command()
def showmigrations(database: str = "default"):
    command.history(config(registry(), database), indicate_current=True)


@db.command()
def sqlmigrate(rev: str, database: str = "default"):
    command.upgrade(config(registry(), database), rev, sql=True)


@perms.command("list")
def catalog():
    for p in sorted(registry().permissions):
        typer.echo(p)


@perms.command()
def sync(roles: bool = False):
    asyncio.run(auth.sync(registry(), reapply=roles))


@cli.command()
def createsuperuser(noinput: bool = False, email: str | None = None):
    create_account(noinput, True, None, email)


@cli.command()
def createuser(role: str | None = None, email: str | None = None):
    create_account(False, False, role, email)


def create_account(noinput: bool, admin: bool, role: str | None, email: str | None = None):
    reg = registry()
    username = os.getenv("OBOX_SUPERUSER_USERNAME") if noinput else typer.prompt("Username")
    password = None
    if reg.auth_backend.can_change_password:
        password = (
            os.getenv("OBOX_SUPERUSER_PASSWORD")
            if noinput
            else typer.prompt(
                "Password",
                hide_input=True,
                confirmation_prompt=True,
                default=None if reg.auth_backend.password_required else "",
            )
        )
    if not username or (
        reg.auth_backend.can_change_password and reg.auth_backend.password_required and not password
    ):
        raise typer.BadParameter("username / password")

    async def create():
        async with reg.database.session() as session:
            ctx = Context(reg, session)
            user = auth.User(
                email=email,
                username=username,
                display_name=username,
                password_hash=auth.UNUSABLE,
                is_superuser=admin,
            )
            if password:
                errors = await ctx.check_password(password, user)
                if errors:
                    raise typer.BadParameter(" ".join(errors))
            session.add(user)
            await session.flush()
            if password:
                await reg.auth_backend.set_password(ctx, user, password)
            if role:
                group = await session.scalar(select(auth.Role).filter_by(name=role))
                if not group:
                    raise typer.BadParameter(role)
                session.add(auth.UserRole(user_id=user.id, role_id=group.id))
            await session.commit()
        await reg.database.dispose()

    asyncio.run(create())


@files.command()
def gc():
    import time

    async def cleanup():
        reg = registry()
        root = reg.settings.MEDIA_ROOT
        async with reg.database.session() as session:
            from .uploads import remove_orphans

            await session.run_sync(lambda db: list(remove_orphans(reg.database, db)))
            await session.commit()
            keys = set(await session.scalars(select(Attachment.storage_key)))
        for path in root.glob("*/*/*"):
            if (
                len(path.name) == 32
                and all(c in "0123456789abcdef" for c in path.name)
                and path.is_file()
                and path.relative_to(root).as_posix() not in keys
                and path.stat().st_mtime < time.time() - 86400
            ):
                path.unlink()

    asyncio.run(cleanup())


def main():
    sys.path.insert(0, str(Path.cwd()))
    if Path("settings.py").exists() and sys.argv[1:2] != ["startproject"]:
        for pkg in import_module("settings").INSTALLED_APPS:
            for cmd in Path(*pkg.split("."), "commands").glob("[!_]*.py"):
                cli.command(cmd.stem)(import_module(pkg + ".commands." + cmd.stem).main)
    cli()
