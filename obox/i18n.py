import re
from copy import copy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from gettext import GNUTranslations, NullTranslations
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from babel import Locale, UnknownLocaleError
from babel.dates import format_date, format_datetime, format_time, format_timedelta, get_day_names
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.numbers import format_decimal

LANGUAGE_RANGE = re.compile(r"\*|[a-z]{1,8}(?:-[a-z0-9]{1,8})*", re.ASCII)


def gettext_noop(message: str) -> str:
    return message


@dataclass(frozen=True, slots=True)
class Localizer:
    locale: Locale
    timezone: ZoneInfo
    messages: NullTranslations = field(default_factory=NullTranslations)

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

    def gettext(self, message: str, **values: object) -> str:
        if not message:
            return message
        translated = self.messages.gettext(message)
        return translated.format(**values) if values else translated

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

    def format(self, value: object, kind: type[object] | str | None = None) -> object:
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
    def __init__(self, language: str, supported: list[str], directories: list[Path], timezone: str):
        self.timezone = ZoneInfo(timezone)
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
                for directory in directories:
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
