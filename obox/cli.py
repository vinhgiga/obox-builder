from __future__ import annotations

import asyncio
import code
import contextlib
import keyword
import logging
import os
import secrets
import signal
import sys
import time
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import typer
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select, text

from . import auth
from .assets import collectstatic as run_collectstatic
from .core import Context, Registry
from .files import Attachment
from .i18n import compile_messages, extract_messages
from .migrate import (
    check_migrations,
    merge_migrations,
)
from .migrate import makemigrations as run_makemigrations
from .migrate import migrate as run_migrate
from .sessions import revoke_user_sessions
from .tasks import TaskScheduler, TaskWorker
from .views import RESERVED_APP_NAMES

cli = typer.Typer(help="Obox web framework CLI")
perms = typer.Typer(help="Permission management")
files_cli = typer.Typer(help="Attachment garbage collection")
cli.add_typer(perms, name="perms")
cli.add_typer(files_cli, name="files")


def registry() -> Registry:
    return Registry(import_module("settings"))


def _app_target() -> str:
    if Path("main.py").exists():
        return "main:app"
    return "asgi:app"


# ---------------------------------------------------------------------------
# UC1.1 & UC1.2: Project and App Scaffolding
# ---------------------------------------------------------------------------


@cli.command()
def createproject(name: str) -> None:
    """Create a new Obox project (§0, UC1.1)."""
    if not name.isidentifier() or keyword.iskeyword(name):
        raise typer.BadParameter(name)
    root = Path(name)
    root.mkdir()
    (root / "migrations").mkdir()
    (root / ".env").write_text(
        "OBOX_DEBUG=true\nOBOX_SECRET_KEY=" + secrets.token_urlsafe(48) + "\n",
        encoding="utf-8",
    )
    (root / ".gitignore").write_text(
        ".env\n*.sqlite3\n*.db\nmedia/\nstaticfiles/\n__pycache__/\n",
        encoding="utf-8",
    )
    (root / ".editorconfig").write_text(
        "root = true\n\n[*]\ncharset = utf-8\nend_of_line = lf\n"
        "indent_style = space\nindent_size = 4\ntrim_trailing_whitespace = true\n"
        "insert_final_newline = true\n",
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\n'
        'requires-python = ">=3.12"\ndependencies = ["obox"]\n',
        encoding="utf-8",
    )
    (root / "justfile").write_text(
        "dev:\n    uv run obox dev\n\n"
        "check:\n    uv run obox check\n\n"
        "migrate:\n    uv run obox migrate\n\n"
        "test:\n    uv run pytest -q\n",
        encoding="utf-8",
    )
    (root / "settings.py").write_text(
        'INSTALLED_APPS = ["obox.auth"]\n'
        'DATABASES = {"default": "sqlite+aiosqlite:///db.sqlite3"}\n',
        encoding="utf-8",
    )
    (root / "main.py").write_text(
        "import settings\nimport obox\n\napp = obox.create_app(settings)\n",
        encoding="utf-8",
    )
    typer.echo(f"Created project {name}")


@cli.command()
def createapp(name: str) -> None:
    """Create a new Obox app inside the current project (§0, UC1.2)."""
    settings_file = Path("settings.py")
    if (
        not settings_file.exists()
        or not name.isidentifier()
        or keyword.iskeyword(name)
        or name in RESERVED_APP_NAMES
        or name == "test"
        or name.startswith("_")
        or find_spec(name)
    ):
        raise typer.BadParameter(name)
    root = Path(name)
    root.mkdir()
    (root / "locale").mkdir()
    (root / "__init__.py").write_text("", encoding="utf-8")
    class_prefix = "".join(part.capitalize() for part in name.split("_"))
    (root / "apps.py").write_text(
        f"from obox import AppConfig\n\n\nclass {class_prefix}Config(AppConfig):\n"
        f'    name = "{name}"\n    menu = []\n',
        encoding="utf-8",
    )
    (root / "models.py").write_text(
        "from obox.db import Mapped, Model, ModelConfig, col\n",
        encoding="utf-8",
    )
    (root / "services.py").write_text(
        "from obox import ModelService\n",
        encoding="utf-8",
    )
    (root / "forms.py").write_text(
        "from obox import ModelForm\n",
        encoding="utf-8",
    )
    (root / "views.py").write_text(
        "from obox import GridView, route\n",
        encoding="utf-8",
    )
    with settings_file.open("a", encoding="utf-8") as f:
        f.write(f'\nINSTALLED_APPS.append("{name}")\n')
    typer.echo(f"Created app {name}")


