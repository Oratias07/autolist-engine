"""Read a supplier spreadsheet into whitelisted rows (phase 3, intake SPEC, DEV 07.12.2026).

Only the columns named in ``invoice.columns`` are read. Every other cell (cost, amount,
totals, bank, addresses, phones) is dropped here and never leaves this module inside the
sheet. The numbers in the columns named in ``invoice.cost_columns`` (cost, amount) are
returned apart, as ``forbidden``, for the writer's fact check only: a number of the
supplier's cost must never reach a product text.
"""

from __future__ import annotations

import csv
import io
import logging
import re
from collections.abc import Callable, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from autolist.core.errors import AutolistError
from autolist.core.models import InvoiceConfig, InvoiceField, InvoiceRow, InvoiceSheet

log = logging.getLogger(__name__)

XLSX = ".xlsx"
XLS = ".xls"
CSV = ".csv"
FORMATS = (XLSX, XLS, CSV)


class InvoiceUnreadable(AutolistError):
    """The spreadsheet cannot be read as an invoice. ``reason`` is said to the owner."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_spreadsheet(filename: str) -> bool:
    return filename.lower().endswith(FORMATS)


def parse_invoice(
    data: bytes,
    filename: str,
    config: InvoiceConfig,
    to_xlsx: Callable[[bytes], bytes] | None = None,
) -> tuple[InvoiceSheet, frozenset[Decimal]]:
    """The rows, and the numbers of the dropped cells (for the fact check, never shown)."""
    name = filename.lower()
    if name.endswith(CSV):
        grid = _csv_grid(data)
    elif name.endswith(XLSX):
        grid = _xlsx_grid(data)
    elif name.endswith(XLS):
        if to_xlsx is None:
            raise InvoiceUnreadable("xls files cannot be read yet")
        grid = _xlsx_grid(to_xlsx(data))
    else:
        raise InvoiceUnreadable("not a spreadsheet (xls, xlsx or csv)")
    return _rows(grid, config)


def _xlsx_grid(data: bytes) -> list[list[Any]]:
    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # a broken or foreign file: said to the owner, never guessed
        raise InvoiceUnreadable("the file could not be opened") from exc
    try:
        ws = wb.worksheets[0]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def _csv_grid(data: bytes) -> list[list[Any]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvoiceUnreadable("the csv file is not UTF-8") from exc
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [list(r) for r in csv.reader(io.StringIO(text), dialect)]


def _norm(value: Any) -> str:
    return " ".join(str(value).split()).casefold() if value is not None else ""


def _cost_columns(row: Sequence[Any], config: InvoiceConfig) -> list[int]:
    names = {_norm(n) for n in config.cost_columns}
    return [j for j, c in enumerate(row) if _norm(c) in names]


def _header(grid: Sequence[Sequence[Any]], config: InvoiceConfig) -> tuple[int, dict[str, int]]:
    wanted = {
        field: {_norm(n) for n in names}
        for field, names in config.columns.model_dump().items()
        if names
    }
    for i, row in enumerate(grid[: config.header_search_rows]):
        cells = [_norm(c) for c in row]
        found: dict[str, int] = {}
        for field, names in wanted.items():
            idx = next((j for j, c in enumerate(cells) if c in names), None)
            if idx is not None:
                found[field] = idx
        if "model" in found and "description" in found:
            return i, found
    raise InvoiceUnreadable("no header row with a model and a description column was found")


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


def _number(value: Any) -> Decimal | None:
    text = _text(value)
    if text is None:
        return None
    try:
        d = Decimal(text.replace(",", ""))
    except InvalidOperation:
        return None
    # 20.0 → 20, never 2E+1: a quantity is shown to the owner as he would write it
    return d.quantize(Decimal(1)) if d == d.to_integral_value() else d.normalize()


_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _rows(grid: list[list[Any]], config: InvoiceConfig) -> tuple[InvoiceSheet, frozenset[Decimal]]:
    head, cols = _header(grid, config)
    kept = set(cols.values())
    width = max((len(r) for r in grid), default=0)
    dropped = [j for j in range(width) if j not in kept]
    cost = _cost_columns(grid[head], config)
    forbidden: set[Decimal] = set()
    rows: list[InvoiceRow] = []
    by_key: dict[tuple[str, str], int] = {}

    def cell(row: Sequence[Any], field: InvoiceField) -> Any:
        j = cols.get(field)
        return row[j] if j is not None and j < len(row) else None

    for i, row in enumerate(grid[head + 1 :], start=head + 2):  # 1-based sheet rows
        for j in cost:  # the cost numbers, for the fact check only
            if j < len(row) and row[j] is not None:
                for m in _NUMBER.findall(str(row[j])):
                    forbidden.add(Decimal(m).normalize())
        model, description = _text(cell(row, "model")), _text(cell(row, "description"))
        if model is None or description is None:
            continue  # a totals row, a unit row or an empty row
        key = (model, _norm(description))
        qty = _number(cell(row, "quantity"))
        if key in by_key:
            first = rows[by_key[key]]
            total = None if first.quantity is None or qty is None else first.quantity + qty
            rows[by_key[key]] = first.model_copy(
                update={
                    "quantity": total,
                    "merged_rows": (first.merged_rows or [first.sheet_row]) + [i],
                }
            )
            continue
        by_key[key] = len(rows)
        rows.append(
            InvoiceRow(
                sheet_row=i,
                model=model,
                description=description,
                quantity=qty,
                unit=_text(cell(row, "unit")),
                carton_size=_text(cell(row, "carton_size")),
            )
        )
    if not rows:
        raise InvoiceUnreadable("no product row was found under the header")
    log.info("invoice parsed", extra={"rows": len(rows), "dropped_columns": len(dropped)})
    return InvoiceSheet(rows=rows, dropped_columns=len(dropped)), frozenset(forbidden)
