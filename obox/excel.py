from __future__ import annotations

import asyncio
import csv
import enum
import io
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import openpyxl

from .i18n import normalize_nfc

if TYPE_CHECKING:
    from .i18n import Localizer

__all__ = [
    "export_csv",
    "export_xlsx",
    "generate_import_template",
    "neutralize_formula",
    "parse_xlsx_rows",
]

_DANGEROUS_PREFIXES = (
    "=",
    "+",
    "-",
    "@",
    "\t",
    "\r",
    "\n",
    "\uff1d",
    "\uff0b",
    "\uff0d",
    "\uff20",
)


def neutralize_formula(value: str) -> str:
    """Neutralize spreadsheet formula injection payloads (OWASP CWE-1236, §30)."""
    stripped = value.lstrip()
    if stripped.startswith(_DANGEROUS_PREFIXES):
        return f"\t{value}"
    return value


def _excel_value(val: Any, localizer: Localizer | None = None) -> tuple[Any, bool]:
    """Convert a Python value into a typed Excel value and whether it must be forced to string."""
    if val is None:
        return None, False
    if isinstance(val, enum.Enum):
        val = val.value
    if isinstance(val, bool):
        return val, False
    if isinstance(val, (int, float, Decimal)):
        return val, False
    if isinstance(val, datetime):
        dt = val.replace(tzinfo=UTC) if val.tzinfo is None else val
        if localizer is not None:
            dt = dt.astimezone(localizer.timezone)
        # Excel does not support tzinfo on datetimes; store local naive datetime
        return dt.replace(tzinfo=None), False
    if isinstance(val, date):
        return val, False
    text = normalize_nfc(str(val))
    return text, True


def _build_xlsx_bytes(
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    title: str = "Export",
    localizer: Localizer | None = None,
) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    if ws is None:
        ws = wb.create_sheet()
    ws.title = title[:31] or "Export"
    for col_idx, header in enumerate(headers, start=1):
        cell: Any = ws.cell(row=1, column=col_idx)
        cell.value = neutralize_formula(str(header))
        cell.data_type = "s"
    for row_idx, row in enumerate(rows, start=2):
        for col_idx, raw_val in enumerate(row, start=1):
            val, is_str = _excel_value(raw_val, localizer)
            cell = ws.cell(row=row_idx, column=col_idx)
            if is_str and isinstance(val, str):
                safe = neutralize_formula(val)
                cell.value = safe
                cell.data_type = "s"
            else:
                cell.value = val
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def export_xlsx(
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    title: str = "Export",
    localizer: Localizer | None = None,
) -> bytes:
    """Export typed spreadsheet values with formula neutralization in a thread (§12, §17, §30)."""
    return await asyncio.to_thread(
        _build_xlsx_bytes, list(headers), [list(r) for r in rows], title=title, localizer=localizer
    )


def export_csv(
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    localizer: Localizer | None = None,
) -> str:
    """Export CSV with OWASP formula neutralization on every string cell (§30)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([neutralize_formula(str(h)) for h in headers])
    for row in rows:
        out: list[Any] = []
        for raw in row:
            if raw is None:
                out.append("")
            elif isinstance(raw, (int, float, Decimal, bool)):
                out.append(raw)
            elif isinstance(raw, (datetime, date)):
                out.append(localizer.format(raw) if localizer else raw.isoformat())
            else:
                out.append(neutralize_formula(normalize_nfc(str(raw))))
        writer.writerow(out)
    return buf.getvalue()


async def generate_import_template(headers: Sequence[str], *, title: str = "Import") -> bytes:
    return await export_xlsx(headers, [], title=title)


def _read_xlsx_sync(
    data: bytes, *, max_rows: int = 20000
) -> tuple[list[str], list[dict[str, Any]]]:
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb.active
        if ws is None:
            return [], []
        rows_iter = ws.iter_rows(values_only=True)
        try:
            header_row = next(rows_iter)
        except StopIteration:
            return [], []
        headers = [normalize_nfc(str(h)).strip() if h is not None else "" for h in header_row]
        records: list[dict[str, Any]] = []
        for idx, values in enumerate(rows_iter, start=2):
            if idx - 1 > max_rows:
                raise ValueError(f"Import exceeds maximum of {max_rows} rows.")
            if all(v is None or (isinstance(v, str) and not v.strip()) for v in values):
                continue
            row_dict: dict[str, Any] = {"_row": idx}
            for col_name, val in zip(headers, values, strict=False):
                if not col_name:
                    continue
                if isinstance(val, str):
                    row_dict[col_name] = normalize_nfc(val)
                else:
                    row_dict[col_name] = val
            records.append(row_dict)
        return headers, records
    finally:
        wb.close()


async def parse_xlsx_rows(
    data: bytes,
    *,
    max_rows: int = 20000,
) -> tuple[list[str], list[dict[str, Any]]]:
    """Read an uploaded `.xlsx` file off the event loop (§17 Excel Import)."""
    return await asyncio.to_thread(_read_xlsx_sync, data, max_rows=max_rows)