# ---------------------------------------------------------------------------
# UC1.3 & UC1.15: Dev and Production Servers
# ---------------------------------------------------------------------------


@cli.command()
def dev(host: str = "127.0.0.1", port: int = 8000, reload: bool = True) -> None:
    """Compile messages and run the development server with auto-reload (UC1.3, §12)."""
    import uvicorn

    reg = registry()
    compile_messages(reg.locale_dirs)
    uvicorn.run(_app_target(), reload=reload, host=host, port=port)


@cli.command()
def run(
    host: str = "0.0.0.0",  # noqa: S104
    port: int = 8000,
    workers: int = 1,
    proxy_headers: bool = True,
) -> None:
    """Run the production ASGI server with proxy headers and graceful shutdown (UC1.15, §31)."""
    import uvicorn

    uvicorn.run(
        _app_target(),
        host=host,
        port=port,
        workers=workers,
        proxy_headers=proxy_headers,
        forwarded_allow_ips="*",
    )


# ---------------------------------------------------------------------------
# UC1.4: System & Production Check
# ---------------------------------------------------------------------------


@cli.command()
def check(
    db: bool = True,
    graph: bool = False,
) -> None:
    """Validate settings, DBs, routes, permissions, migrations, and production safety (UC1.4)."""
    errors: list[str] = []
    warnings: list[str] = []
    reg = registry()

    # Check unsafe production settings (§1.4, UC6.20, §30)
    if not reg.settings.DEBUG:
        if len(reg.settings.SECRET_KEY) < 32 or "insecure" in reg.settings.SECRET_KEY.lower():
            errors.append("SECRET_KEY is weak or insecure for production (DEBUG=False).")
        if "*" in reg.settings.ALLOWED_HOSTS:
            warnings.append("ALLOWED_HOSTS contains '*' with DEBUG=False.")
        default_spec = reg.settings.DATABASES.get("default", "")
        default_url = default_spec if isinstance(default_spec, str) else default_spec.get("url", "")
        if str(default_url).startswith("sqlite"):
            errors.append(
                "SQLite is not allowed as the 'default' database when DEBUG=False (UC6.20)."
            )

    # Route & component audit
    for spec in reg.routes.values():
        if spec.perm is None:
            warnings.append("Public route " + spec.path)
        if not spec.csrf and any(m not in ("GET", "HEAD", "OPTIONS") for m in spec.methods):
            warnings.append("CSRF disabled on " + spec.path)
    for view, nodes in reg.nodes.items():
        for name, node in nodes.items():
            if hasattr(node, "perm") and node.perm is None:
                warnings.append(f"Public component {view.__name__}.{name}")
            if graph:
                keys = [k if isinstance(k, str) else k.name for k in node.keys]
                typer.echo(f"{view.__name__}.{name} <- {keys}")
    for role_name, grants in reg.settings.ROLES.items():
        warnings.extend(f"Wildcard grant {role_name}: {grant}" for grant in grants if "*" in grant)

    if db:

        async def _check_db() -> None:
            # Test every configured database connection (UC6.19)
            for alias, engine in reg.database.engines.items():
                try:
                    async with engine.connect() as conn:
                        await conn.execute(text("SELECT 1"))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"Database '{alias}' connection failed: {exc}")

            # Check migrations (pending revisions & multiple heads, §5)
            try:
                status = await check_migrations(reg)
                if status.multiple_heads:
                    errors.append(
                        f"Multiple migration heads detected: {status.script_heads}. "
                        "Run `obox makemigrations --merge`."
                    )
                if status.pending:
                    errors.append(
                        f"Pending migrations: current={status.current_heads}, "
                        f"heads={status.script_heads}"
                    )
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Migration check skipped: {exc}")

            # Report stale role permissions in DB (UC3.11)
            try:
                async with reg.database.session("default") as session:
                    db_codes = set(await session.scalars(select(auth.Permission.code)))
                    stale = sorted(
                        c
                        for c in db_codes
                        if c != "*" and not c.endswith(".*") and c not in reg.permissions
                    )
                    if stale:
                        warnings.append(f"Stale role permissions no longer in routes: {stale}")
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("obox.cli").debug("Stale permission check skipped: %s", exc)
            await reg.database.dispose()

        asyncio.run(_check_db())

    for w in warnings:
        typer.echo(f"WARNING: {w}")
    for e in errors:
        typer.echo(f"ERROR: {e}", err=True)
    if errors:
        raise typer.Exit(code=1)
    typer.echo(f"OK {len(reg.routes)} routes")


