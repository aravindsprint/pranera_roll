"""
Rules of the GSTIN Transfer pages.
Run without a site:  python -m pytest tests/test_gstin_rules.py
Numbers are from invoice PTMH26/00007 and pick list PICK/4334.
"""
import importlib.util
import pathlib

_p = pathlib.Path(__file__).resolve().parents[1] / "pranera_roll" / "gstin_rules.py"
_s = importlib.util.spec_from_file_location("gstin_rules", _p)
rules = importlib.util.module_from_spec(_s)
_s.loader.exec_module(rules)

TN, MH, GJ = "33AAECP8397C1ZA", "27AAECP8397C1Z3", "24AAECP8397C1Z9"
PM = "33ABDFP6028P1ZW"  # Pranera Marketing: another PAN


def inv(item, batch, qty):
    return {"item_code": item, "batch_no": batch, "stock_qty": qty, "stock_uom": "Kgs"}


def rec(item, batch, qty, docstatus=1):
    return {"item_code": item, "batch_no": batch, "stock_qty": qty, "docstatus": docstatus}


def status(lines, rows):
    extra = rules.apply_receipts(lines, rows)
    return rules.transfer_status(lines, rows), extra


def test_own_transfer_is_same_pan_other_gstin():
    assert rules.is_own_transfer(TN, MH)
    assert not rules.is_own_transfer(TN, TN)
    assert not rules.is_own_transfer(PM, MH)
    assert not rules.is_own_transfer(TN, None)


def test_series():
    opts = ["", "PREC26/.#", "IRECSM26/.#", "IRECTM25/.#", "IRECTM26/.#"]
    p = rules.receipt_series_prefix(TN, MH)
    assert p == "IRECTM"  # IRECSM is Surat -> Maharashtra
    assert rules.choose_series(opts, p, 2026, 12) == "IRECTM26/.#"
    assert rules.choose_series(opts, p, 2027, 3) == "IRECTM26/.#"  # still FY 2026-27
    assert rules.choose_series(opts, p, 2027, 4) is None
    assert rules.sales_series_prefix(TN, MH) == "PTMH"


def test_status():
    def lines():
        return rules.build_lines([inv("A", "b1", 250.7), inv("A", "b2", 111.55)])
    assert status(lines(), [])[0] == rules.PENDING
    assert status(lines(), [rec("A", "b1", 250.7)])[0] == rules.PARTIAL
    assert status(lines(), [rec("A", "b1", 250.7), rec("A", "b2", 111.55, 0)])[0] == rules.DRAFT
    assert status(lines(), [rec("A", "b1", 250.7), rec("A", "b2", 111.55)])[0] == rules.RECEIVED


def test_same_batch_on_two_rows_is_one_line():
    assert [l["qty"] for l in rules.build_lines([inv("A", "b1", 10), inv("A", "b1", 5)])] == [15]


def test_credit_note_reduces_what_is_awaited():
    lines = rules.build_lines([inv("A", "b1", 10)], [inv("A", "b1", -4)])
    assert status(lines, [rec("A", "b1", 6)])[0] == rules.RECEIVED


def test_receipt_without_batch_fills_open_lines_and_reports_excess():
    lines = rules.build_lines([inv("A", "b1", 10), inv("A", "b2", 5)])
    st, extra = status(lines, [rec("A", "", 17)])
    assert st == rules.RECEIVED
    assert extra == [{"item_code": "A", "batch": "", "qty": 2.0}]


def test_receipt_qty():
    # all 15 rolls arrived: 354.8 on the rolls, 355.0 billed -> 355.0
    assert rules.receipt_qty(355.0, 354.8, 354.8, True) == 355.0
    # rolls heavier than billed never exceed what is open
    assert rules.receipt_qty(111.55, 112.9, 112.9, True) == 111.55
    # one roll short: only what arrived
    assert rules.receipt_qty(355.0, 354.8, 330.4, False) == 330.4
    # roll list covers only part of the batch: don't assume the rest arrived
    assert rules.receipt_qty(250.0, 200.0, 200.0, True) == 200.0


def test_stickers():
    assert rules.parse_sticker("SKF11355WOC/WHITE/68OW/W.AM#25PTIN1448/PSS/12998-F-WOC#12998#213908") == (
        "213908", "25PTIN1448/PSS/12998-F-WOC", "SKF11355WOC/WHITE/68OW/W.AM")
    assert rules.parse_sticker(" 213908 ") == ("213908", None, None)
    assert rules.parse_sticker("ITEM#BATCH")[0] == ""
