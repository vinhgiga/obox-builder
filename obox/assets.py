import os
import re
from hashlib import file_digest, sha256
from pathlib import Path

from fastapi import FastAPI, Request
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, Response
from starlette.staticfiles import NotModifiedResponse, StaticFiles
from starlette.types import Scope

_VERSION = re.compile(r"^v/[0-9a-f]{64}/")


def static_url(request: Request, url: str) -> str:
    if not url.startswith("/static/"):
        return url
    base = request.app.state.static_base or request.scope.get("root_path", "") + "/static"
    path = _VERSION.sub("", url.removeprefix("/static/"))
    return f"{base}/{request.app.state.static_prefix}{path}"


def route_url(request: Request, name: str, path: str) -> str:
    if name in ("static", "project_static"):
        return static_url(request, path)
    return request.scope.get("root_path", "") + path


class Assets(StaticFiles):
    def __init__(self, directory: Path, etags: dict[str, str], immutable: bool = False):
        super().__init__(directory=directory)
        self.etags = etags
        self.immutable = immutable

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = FileResponse(full_path, stat_result=stat_result, status_code=status_code)
        headers = response.headers
        del headers["last-modified"]
        if not self.etags:
            del headers["etag"]
            headers["cache-control"] = "no-store"
            return response
        # Only serve files included in the startup snapshot.
        if not (etag := self.etags.get(os.fspath(full_path))):
            raise HTTPException(404)
        headers["etag"] = etag
        headers["cache-control"] = (
            "public, max-age=31536000, immutable" if self.immutable else "no-cache"
        )
        if self.is_not_modified(headers, Headers(scope=scope)):
            return NotModifiedResponse(headers)
        return response


def mount_assets(app: FastAPI, debug: bool, base: str | None):
    roots = [("static", "/obox", Path(__file__).resolve().parent / "static")]
    if Path("static").is_dir():
        roots.append(("project_static", "", Path("static").resolve()))
    etags: dict[str, str] = {}
    digest = sha256()
    if not debug:
        for name, suffix, root in roots:
            for path in sorted(root.rglob("*")):
                relative = path.relative_to(root).as_posix()
                if not suffix and _VERSION.match(relative):
                    continue
                resolved = path.resolve()
                if not resolved.is_relative_to(root) or not resolved.is_file():
                    continue
                with path.open("rb") as stream:
                    content = file_digest(stream, "sha256")
                etags[str(resolved)] = f'"{content.hexdigest()}"'
                digest.update(f"{name}/{relative}\0".encode())
                digest.update(content.digest())
    prefix = "" if debug else f"v/{digest.hexdigest()}"
    app.state.static_prefix = prefix + "/" if prefix else ""
    app.state.static_base = base.rstrip("/") if base and not debug else None
    for name, suffix, root in roots:
        if prefix:
            app.mount(f"/static/{prefix}{suffix}", Assets(root, etags, True))
        app.mount("/static" + suffix, Assets(root, etags), name=name)
