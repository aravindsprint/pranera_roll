"""
Roll Pick Assignment allowance: fabric ±30 Kgs, collar ±150 Pcs, cuff ±300 Pcs,
or 10% of the target when that is less.
Run without a site:  python -m pytest tests/test_pick_tolerance.py
"""
import importlib
import pathlib
import sys
import types

import pytest


class _D(dict):
    __getattr__ = dict.get


class Refused(Exception):
    pass


ITEMS = {"FAB": "FABRIC/KNITS/POLY/MARS", "FAB2": "FABRIC/KNITS/POLY/TIGER",
         "COL": "FABRIC/KNITS/POLY/MARS COLLAR", "CUF": "FABRIC/KNITS/POLY/MARS CUFF Y", "TAG": "TRIMS"}


@pytest.fixture
def rp(monkeypatch):
    prior = []

    def get_all(doctype, filters=None, fields=None, pluck=None, **k):
        if doctype == "Item":
            return [_D(name=n, item_group=ITEMS[n]) for n in filters["name"][1]]
        if doctype == "Batch":
            return [_D(name=b, item=b.split("-")[0]) for b in filters["name"][1]]
        if doctype == "Roll Wise Pick List":
            return ["PL"] if prior else []
        return prior

    def throw(msg, *a, **k):
        raise Refused(msg)

    class Passed(BaseException):   # not caught by the function's own handler
        pass

    frappe = types.ModuleType("frappe")
    utils = types.ModuleType("frappe.utils")
    for n in ("now_datetime", "today", "get_datetime", "nowtime", "cint"):
        setattr(utils, n, lambda *a, **k: None)
    utils.flt = lambda v, p=None: float(v or 0)
    frappe._ = lambda s: s
    frappe._dict = _D
    frappe.whitelist = lambda *a, **k: (a[0] if a and callable(a[0]) else (lambda f: f))
    frappe.get_all, frappe.throw, frappe.utils = get_all, throw, utils
    frappe.has_permission = lambda *a, **k: True
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    monkeypatch.setitem(sys.modules, "frappe.utils", utils)
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[1]))
    sys.modules.pop("pranera_roll.api.roll_pick", None)
    mod = importlib.import_module("pranera_roll.api.roll_pick")

    def passed(*a, **k):
        raise Passed()
    # First call after the allowance check.
    monkeypatch.setattr(mod, "get_batch_warehouse_overrides", passed)

    def submit(targets, rolls, pick_qty=0, already=()):
        prior[:] = [_D(item_code=i, qty=q, uom=u) for i, q, u in already]
        doc = _D(batch_items=[_D(batch=f"{i}-B", qty=q, stock_uom=u) for i, q, u in targets],
                 pick_qty=pick_qty)
        frappe.get_doc = lambda *a: doc
        try:
            mod.create_roll_picking_entry(
                pick_type="From Batch", source_warehouse="A", target_warehouse="B",
                posting_date="2026-12-26", roll_pick_assignment="RPA",
                rolls=[{"item_code": i, "qty": q, "uom": u} for i, q, u in rolls])
        except Refused:
            return False
        except Passed:
            return True
        raise AssertionError("allowance check not reached")
    mod.submit = submit
    yield mod
    sys.modules.pop("pranera_roll.api.roll_pick", None)


K, P = "Kgs", "Pcs"


@pytest.mark.parametrize("item,uom,target,tol", [("FAB", K, 1000, 30), ("COL", P, 3280, 150), ("CUF", P, 6560, 300)])
def test_limits(rp, item, uom, target, tol):
    t = [(item, target, uom)]
    assert rp.submit(t, [(item, target - tol, uom)])
    assert rp.submit(t, [(item, target + tol, uom)])
    assert not rp.submit(t, [(item, target - tol - 1, uom)])
    assert not rp.submit(t, [(item, target + tol + 1, uom)])


def test_collar_and_cuff_do_not_offset_each_other(rp):
    t = [("COL", 1000, P), ("CUF", 2000, P)]
    assert rp.submit(t, [("COL", 1090, P), ("CUF", 1850, P)])
    # Same Pcs total as the target, but collar is 200 over.
    assert not rp.submit(t, [("COL", 1200, P), ("CUF", 1800, P)])


def test_all_fabric_is_one_total(rp):
    t = [("FAB", 500, K), ("FAB2", 500, K)]
    assert rp.submit(t, [("FAB", 520, K), ("FAB2", 510, K)])
    assert not rp.submit(t, [("FAB", 520, K), ("FAB2", 511, K)])


def test_small_targets_use_ten_percent(rp):
    t = [("FAB", 19.8, K), ("COL", 80, P), ("CUF", 160, P)]
    assert rp.submit(t, [("FAB", 21, K), ("COL", 88, P), ("CUF", 144, P)])
    assert not rp.submit(t, [("FAB", 20, K), ("COL", 89, P), ("CUF", 160, P)])
    assert not rp.submit(t, [("COL", 80, P), ("CUF", 160, P)])   # fabric skipped


def test_earlier_picks_count(rp):
    t = [("FAB", 1000, K)]
    assert rp.submit(t, [("FAB", 400, K)], already=[("FAB", 600, K)])
    assert not rp.submit(t, [("FAB", 1000, K)], already=[("FAB", 600, K)])


def test_no_batch_items_uses_pick_qty(rp):
    assert rp.submit([], [("FAB", 971, K)], pick_qty=1000)
    assert not rp.submit([], [("FAB", 969, K)], pick_qty=1000)


def test_other_pcs_keep_ten_percent(rp):
    assert rp.submit([("TAG", 100, P)], [("TAG", 110, P)])
    assert not rp.submit([("TAG", 100, P)], [("TAG", 111, P)])
