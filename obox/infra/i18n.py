from __future__ import annotations

import contextlib
import re
import unicodedata
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation
from gettext import GNUTranslations, NullTranslations
from io import BytesIO
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from babel import Locale, UnknownLocaleError
from babel.dates import format_date, format_datetime, format_time, format_timedelta, get_day_names
from babel.dates import parse_date as babel_parse_date
from babel.messages.catalog import Catalog
from babel.messages.extract import extract_from_dir
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po, write_po
from babel.numbers import NumberFormatError, format_decimal
from babel.numbers import parse_decimal as babel_parse_decimal

from .runtime import current

LANGUAGE_RANGE = re.compile(r"\*|[a-z]{1,8}(?:-[a-z0-9]{1,8})*", re.ASCII)
_KIND_MAP: dict[str, type[object]] = {
    "date": date,
    "datetime": datetime,
    "datetime-local": datetime,
    "time": time,
    "Decimal": Decimal,
    "int": int,
    "float": float,
    "bool": bool,
}
_PARSERS: dict[type[object], Any] = {
    Decimal: Decimal,
    datetime: datetime.fromisoformat,
    date: date.fromisoformat,
    time: time.fromisoformat,
    int: int,
    float: float,
}
_DATETIME_FMTS = (
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%m/%d/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
)


def normalize_nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def gettext_noop(message: str) -> str:
    return message


class LazyString:
    __slots__ = ("message", "values")

    def __init__(self, message: str, **values: object) -> None:
        self.message, self.values = message, values

    def resolve(self) -> str:
        ctx = current.get(None)
        if ctx is not None:
            return str(ctx.locale.gettext(self.message, **self.values))
        return self.message.format(**self.values) if self.values else self.message

    def __str__(self) -> str:
        return self.resolve()

    def __repr__(self) -> str:
        return f"LazyString({self.message!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, LazyString):
            return self.message == other.message and self.values == other.values
        return str(self) == other if isinstance(other, str) else NotImplemented

    def __hash__(self) -> int:
        return hash((self.message, tuple(sorted(self.values.items()))))

    def __len__(self) -> int:
        return len(str(self))

    def __bool__(self) -> bool:
        return bool(self.message)

    def __add__(self, other: object) -> str:
        return str(self) + str(other)

    def __radd__(self, other: object) -> str:
        return str(other) + str(self)

    def format(self, *args: object, **kwargs: object) -> str:
        return str(self).format(*args, **kwargs)


def gettext_lazy(message: str, **values: object) -> LazyString:
    return LazyString(message, **values)


def gettext(message: str | LazyString, **values: object) -> str:
    raw = message.message if isinstance(message, LazyString) else message
    merged = {**(message.values if isinstance(message, LazyString) else {}), **values}
    ctx = current.get(None)
    if ctx is not None:
        return str(ctx.locale.gettext(raw, **merged))
    return raw.format(**merged) if merged else raw


def pgettext(context: str, message: str, **values: object) -> str:
    ctx = current.get(None)
    if ctx is not None:
        return str(ctx.locale.pgettext(context, message, **values))
    return message.format(**values) if values else message


def ngettext(singular: str, plural: str, count: int) -> str:
    ctx = current.get(None)
    if ctx is not None:
        return str(ctx.locale.ngettext(singular, plural, count))
    return (singular if count == 1 else plural).format(count=count)