# ---------------------------------------------------------------------------
# UC1.5, UC1.6, UC1.7: Migrations & inspectdb
# ---------------------------------------------------------------------------


@cli.command()
def makemigrations(
    message: str = typer.Option("schema", "-m", "--message"),
    app: str | None = typer.Option(None, "--app"),
    merge: bool = typer.Option(False, "--merge", help="Merge multiple migration heads"),
    yes: bool = typer.Option(False, "-y", "--yes", help="Confirm destructive changes"),
) -> None:
    """Generate a database migration on the `default` database (UC1.5, §5)."""
    reg = registry()
    if merge:
        merge_migrations(reg, message=message)
        typer.echo("Merged migration heads.")
        return

    def confirm_destructive(ops_list: list[str]) -> bool:
        typer.echo("Destructive operations detected:")
        for item in ops_list:
            typer.echo(f"  - {item}")
        return typer.confirm("Generate migration with destructive operations?")

    run_makemigrations(
        reg,
        message=message,
        app=app,
        yes=yes,
        on_destructive=confirm_destructive,
    )


@cli.command()
def migrate(
    target: str = typer.Argument("head"),
    sql: bool = typer.Option(False, "--sql", help="Preview SQL without executing"),
    rollback: bool = typer.Option(False, "--rollback", help="Downgrade to target revision"),
) -> None:
    """Apply or roll back migrations on the `default` database (UC1.6, §5)."""
    run_migrate(registry(), "default", target, sql=sql, rollback=rollback)


def _sa_type_to_python(sa_type: Any) -> tuple[str, str]:
    """Map reflected SQLAlchemy column type to (python_annotation, col_type_expr)."""
    name = type(sa_type).__name__.upper()
    if "BOOL" in name:
        return "bool", ""
    if "INT" in name:
        return "int", ""
    if "NUMERIC" in name or "DECIMAL" in name:
        return "Decimal", ""
    if "FLOAT" in name or "REAL" in name or "DOUBLE" in name:
        return "float", ""
    if "DATETIME" in name or "TIMESTAMP" in name:
        return "datetime", ""
    if "DATE" in name:
        return "date", ""
    if "TEXT" in name:
        return "str", "Text"
    length = getattr(sa_type, "length", None)
    if length:
        return "str", f"String({length})"
    return "str", ""


def _camel(table_name: str) -> str:
    return "".join(part.capitalize() for part in table_name.split("_") if part) or "TableModel"


