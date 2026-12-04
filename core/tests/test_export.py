"""Export templates, row building and writers (§18). Synthetic data only."""

from __future__ import annotations

import csv
import io
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "fixtures"))
import synthetic_master as sm

from po_core.export import (
    ExportFailed,
    ExportLine,
    ExportRecord,
    build_table,
    load_template,
    render,
    template_problems,
)
from po_core.masterdata import read_master
from po_core.uom.convert import Converter


@pytest.fixture(scope="module")
def master(tmp_path_factory):
    return read_master(sm.write_workbook(tmp_path_factory.mktemp("m") / "m.xlsx")).master


def rec(lines, **kw) -> ExportRecord:
    base = dict(document_id=7, source_filename="po.pdf", customer_code="TESTCO", profile_version=1,
                approval_status="approved", approver="rev", approved_at="2026-12-03T10:00:00+08:00",
                header={"poNumber": "000123", "poDate": "2026-11-30", "delivery": "2026-12-20",
                        "currency": "USD"},
                delivery_type="requiredBy")
    base.update(kw)
    return ExportRecord(lines=lines, **base)


def line(n, qty, uom, sku="2038-BLUE-M", code="2038", **values):
    return ExportLine(line_no=n, key=f"r{n}", sku_key=sku, ordered_quantity=Decimal(qty), ordered_uom=uom,
                      values={"productCode": code, **values})


def tpl(fmt="csv", qty_policy=None, **kw):
    t = {"name": "erp", "format": fmt, "columns": [
        {"type": "field", "heading": "PO", "source": "poNumber"},
        {"type": "field", "heading": "PO date", "source": "poDate", "dateFormat": "DD/MM/YYYY"},
        {"type": "field", "heading": "SKU", "source": "skuKey"},
        {"type": "quantity", "heading": "Qty", "uomHeading": "UOM",
         "policy": qty_policy or {"kind": "base"}},
    ]}
    t.update(kw)
    return load_template(t)


def table(t, records, master, **kw):
    return build_table(t, records, lambda r: Converter(master, r.customer_code, None), **kw)


def test_base_policy_converts_with_exact_arithmetic(master):
    t = table(tpl(), [rec([line(1, "50", "CTN"), line(2, "3", "BOX100")])], master)
    assert t.headings == ["PO", "PO date", "SKU", "Qty", "UOM"]
    assert t.rows == [["000123", date(2026, 11, 30), "2038-BLUE-M", Decimal(50000), "PCS"],
                      ["000123", date(2026, 11, 30), "2038-BLUE-M", Decimal(300), "PCS"]]


def test_non_whole_conversion_fails_the_whole_export_naming_the_line(master):
    t = tpl(qty_policy={"kind": "fixed", "uom": "CTN"})
    with pytest.raises(ExportFailed) as e:
        table(t, [rec([line(1, "50", "CTN"), line(2, "7", "BOX100")])], master)
    (p,) = e.value.problems
    assert (p.document_id, p.line_no, p.column, p.code) == (7, 2, "Qty", "NON_WHOLE_CONVERSION")
    # the rounding policy decides, never the writer
    up = tpl(qty_policy={"kind": "fixed", "uom": "CTN", "rounding": "roundUp"})
    assert table(up, [rec([line(2, "7", "BOX100")])], master).rows[0][3:] == [Decimal(1), "CTN"]
    frac = tpl(qty_policy={"kind": "fixed", "uom": "CTN", "rounding": "allowFractional"}, columns=[
        {"type": "quantity", "heading": "Qty", "uomHeading": "UOM", "decimalPlaces": 1,
         "policy": {"kind": "fixed", "uom": "CTN", "rounding": "allowFractional"}}])
    assert table(frac, [rec([line(2, "7", "BOX100")])], master).rows == [[Decimal("0.7"), "CTN"]]
    with pytest.raises(ExportFailed, match="decimal place"):
        table(tpl(qty_policy={"kind": "fixed", "uom": "CTN", "rounding": "allowFractional"}),
              [rec([line(2, "7", "BOX100")])], master)


def test_mixed_pack_levels_need_split_rows(master):
    pol = {"kind": "largestWhole", "allowMixed": True}
    assert template_problems({"name": "x", "format": "csv", "columns": [
        {"type": "quantity", "heading": "Q", "uomHeading": "U", "policy": pol}]})[0]["message"].endswith(
        "set mixedQuantities to splitRows")
    t = tpl(qty_policy=pol, mixedQuantities="splitRows")
    rows = table(t, [rec([line(1, "53", "BOX100")])], master).rows
    assert [r[3:] for r in rows] == [[Decimal(5), "CTN"], [Decimal(3), "BOX100"]]


