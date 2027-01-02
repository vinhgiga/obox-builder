from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
from collections.abc import Sequence
from hashlib import file_digest, sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.staticfiles import NotModifiedResponse
from starlette.types import Scope

if TYPE_CHECKING:
    from .core import Registry

__all__ = [
    "StaticResolver",
    "collectstatic",
    "route_url",
    "static_url",
]

_VERSION = re.compile(r"^v/[0-9a-f]{64}/")
_CSS_URL_RE = re.compile(
    r"""(url\(\s*['"]?)(?!data:|https?:|//|#)([^'")]+)(['"]?\s*\))""",
    re.IGNORECASE,
)
_CSS_IMPORT_RE = re.compile(
    r"""(@import\s+['"])(?!https?:|//)([^'"]+)(['"])""",
    re.IGNORECASE,
)


def _hashed_relpath(relpath: str, digest_hex: str) -> str:
    short = digest_hex[:12]
    stem, ext = posixpath.splitext(relpath)
    return f"{stem}.{short}{ext}"


def _rewrite_css(
    css_text: str,
    css_relpath: str,
    manifest: dict[str, str],
) -> str:
    css_dir = posixpath.dirname(css_relpath)

    def resolve_target(raw_ref: str) -> str:
        # Split query/hash fragment (e.g. font.woff2?v=1#iefix)
        base, sep, suffix = raw_ref.partition("?")
        if not sep:
            base, sep, suffix = raw_ref.partition("#")
        if base.startswith("/"):
            return raw_ref
        target_rel = posixpath.normpath(posixpath.join(css_dir, base))
        hashed = manifest.get(target_rel)
        if not hashed:
            return raw_ref
        rel_out = posixpath.relpath(hashed, css_dir or ".")
        return f"{rel_out}{sep}{suffix}"

    def repl(match: re.Match[str]) -> str:
        return f"{match.group(1)}{resolve_target(match.group(2))}{match.group(3)}"

    return _CSS_IMPORT_RE.sub(repl, _CSS_URL_RE.sub(repl, css_text))


def _iter_static_files(roots: Sequence[Path]) -> dict[str, Path]:
    sources: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        root_resolved = root.resolve()
        for item in sorted(root_resolved.rglob("*")):
            resolved = item.resolve()
            if resolved.is_relative_to(root_resolved) and resolved.is_file():
                sources.setdefault(item.relative_to(root_resolved).as_posix(), resolved)
    return sources


