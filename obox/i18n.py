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
from babel.dates import (
    format_date,
    format_datetime,
    format_time,
    format_timedelta,
    get_day_names,
)
from babel.dates import parse_date as babel_parse_date
from babel.messages.catalog import Catalog
from babel.messages.extract import extract_from_dir
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po, write_po
from babel.numbers import NumberFormatError, format_decimal
from babel.numbers import parse_decimal as babel_parse_decimal

__all__ = [
    "LazyString",
    "Localization",
    "Localizer",
    "compile_messages",
    "extract_messages",
    "gettext",
    "gettext_lazy",
    "gettext_noop",
    "ngettext",
    "normalize_nfc",
    "pgettext",
]

LANGUAGE_RANGE = re.compile(r"\*|[a-z]{1,8}(?:-[a-z0-9]{1,8})*", re.ASCII)


def normalize_nfc(text: str) -> str:
    """Normalize text to Unicode NFC (§12)."""
    return unicodedata.normalize("NFC", text)


def gettext_noop(message: str) -> str:
    return message


class LazyString:
    """Lazy translatable string evaluated against the active request locale (§12)."""

    __slots__ = ("message", "values")

    def __init__(self, message: str, **values: object) -> None:
        self.message = message
        self.values = values

    def resolve(self) -> str:
        from .core import current

        ctx = current.get(None)
        if ctx is not None:
            return ctx.locale.gettext(self.message, **self.values)
        return self.message.format(**self.values) if self.values else self.message

    def __str__(self) -> str:
        return self.resolve()

    def __repr__(self) -> str:
        return f"LazyString({self.message!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, LazyString):
            return self.message == other.message and self.values == other.values
        if isinstance(other, str):
            return str(self) == other
        return NotImplemented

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
    from .core import current

    raw = message.message if isinstance(message, LazyString) else message
    merged = {**(message.values if isinstance(message, LazyString) else {}), **values}
    ctx = current.get(None)
    if ctx is not None:
        return ctx.locale.gettext(raw, **merged)
    return raw.format(**merged) if merged else raw


def pgettext(context: str, message: str, **values: object) -> str:
    from .core import current

    ctx = current.get(None)
    if ctx is not None:
        return ctx.locale.pgettext(context, message, **values)
    return message.format(**values) if values else message


def ngettext(singular: str, plural: str, count: int) -> str:
    from .core import current

    ctx = current.get(None)
    if ctx is not None:
        return ctx.locale.ngettext(singular, plural, count)
    template = singular if count == 1 else plural
    return template.format(count=count)


@dataclass(frozen=True, slots=True)
class Localizer:
    locale: Locale
    timezone: ZoneInfo
    messages: NullTranslations = field(default_factory=NullTranslations)

    def with_timezone(self, tz: str | ZoneInfo) -> Localizer:
        zone = tz if isinstance(tz, ZoneInfo) else ZoneInfo(tz)
        return Localizer(self.locale, zone, self.messages)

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
        if isinstance(message, LazyString):
            merged = {**message.values, **values}
            raw = message.message
        else:
            merged = values
            raw = message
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
        try:
            return date.fromisoformat(text)
        except ValueError:
            pass
        for fmt in ("%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
            if fmt == "%d/%m/%Y" and self.locale.language == "en" and self.locale.territory == "US":
                continue
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=UTC).date()
            except ValueError:
                continue
        try:
            return babel_parse_date(text, locale=self.locale)
        except (ValueError, IndexError) as exc:
            raise ValueError(f"Invalid date {raw!r}") from exc

    def parse_datetime(self, raw: str) -> datetime:
        text = normalize_nfc(raw).strip()
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            dt = None
            for fmt in (
                "%d/%m/%Y %H:%M:%S",
                "%d/%m/%Y %H:%M",
                "%m/%d/%Y %H:%M:%S",
                "%m/%d/%Y %H:%M",
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M",
            ):
                try:
                    dt = datetime.strptime(text, fmt).replace(tzinfo=self.timezone)
                    break
                except ValueError:
                    continue
            if dt is None:
                raise ValueError(f"Invalid datetime {raw!r}") from None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self.timezone)
        return dt.astimezone(UTC)

    def parse_decimal(self, raw: str) -> Decimal:
        text = normalize_nfc(raw).strip()
        if not text:
            raise ValueError("Empty decimal")
        # Plain ASCII numeric string without grouping (e.g. "1234.56" from HTML number inputs)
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
        """Return translated messages mapping suitable for JS clients (§12)."""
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
        if isinstance(kind, str):
            kinds: dict[str, type[object]] = {
                "date": date,
                "datetime": datetime,
                "datetime-local": datetime,
                "time": time,
                "Decimal": Decimal,
                "int": int,
                "float": float,
                "bool": bool,
            }
            kind = kinds.get(kind)
        if isinstance(value, str) and kind in (datetime, date, time, Decimal, int, float):
            try:
                if kind is Decimal:
                    value = Decimal(value)
                elif kind is datetime:
                    value = datetime.fromisoformat(value)
                elif kind is date:
                    value = date.fromisoformat(value)
                elif kind is time:
                    value = time.fromisoformat(value)
                elif kind is int:
                    value = int(value)
                elif kind is float:
                    value = float(value)
            except (ValueError, ArithmeticError):
                return value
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
            try:
                return format_decimal(
                    value,
                    locale=self.locale,
                    decimal_quantization=False,
                    numbering_system="default",
                )
            except ArithmeticError:
                return value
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