def generate_models_from_db(reg: Registry, alias: str = "default") -> str:
    """Reflect tables from database `alias` and emit Obox `models.py` code (UC1.7)."""
    if alias not in reg.database.engines:
        raise ValueError(f"Unknown database alias {alias!r}")
    engine = reg.database.engines[alias]

    def _reflect(conn: Any) -> list[str]:
        insp = sa_inspect(conn)
        lines: list[str] = [
            "from datetime import date, datetime",
            "from decimal import Decimal",
            "",
            "from sqlalchemy import String, Text",
            "from obox.db import Mapped, Model, ModelConfig, col, fk",
            "",
        ]
        tables = sorted(insp.get_table_names())
        for table_name in tables:
            if table_name.startswith(("obox_", "alembic_")):
                continue
            cls_name = _camel(table_name)
            cols = insp.get_columns(table_name)
            pk_cols = set(insp.get_pk_constraint(table_name).get("constrained_columns") or [])
            fks = {
                fk_def["constrained_columns"][0]: fk_def
                for fk_def in insp.get_foreign_keys(table_name)
                if len(fk_def.get("constrained_columns", [])) == 1
            }
            uniques = [
                tuple(uq["column_names"])
                for uq in insp.get_unique_constraints(table_name)
                if uq.get("column_names")
            ]
            cfg_parts = [f'table="{table_name}"', "managed=False"]
            if alias != "default":
                cfg_parts.append(f'database="{alias}"')
            if uniques:
                cfg_parts.append(f"unique={uniques!r}")
            lines.append("")
            lines.append(f"class {cls_name}(Model):")
            lines.append(f"    model_config = ModelConfig({', '.join(cfg_parts)})")
            lines.append("")
            for c in cols:
                cname = str(c["name"])
                if cname == "id" and pk_cols == {"id"}:
                    continue
                py_t, sa_expr = _sa_type_to_python(c["type"])
                ann = f"{py_t} | None" if c.get("nullable") else py_t
                if cname in fks:
                    fk_info = fks[cname]
                    ref_table = fk_info["referred_table"]
                    ref_col = fk_info["referred_columns"][0]
                    lines.append(f'    {cname}: Mapped[{ann}] = fk("{ref_table}.{ref_col}")')
                else:
                    args_list: list[str] = []
                    if sa_expr:
                        args_list.append(sa_expr)
                    if cname in pk_cols:
                        args_list.append("primary_key=True")
                    lines.append(f"    {cname}: Mapped[{ann}] = col({', '.join(args_list)})")
        return lines

    async def _run() -> str:
        async with engine.connect() as conn:
            lines = await conn.run_sync(_reflect)
        await reg.database.dispose()
        return "\n".join(lines) + "\n"

    return asyncio.run(_run())


@cli.command()
def inspectdb(database: str = typer.Option("default", "--database", "-d")) -> None:
    """Generate `models.py` from an existing database schema (UC1.7)."""
    typer.echo(generate_models_from_db(registry(), database))


# ---------------------------------------------------------------------------
# UC1.8 & UC1.9: Internationalisation Messages
# ---------------------------------------------------------------------------


@cli.command()
def makemessages(
    locale: list[str] | None = None,
    path: Path | None = None,
) -> None:
    """Extract translatable messages from Python, Jinja2 templates, and JS (UC1.8)."""
    reg = registry()
    locales = locale or reg.settings.effective_locales()
    written = extract_messages(path or Path("."), locales)
    for p in written:
        typer.echo(f"Updated {p}")


@cli.command()
def compilemessages() -> None:
    """Compile all `.po` message catalogs to `.mo` files (UC1.9)."""
    reg = registry()
    compiled = compile_messages(reg.locale_dirs)
    typer.echo(f"Compiled {len(compiled)} message catalog(s).")


# ---------------------------------------------------------------------------
# UC1.10 & UC1.11: User & Password Management
# ---------------------------------------------------------------------------


@cli.command()
def createsuperuser(noinput: bool = False, email: str | None = None) -> None:
    """Create a superuser account (UC1.10)."""
    create_account(noinput, True, None, email)


@cli.command()
def changepassword(username: str) -> None:
    """Change a user's password and revoke existing sessions (UC1.11)."""
    reg = registry()
    password = typer.prompt("New password", hide_input=True, confirmation_prompt=True)

    async def _change() -> None:
        async with reg.database.session("default") as session:
            ctx = Context(reg, session)
            user_cls = reg.user_model
            user = await session.scalar(select(user_cls).where(user_cls.username == username))
            if user is None:
                raise typer.BadParameter(f"Unknown user {username!r}")
            errors = await ctx.check_password(password, user)
            if errors:
                raise typer.BadParameter(" ".join(errors))
            backend = next((b for b in reg.auth_backends if b.can_change_password), None)
            if backend is None:
                raise typer.BadParameter("No password-capable auth backend configured.")
            await backend.set_password(ctx, user, password)
            user.session_version += 1
            await revoke_user_sessions(session, user.id)
            await session.commit()
        await reg.database.dispose()

    asyncio.run(_change())
    typer.echo(f"Password updated for {username}")