def test_as_ordered_needs_no_master_and_missing_master_is_a_problem(master):
    t = tpl(qty_policy={"kind": "asOrdered"})
    r = rec([line(1, "12", "CTN")])
    assert build_table(t, [r], lambda _: None).rows[0][3:] == [Decimal(12), "CTN"]
    with pytest.raises(ExportFailed) as e:
        build_table(tpl(), [r], lambda _: None)
    assert e.value.problems[0].code == "EXPORT_NO_MASTER_DATA"


def test_template_validation_problems():
    assert template_problems({"name": "x", "format": "pdf", "columns": []})
    probs = template_problems({"name": "x", "format": "csv", "columns": [
        {"type": "field", "heading": "A", "source": "eval('x')"}]})
    assert probs and probs[0]["path"].startswith("/columns/0")
    assert "duplicate" in template_problems({"name": "x", "format": "csv", "columns": [
        {"type": "field", "heading": "A", "source": "poNumber"},
        {"type": "quantity", "heading": "Q", "uomHeading": "A", "policy": {"kind": "base"}}]})[0]["message"]
    assert "fixed" in template_problems({"name": "x", "format": "csv", "columns": [
        {"type": "quantity", "heading": "Q", "uomHeading": "U", "policy": {"kind": "fixed"}}]})[0]["message"]
    assert template_problems({"name": "x", "format": "csv", "columns": [
        {"type": "field", "heading": "A", "source": "poDate", "dateFormat": "%Y%m%d"}]})
    assert template_problems(tpl().model_dump(by_alias=True, mode="json")) == []


EVIL = "=HYPERLINK(\"http://x\",\"y\")"


def test_csv_keeps_codes_neutralises_formulas_and_has_bom(master):
    t = tpl()
    r = rec([line(1, "50", "CTN", sku=EVIL)])
    data = render(t, table(t, [r], master))
    assert data.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    assert rows == [["PO", "PO date", "SKU", "Qty", "UOM"], ["000123", "30/11/2026", "'" + EVIL, "50000", "PCS"]]


def test_xlsx_text_codes_real_dates_numbers_and_no_formulas(master):
    from openpyxl import load_workbook

    t = tpl("xlsx")
    data = render(t, table(t, [rec([line(1, "50", "CTN", sku=EVIL)])], master))
    ws = load_workbook(io.BytesIO(data)).active
    assert ws.title == "Orders" and ws.freeze_panes == "A2"
    po, d, sku, q, u = (ws.cell(row=2, column=j) for j in range(1, 6))
    assert (po.value, po.data_type) == ("000123", "s")
    assert d.is_date and d.value.date() == date(2026, 11, 30) and d.number_format == "dd/mm/yyyy"
    assert (sku.value, sku.data_type) == (EVIL, "s")  # literal text, not a formula
    assert (q.value, q.data_type, q.number_format) == (50000, "n", "0")
    assert u.value == "PCS"


def test_watermark_on_every_row_and_sheet(master):
    t = tpl("xlsx")
    tab = table(t, [rec([line(1, "50", "CTN"), line(2, "1", "CTN")], approval_status="pending_review")], master,
                watermark="TEST EXPORT - NOT APPROVED")
    assert tab.headings[0] == "WATERMARK" and all(r[0] == "TEST EXPORT - NOT APPROVED" for r in tab.rows)
    from openpyxl import load_workbook

    assert load_workbook(io.BytesIO(render(t, tab))).active.title == "TEST - NOT APPROVED"
    j = json.loads(render(tpl("json"), tab))
    assert j["watermark"] == "TEST EXPORT - NOT APPROVED"


def test_json_keeps_decimals_exact_and_other_sources(master):
    t = load_template({"name": "j", "format": "json", "columns": [
        {"type": "field", "heading": "doc", "source": "documentId"},
        {"type": "field", "heading": "price", "source": "unitPrice", "decimalPlaces": 4},
        {"type": "field", "heading": "delivery", "source": "delivery"},
        {"type": "field", "heading": "term", "source": "deliveryTerm"},
        {"type": "constant", "heading": "plant", "value": "P01"},
        {"type": "quantity", "heading": "q", "uomHeading": "u", "decimalPlaces": 2, "policy": {"kind": "asOrdered"}},
    ]})
    r1 = rec([line(1, "0.1", "CTN", unitPrice="1.23")])
    r2 = rec([line(1, "2", "CTN")], document_id=8, header={"poNumber": "1"}, delivery_term="ASAP")
    j = json.loads(render(t, table(t, [r1, r2], master)))
    assert j["rows"] == [
        {"doc": 7, "price": "1.2300", "delivery": "2026-12-20", "term": None, "plant": "P01", "q": "0.10", "u": "CTN"},
        {"doc": 8, "price": None, "delivery": None, "term": "ASAP", "plant": "P01", "q": "2.00", "u": "CTN"}]
    with pytest.raises(ExportFailed, match="decimal place"):
        table(t, [rec([line(1, "1", "CTN", unitPrice="1.23456")])], master)