@dataclass(frozen=True, slots=True)
class Localizer:
    locale: Locale
    timezone: ZoneInfo
    messages: NullTranslations = field(default_factory=NullTranslations)

    def with_timezone(self, tz: str | ZoneInfo) -> Localizer:
        return Localizer(
            self.locale, tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz), self.messages
        )

    @property
    def language(self) -> str:
        return str(self.locale).replace("_", "-")

    @property
    def direction(self) -> str:
        return "rtl" if self.locale.character_order == "right-to-left" else "ltr"

    @property
    def weekdays(self) -> list[str]:
        names = get_day_names(width="abbreviated", locale=self.locale)
        return [names[index] for index in range(7)]

    def gettext(self, message: str | LazyString, **values: object) -> str:
        raw, merged = (
            (message.message, {**message.values, **values})
            if isinstance(message, LazyString)
            else (message, values)
        )
        if not raw:
            return raw
        translated = self.messages.gettext(raw)
        return translated.format(**merged) if merged else translated

    def pgettext(self, context: str, message: str, **values: object) -> str:
        translated = self.messages.pgettext(context, message)
        return translated.format(**values) if values else translated

    def ngettext(self, singular: str, plural: str, count: int) -> str:
        return self.messages.ngettext(singular, plural, count).format(count=self.format(count))

    def relative_time(self, value: datetime) -> str:
        value = value.replace(tzinfo=UTC) if value.tzinfo is None else value
        delta = value - datetime.now(UTC)
        if abs(delta.total_seconds()) < 1:
            return self.gettext(gettext_noop("Just now"))
        return format_timedelta(delta, format="short", add_direction=True, locale=self.locale)

    def parse_date(self, raw: str) -> date:
        text = normalize_nfc(raw).strip()
        with contextlib.suppress(ValueError):
            return date.fromisoformat(text)
        for fmt in ("%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
            if fmt == "%d/%m/%Y" and self.locale.language == "en" and self.locale.territory == "US":
                continue
            with contextlib.suppress(ValueError):
                return datetime.strptime(text, fmt).replace(tzinfo=UTC).date()
        try:
            return babel_parse_date(text, locale=self.locale)
        except (ValueError, IndexError) as exc:
            raise ValueError(f"Invalid date {raw!r}") from exc

    def parse_datetime(self, raw: str) -> datetime:
        text = normalize_nfc(raw).strip()
        dt: datetime | None = None
        with contextlib.suppress(ValueError):
            dt = datetime.fromisoformat(text)
        if dt is None:
            for fmt in _DATETIME_FMTS:
                with contextlib.suppress(ValueError):
                    dt = datetime.strptime(text, fmt).replace(tzinfo=self.timezone)
                    break
        if dt is None:
            raise ValueError(f"Invalid datetime {raw!r}")
        return (dt.replace(tzinfo=self.timezone) if dt.tzinfo is None else dt).astimezone(UTC)

    def parse_decimal(self, raw: str) -> Decimal:
        text = normalize_nfc(raw).strip()
        if not text:
            raise ValueError("Empty decimal")
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", text):
            try:
                return Decimal(text)
            except InvalidOperation as exc:
                raise ValueError(f"Invalid number {raw!r}") from exc
        try:
            return babel_parse_decimal(text, locale=self.locale)
        except (NumberFormatError, ValueError, InvalidOperation) as exc:
            raise ValueError(f"Invalid number {raw!r}") from exc

    def catalog_dict(self) -> dict[str, str]:
        catalog: Any = getattr(self.messages, "_catalog", None)
        if not isinstance(catalog, dict):
            return {}
        return {
            str(k): str(v)
            for k, v in cast("dict[Any, Any]", catalog).items()
            if isinstance(k, str) and k and isinstance(v, str)
        }

    def format(self, value: object, kind: type[object] | str | None = None) -> object:
        if isinstance(value, LazyString):
            return self.gettext(value)
        month = kind == "month"
        resolved = _KIND_MAP.get(kind) if isinstance(kind, str) else kind
        if isinstance(value, str) and isinstance(resolved, type) and (p := _PARSERS.get(resolved)):
            with contextlib.suppress(ValueError, ArithmeticError):
                value = p(value)
        if isinstance(value, bool):
            return self.gettext("Yes") if value else self.gettext("No")
        if isinstance(value, datetime):
            return format_datetime(value, tzinfo=self.timezone, locale=self.locale)
        if isinstance(value, date):
            return (
                format_date(value, format="MMMM y", locale=self.locale)
                if month
                else format_date(value, locale=self.locale)
            )
        if isinstance(value, time):
            return format_time(value, locale=self.locale)
        if isinstance(value, (int, float, Decimal)):
            with contextlib.suppress(ArithmeticError):
                return format_decimal(
                    value,
                    locale=self.locale,
                    decimal_quantization=False,
                    numbering_system="default",
                )
        return value


def locale_prefixes(tag: str) -> list[str]:
    parts = tag.replace("_", "-").split("-")
    return ["-".join(parts[:end]) for end in range(len(parts), 0, -1)]


def load_catalog(path: Path, locale: str) -> GNUTranslations | None:
    compiled = path.with_suffix(".mo")
    if compiled.is_file():
        with compiled.open("rb") as file:
            return GNUTranslations(file)
    if path.is_file():
        with path.open("rb") as file:
            catalog = read_po(file, locale=locale, abort_invalid=True)
        with BytesIO() as file:
            write_mo(file, catalog)
            file.seek(0)
            return GNUTranslations(file)
    return None


def _parse_accept_language(header: str) -> list[tuple[float, str]]:
    prefs: list[tuple[float, str]] = []
    for entry in header.split(","):
        tag, _, param = entry.lower().partition(";")
        tag, param = tag.strip(), param.strip()
        if len(tag) > 255 or not LANGUAGE_RANGE.fullmatch(tag):
            continue
        if param and not param.startswith("q="):
            continue
        try:
            q = float(param.removeprefix("q=")) if param else 1.0
        except ValueError:
            continue
        if 0 <= q <= 1:
            prefs.append((q, tag))
    return prefs


class Localization:
    def __init__(
        self, language: str, supported: Sequence[str], directories: Sequence[Path], timezone: str
    ) -> None:
        self.timezone = ZoneInfo(timezone)
        self.directories = list(directories)
        catalogs: dict[Path, GNUTranslations | None] = {}
        self.locales: dict[str, Localizer] = {}
        for tag in [language, *supported]:
            try:
                locale = Locale.parse(tag.replace("_", "-"), sep="-")
            except (ValueError, UnknownLocaleError) as error:
                raise ValueError(f"Unknown Obox locale {tag!r}") from error
            key = str(locale).replace("_", "-").lower()
            if key in self.locales:
                continue
            self.locales[key] = self._build_localizer(locale, tag, catalogs)
        self.default = next(iter(self.locales.values()))

    def _build_localizer(
        self, locale: Locale, tag: str, catalogs: dict[Path, GNUTranslations | None]
    ) -> Localizer:
        prefixes = locale_prefixes(str(locale))
        prefixes.insert(1, tag.replace("_", "-"))
        found: list[GNUTranslations] = []
        for prefix in dict.fromkeys(prefixes):
            locale_name = prefix.replace("-", "_")
            for directory in self.directories:
                path = directory / locale_name / "LC_MESSAGES" / "messages.po"
                if path not in catalogs:
                    catalogs[path] = load_catalog(path, locale_name)
                if (cat := catalogs[path]) is not None:
                    found.append(cat)
        messages: NullTranslations = NullTranslations()
        for cat in reversed(found):
            fallback = copy(cat)
            fallback.add_fallback(messages)
            messages = fallback
        return Localizer(locale, self.timezone, messages)

    def get(self, tag: str | None) -> Localizer | None:
        if not tag:
            return None
        cleaned = tag.strip().replace("_", "-").lower()
        for prefix in locale_prefixes(cleaned):
            if prefix in self.locales:
                return self.locales[prefix]
            for language, localizer in self.locales.items():
                if language.startswith(f"{prefix}-"):
                    return localizer
        return None

    def resolve(
        self,
        *,
        url_lang: str | None = None,
        user_lang: str | None = None,
        session_lang: str | None = None,
        cookie_lang: str | None = None,
        accept_language: str = "",
        timezone_name: str | None = None,
    ) -> Localizer:
        chosen = (
            self.get(url_lang)
            or self.get(user_lang)
            or self.get(session_lang)
            or self.get(cookie_lang)
            or (self.select(accept_language) if accept_language else None)
            or self.default
        )
        if timezone_name:
            with contextlib.suppress(ZoneInfoNotFoundError):
                chosen = chosen.with_timezone(timezone_name)
        return chosen

    def _match_tag(
        self, tag: str, excluded: set[str], prefs: list[tuple[float, str]]
    ) -> Localizer | None:
        if tag == "*":
            for language, localizer in self.locales.items():
                if not any(
                    language == o or language.startswith(f"{o}-") for _, o in prefs if o != "*"
                ):
                    return localizer
            return None
        for prefix in locale_prefixes(tag):
            if prefix in self.locales and (prefix == tag or prefix not in excluded):
                return self.locales[prefix]
            for language, localizer in self.locales.items():
                if language not in excluded and language.startswith(f"{prefix}-"):
                    return localizer
        return None

    def select(self, header: str) -> Localizer:
        prefs = _parse_accept_language(header)
        excluded = {tag for q, tag in prefs if q == 0}
        for q, tag in sorted(prefs, key=lambda item: -item[0]):
            if q == 0:
                break
            if matched := self._match_tag(tag, excluded, prefs):
                return matched
        return self.default


def extract_messages(
    source_dir: Path, locales: Sequence[str], *, locale_dir: Path | None = None
) -> list[Path]:
    target_root = locale_dir or (source_dir / "locale")
    catalog = Catalog(charset="utf-8")
    for filename, lineno, message, comments, ctx_name in extract_from_dir(
        str(source_dir),
        method_map=[
            ("**.py", "python"),
            ("**/templates/**.html", "jinja2"),
            ("**.js", "javascript"),
        ],
        keywords={
            "_": None,
            "gettext": None,
            "gettext_lazy": None,
            "gettext_noop": None,
            "ngettext": (1, 2),
            "pgettext": ((1, "c"), 2),
        },
    ):
        catalog.add(
            message, locations=[(filename, lineno)], auto_comments=comments, context=ctx_name
        )
    written: list[Path] = []
    for lang in locales:
        locale_name = lang.replace("-", "_")
        po_path = target_root / locale_name / "LC_MESSAGES" / "messages.po"
        po_path.parent.mkdir(parents=True, exist_ok=True)
        if po_path.is_file():
            with po_path.open("rb") as f:
                out_catalog = read_po(f, locale=locale_name)
            out_catalog.update(catalog)
        else:
            out_catalog = copy(catalog)
            out_catalog.locale = Locale.parse(locale_name)
        with po_path.open("wb") as f:
            write_po(f, out_catalog)
        written.append(po_path)
    return written


def compile_messages(directories: Sequence[Path]) -> list[Path]:
    compiled: list[Path] = []
    for root in directories:
        if not root.is_dir():
            continue
        for po_path in sorted(root.rglob("*.po")):
            locale_name = po_path.parent.parent.name
            with po_path.open("rb") as f:
                catalog = read_po(f, locale=locale_name)
            mo_path = po_path.with_suffix(".mo")
            with mo_path.open("wb") as f:
                write_mo(f, catalog)
            compiled.append(mo_path)
    return compiled