class StaticResolver:
    """Resolves static files in §11 override order: project -> app -> plugin -> framework."""

    def __init__(
        self,
        *,
        roots: Sequence[Path],
        static_url_prefix: str = "/static",
        static_base_url: str | None = None,
        static_root: Path | None = None,
        debug: bool = False,
    ) -> None:
        self.roots: list[Path] = [r.resolve() for r in roots if r.is_dir()]
        self.static_url_prefix = "/" + static_url_prefix.strip("/")
        self.static_base_url = (
            static_base_url.rstrip("/") if static_base_url and not debug else None
        )
        self.static_root = static_root.resolve() if static_root else None
        self.debug = debug
        self.manifest: dict[str, str] = {}
        self._reverse_manifest: dict[str, Path] = {}
        self._etags: dict[str, str] = {}
        self._build_index()

    def _build_index(self) -> None:
        if not self.debug and self.static_root and (self.static_root / "manifest.json").is_file():
            raw = json.loads((self.static_root / "manifest.json").read_text(encoding="utf-8"))
            self.manifest = {str(k): str(v) for k, v in cast("dict[str, Any]", raw).items()}
            for logical, hashed in self.manifest.items():
                candidate = (self.static_root / hashed).resolve()
                if candidate.is_file() and candidate.is_relative_to(self.static_root):
                    self._reverse_manifest[hashed] = candidate
                    self._reverse_manifest[logical] = candidate
                    with candidate.open("rb") as f:
                        self._etags[str(candidate)] = f'"{file_digest(f, "sha256").hexdigest()}"'
            return

        for rel, resolved in _iter_static_files(self.roots).items():
            if not self.debug:
                with resolved.open("rb") as f:
                    digest_hex = file_digest(f, "sha256").hexdigest()
                hashed = _hashed_relpath(rel, digest_hex)
                self.manifest[rel] = hashed
                self._reverse_manifest[hashed] = self._reverse_manifest[rel] = resolved
                self._etags[str(resolved)] = f'"{digest_hex}"'
            else:
                self._reverse_manifest[rel] = resolved

    def url(self, path: str, root_path: str = "") -> str:
        if path.startswith(("http://", "https://", "//", "data:")):
            return path
        # Preserve ?query and #fragment across manifest lookup
        raw_path, sep, suffix = path.partition("?")
        if not sep:
            raw_path, sep, suffix = path.partition("#")
        clean = raw_path.lstrip("/")
        if clean.startswith("static/"):
            clean = clean.removeprefix("static/")
        if clean.startswith("obox/"):
            clean = clean.removeprefix("obox/")
        clean = _VERSION.sub("", clean)
        mapped = self.manifest.get(clean, clean)
        base = self.static_base_url or f"{root_path}{self.static_url_prefix}"
        return f"{base}/{mapped}{sep}{suffix}"

    def resolve_file(self, relpath: str) -> tuple[Path | None, bool]:
        """Return (resolved_path, is_immutable) for a URL path under /static/."""
        clean = relpath.lstrip("/")
        if clean.startswith("obox/"):
            clean = clean.removeprefix("obox/")
        if _VERSION.match(clean):
            return None, False
        if not self.debug:
            hit = self._reverse_manifest.get(clean)
            if hit is not None:
                is_hashed = clean in self.manifest.values()
                return hit, is_hashed
            return None, False
        # Dev mode: check live filesystem in override order so edits appear immediately
        if ".." in clean.split("/"):
            return None, False
        for root in self.roots:
            candidate = (root / clean).resolve()
            if candidate.is_relative_to(root) and candidate.is_file():
                return candidate, False
        return None, False

    def serve(self, relpath: str, scope: Scope) -> Response:
        full_path, immutable = self.resolve_file(relpath)
        if full_path is None:
            raise HTTPException(404)
        stat_res = os.stat(full_path)
        response = FileResponse(full_path, stat_result=stat_res)
        headers = response.headers
        if "last-modified" in headers:
            del headers["last-modified"]
        if self.debug:
            if "etag" in headers:
                del headers["etag"]
            headers["cache-control"] = "no-store"
            return response
        etag = self._etags.get(str(full_path))
        if etag:
            headers["etag"] = etag
        headers["cache-control"] = (
            "public, max-age=31536000, immutable" if immutable else "no-cache"
        )
        req_headers = Headers(scope=scope)
        if etag and req_headers.get("if-none-match") == etag:
            return NotModifiedResponse(headers)
        return response


def collectstatic(reg: Registry, dest: Path | None = None) -> dict[str, str]:
    """Collect static files in override order, hash, rewrite CSS, write manifest.json (§11)."""
    target_dir = (dest or reg.settings.STATIC_ROOT).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    sources = _iter_static_files(reg.static_dirs)
    manifest: dict[str, str] = {}

    def _emit(rel: str, payload: bytes, src: Path | None = None) -> None:
        hashed = _hashed_relpath(rel, sha256(payload).hexdigest())
        manifest[rel] = hashed
        for out_rel in (rel, hashed):
            out_path = target_dir / out_rel
            out_path.parent.mkdir(parents=True, exist_ok=True)
            if src is not None:
                shutil.copy2(src, out_path)
            else:
                out_path.write_bytes(payload)

    css_files: list[tuple[str, Path]] = []
    for rel, src in sorted(sources.items()):
        if rel.endswith(".css"):
            css_files.append((rel, src))
        else:
            _emit(rel, src.read_bytes(), src)
    for rel, src in css_files:
        _emit(rel, _rewrite_css(src.read_text(encoding="utf-8"), rel, manifest).encode("utf-8"))

    (target_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def static_url(request: Request, url: str) -> str:
    if not url:
        return ""
    resolver = cast("StaticResolver | None", getattr(request.app.state, "static_resolver", None))
    if resolver is not None:
        return resolver.url(url, root_path=request.scope.get("root_path", ""))
    if not url.startswith("/static/"):
        return url
    base = getattr(request.app.state, "static_base", None) or (
        request.scope.get("root_path", "") + "/static"
    )
    path = _VERSION.sub("", url.removeprefix("/static/"))
    return f"{base}/{getattr(request.app.state, 'static_prefix', '')}{path}"


def route_url(request: Request, name: str, path: str) -> str:
    if name in ("static", "project_static"):
        return static_url(request, path)
    return request.scope.get("root_path", "") + path