class Localization:
    def __init__(
        self,
        language: str,
        supported: Sequence[str],
        directories: Sequence[Path],
        timezone: str,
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
            found: list[GNUTranslations] = []
            prefixes = locale_prefixes(str(locale))
            prefixes.insert(1, tag.replace("_", "-"))
            for prefix in dict.fromkeys(prefixes):
                locale_name = prefix.replace("-", "_")
                for directory in self.directories:
                    path = directory / locale_name / "LC_MESSAGES" / "messages.po"
                    if path not in catalogs:
                        catalogs[path] = load_catalog(path, locale_name)
                    if (catalog := catalogs[path]) is not None:
                        found.append(catalog)
            messages: NullTranslations = NullTranslations()
            for catalog in reversed(found):
                fallback = copy(catalog)
                fallback.add_fallback(messages)
                messages = fallback
            self.locales[key] = Localizer(locale, self.timezone, messages)
        self.default = next(iter(self.locales.values()))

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
        """Resolve locale: URL -> user -> session/cookie -> Accept-Language -> default (§12)."""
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

    def select(self, header: str) -> Localizer:
        preferences: list[tuple[float, str]] = []
        for entry in header.split(","):
            tag, _, parameter = entry.lower().partition(";")
            tag = tag.strip()
            parameter = parameter.strip()
            if len(tag) > 255 or not LANGUAGE_RANGE.fullmatch(tag):
                continue
            try:
                quality = float(parameter.removeprefix("q=")) if parameter else 1.0
            except ValueError:
                continue
            if 0 <= quality <= 1 and (not parameter or parameter.startswith("q=")):
                preferences.append((quality, tag))
        excluded = {tag for quality, tag in preferences if quality == 0}
        for quality, tag in sorted(preferences, key=lambda item: -item[0]):
            if quality == 0:
                break
            if tag == "*":
                for language, localizer in self.locales.items():
                    if not any(
                        language == other or language.startswith(f"{other}-")
                        for _, other in preferences
                        if other != "*"
                    ):
                        return localizer
                continue
            for prefix in locale_prefixes(tag):
                if prefix in self.locales and (prefix == tag or prefix not in excluded):
                    return self.locales[prefix]
                for language, localizer in self.locales.items():
                    if language not in excluded and language.startswith(f"{prefix}-"):
                        return localizer
        return self.default


def extract_messages(
    source_dir: Path,
    locales: Sequence[str],
    *,
    locale_dir: Path | None = None,
) -> list[Path]:
    """Extract Python, Jinja2, and JS translatable messages into .po files (§1.8, §12)."""
    target_root = locale_dir or (source_dir / "locale")
    method_map = [
        ("**.py", "python"),
        ("**/templates/**.html", "jinja2"),
        ("**.js", "javascript"),
    ]
    keywords = {
        "_": None,
        "gettext": None,
        "gettext_lazy": None,
        "gettext_noop": None,
        "ngettext": (1, 2),
        "pgettext": ((1, "c"), 2),
    }
    catalog = Catalog(charset="utf-8")
    for filename, lineno, message, comments, context in extract_from_dir(
        str(source_dir),
        method_map=method_map,
        keywords=keywords,
    ):
        catalog.add(
            message,
            locations=[(filename, lineno)],
            auto_comments=comments,
            context=context,
        )
    written: list[Path] = []
    for lang in locales:
        locale_name = lang.replace("-", "_")
        po_path = target_root / locale_name / "LC_MESSAGES" / "messages.po"
        po_path.parent.mkdir(parents=True, exist_ok=True)
        if po_path.is_file():
            with po_path.open("rb") as f:
                existing = read_po(f, locale=locale_name)
            existing.update(catalog)
            out_catalog = existing
        else:
            out_catalog = copy(catalog)
            out_catalog.locale = Locale.parse(locale_name)
        with po_path.open("wb") as f:
            write_po(f, out_catalog)
        written.append(po_path)
    return written


def compile_messages(directories: Sequence[Path]) -> list[Path]:
    """Compile all .po message catalogs to .mo binary files (§1.9, §12)."""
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
