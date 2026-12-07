"""The invoice parser (phase 3, P3-02). A synthetic invoice: invented supplier, models and
numbers. The real one stays in the store repo."""

from __future__ import annotations

import io
from decimal import Decimal
from typing import Any

import pytest
from openpyxl import Workbook

from autolist.core.models import InvoiceColumns, InvoiceConfig
from autolist.intake.invoice_parser import InvoiceUnreadable, is_spreadsheet, parse_invoice

CONFIG = InvoiceConfig(
    columns=InvoiceColumns(
        model=["Item No."],
        description=["Description"],
        quantity=["Qty"],
        unit=["Unit"],
        carton_size=["carton size"],
    ),
    cost_columns=["FOB Port", "Amount"],
    header_search_rows=30,
    max_rows=30,
    convert_timeout_s=60,
)

SUPPLIER = [
    ["Example Supplier Co., Ltd", None, None],
    ["Room 1, Example Road, Example City", None, None],
    ["Tel: 000-0000-0000", None, None],
    ["Bank: Example Bank, Account 123456789012, SWIFT EXAMPXX", None, None],
    [None, None, None],
]
HEADER = [
    "Image", "Item No.", "Description", "Qty", "Unit", "FOB Port", "Amount",
    "G.W.", "carton size",
]  # fmt: skip
ROWS = [
    [None, "Q9001", "Chair in Black", 20, "pcs", 31.75, 635.0, 410.5, "89x35x64=0.199"],
    [None, "Q9001", "Chair in Brown", 15, "pcs", 31.75, 476.25, 307.5, "89x35x64=0.199"],
    [None, None, None, None, None, None, None, "kgs", None],
    [None, "Q9002", "Desk, model Q9002\n120x60", 20.0, "pcs", 88.4, 1768.0, 1.2, None],
    [None, "Q9002", "Desk,  model Q9002 120x60", 30, "pcs", 88.4, 2652.0, 2.1, None],
    [None, None, None, 85, None, None, 5531.25, 721.3, None],  # totals
]
# every value of a dropped column: none may appear anywhere in the parsed sheet
DROPPED = [
    "31.75", "635", "476.25", "88.4", "1768", "2652", "5531.25", "410.5",
    "Example Bank", "123456789012", "SWIFT", "Example Road", "000-0000-0000", "Example Supplier",
]  # fmt: skip


def _xlsx(grid: list[list[Any]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for row in grid:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse(grid: list[list[Any]] | None = None, name: str = "invoice.xlsx") -> Any:
    return parse_invoice(_xlsx(grid or [*SUPPLIER, HEADER, *ROWS]), name, CONFIG)


def test_whitelisted_cells_only_and_nothing_else_leaves_the_parser() -> None:
    sheet, _ = _parse()
    dump = sheet.model_dump_json()
    for value in DROPPED:
        assert value not in dump, value
    assert sheet.dropped_columns == 4  # Image, FOB Port, Amount, G.W.


def test_rows_header_below_the_supplier_block_totals_skipped() -> None:
    sheet, _ = _parse()
    got = [(r.sheet_row, r.model, r.description, r.quantity, r.unit) for r in sheet.rows]
    assert got == [
        (7, "Q9001", "Chair in Black", Decimal(20), "pcs"),
        (8, "Q9001", "Chair in Brown", Decimal(15), "pcs"),  # another description: its own row
        (10, "Q9002", "Desk, model Q9002\n120x60", Decimal(50), "pcs"),
    ]
    assert sheet.rows[0].carton_size == "89x35x64=0.199"


def test_rows_with_the_same_model_and_description_are_merged() -> None:
    """DEV 07.12.2026: two products with one model would be blocked by the duplicate check."""
    sheet, _ = _parse()
    desk = sheet.rows[2]
    assert desk.merged_rows == [10, 11]
    assert desk.quantity == Decimal(50)
    assert sheet.rows[0].merged_rows == []


def test_cost_numbers_are_returned_apart_for_the_fact_check() -> None:
    _, forbidden = _parse()
    assert {Decimal("31.75"), Decimal("635"), Decimal("88.4"), Decimal("5531.25")} <= forbidden
    assert Decimal("410.5") not in forbidden  # a weight, not a cost column


def test_no_header_is_unreadable() -> None:
    with pytest.raises(InvoiceUnreadable, match="no header"):
        _parse([*SUPPLIER, *ROWS])


def test_header_too_far_down_is_unreadable() -> None:
    far = [*([[None]] * 40), HEADER, *ROWS]
    with pytest.raises(InvoiceUnreadable, match="no header"):
        _parse(far)


def test_no_product_row_is_unreadable() -> None:
    with pytest.raises(InvoiceUnreadable, match="no product row"):
        _parse([*SUPPLIER, HEADER])


def test_csv_with_bom_and_semicolons() -> None:
    text = "Item No.;Description;Qty;FOB Port\nQ9003;Lamp;4;12.5\n"
    sheet, forbidden = parse_invoice(("﻿" + text).encode("utf-8"), "list.CSV", CONFIG)
    assert [(r.model, r.description, r.quantity) for r in sheet.rows] == [
        ("Q9003", "Lamp", Decimal(4))
    ]
    assert Decimal("12.5") in forbidden
    assert "12.5" not in sheet.model_dump_json()


def test_xls_needs_the_converter() -> None:
    with pytest.raises(InvoiceUnreadable, match="xls"):
        parse_invoice(b"\xd0\xcf\x11\xe0", "invoice.xls", CONFIG)
    xlsx = _xlsx([HEADER, ROWS[0]])
    sheet, _ = parse_invoice(b"old", "invoice.xls", CONFIG, to_xlsx=lambda _: xlsx)
    assert sheet.rows[0].model == "Q9001"


def test_a_broken_file_is_unreadable() -> None:
    with pytest.raises(InvoiceUnreadable, match="could not be opened"):
        parse_invoice(b"not a zip", "invoice.xlsx", CONFIG)


@pytest.mark.parametrize(
    ("name", "yes"),
    [("a.xlsx", True), ("A.XLS", True), ("b.csv", True), ("c.pdf", False), ("d.jpg", False)],
)
def test_is_spreadsheet(name: str, yes: bool) -> None:
    assert is_spreadsheet(name) is yes


def test_an_unknown_quantity_is_none_also_after_a_merge() -> None:
    grid = [HEADER, [None, "Q9004", "Box", None, "pcs", 1, 1, 1, None],
            [None, "Q9004", "Box", 3, "pcs", 1, 3, 1, None]]  # fmt: skip
    sheet, _ = _parse(grid)
    assert sheet.rows[0].quantity is None  # never guessed
    assert sheet.rows[0].merged_rows == [2, 3]


def test_quantities_are_plain_numbers() -> None:
    """A real invoice gave 20.0 and 60.0: shown as 20 and 60, never 2E+1."""
    sheet, _ = _parse([HEADER, [None, "Q9005", "Shelf", 60.0, "pcs", 1, 1, 1, None]])
    assert str(sheet.rows[0].quantity) == "60"