def create_account(noinput: bool, admin: bool, role: str | None, email: str | None = None) -> None:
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

    async def create() -> None:
        async with reg.database.session("default") as session:
            ctx = Context(reg, session)
            user_cls = reg.user_model
            user = user_cls(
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


# ---------------------------------------------------------------------------
# UC1.12: Static Files
# ---------------------------------------------------------------------------


@cli.command()
def collectstatic(output: Path | None = None) -> None:
    """Collect static files in override order, hash, rewrite CSS, write manifest.json (UC1.12)."""
    reg = registry()
    manifest = run_collectstatic(reg, dest=output)
    typer.echo(f"Collected {len(manifest)} static file(s) to {output or reg.settings.STATIC_ROOT}")


# ---------------------------------------------------------------------------
# UC1.13 & UC1.14: Background Task Worker & Periodic Scheduler
# ---------------------------------------------------------------------------


@cli.command()
def worker(
    queues: str = typer.Option("default", "--queues", "-q"),
    concurrency: int = typer.Option(4, "--concurrency", "-c"),
) -> None:
    """Run the database-backed background task worker (UC1.13, §28)."""
    reg = registry()
    queue_list = [q.strip() for q in queues.split(",") if q.strip()]
    w = TaskWorker(reg, queues=queue_list, concurrency=concurrency)

    async def _serve() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, w.stop)
        await w.run()
        await reg.database.dispose()

    asyncio.run(_serve())


@cli.command()
def scheduler(poll_interval: float = typer.Option(10.0, "--interval")) -> None:
    """Run the periodic task scheduler (UC1.14, §28)."""
    reg = registry()
    sched = TaskScheduler(reg, poll_interval=poll_interval)

    async def _serve() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, sched.stop)
        await sched.run()
        await reg.database.dispose()

    asyncio.run(_serve())


# ---------------------------------------------------------------------------
# UC1.16 & UC1.17: Interactive Async Shell & Routes Listing
# ---------------------------------------------------------------------------


@cli.command()
def shell() -> None:
    """Start an interactive shell with Obox registry, settings, and models loaded (UC1.16)."""
    reg = registry()
    namespace: dict[str, Any] = {
        "asyncio": asyncio,
        "reg": reg,
        "settings": reg.settings,
        "database": reg.database,
        "models": reg.database.models,
    }
    for m in reg.database.models.values():
        namespace[m.__name__] = m
    code.interact(
        banner="Obox interactive shell (reg, settings, database, models loaded)",
        local=namespace,
    )


@cli.command()
def routes(events: bool = False) -> None:
    """List every registered route with its path, name, permission, and class (UC1.17)."""
    reg = registry()
    for s in reg.routes.values():
        target = s.handler.__name__ if s.handler else s.view.__name__
        typer.echo(f"{s.path}  {s.name}  {s.perm}  {','.join(s.methods)}  {target}")
    if events:
        typer.echo(reg.handlers)


@perms.command("list")
def catalog() -> None:
    for p in sorted(registry().permissions):
        typer.echo(p)


@perms.command()
def sync(roles: bool = False) -> None:
    asyncio.run(auth.sync(registry(), reapply=roles))


@files_cli.command()
def gc() -> None:
    async def cleanup() -> None:
        reg = registry()
        root = reg.settings.MEDIA_ROOT
        async with reg.database.session("default") as session:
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


def load_extensions() -> None:
    """Load custom Typer commands registered by apps and plugins (UC1.18)."""
    if not Path("settings.py").exists():
        return
    try:
        reg = registry()
    except Exception:  # noqa: BLE001
        return
    for pkg in reg.settings.INSTALLED_APPS:
        cmd_dir = Path(*pkg.split("."), "commands")
        if not cmd_dir.is_dir():
            continue
        for cmd in sorted(cmd_dir.glob("[!_]*.py")):
            mod = import_module(f"{pkg}.commands.{cmd.stem}")
            if isinstance(getattr(mod, "app", None), typer.Typer):
                cli.add_typer(mod.app, name=cmd.stem)
            elif callable(getattr(mod, "main", None)):
                cli.command(cmd.stem)(mod.main)
    for plugin in reg.plugins:
        plugin.register_cli(cli)


def main() -> None:
    sys.path.insert(0, str(Path.cwd()))
    if sys.argv[1:2] != ["createproject"]:
        load_extensions()
    cli()
