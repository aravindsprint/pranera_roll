"""
Which batch a QI roll is recorded against when its lot was repacked in parts.
Run without a site:  python -m pytest tests/test_qi_roll_batch.py

Uses the real entries behind roll 207840 (REPCC/5630, RPA-2930).
"""

import importlib
import pathlib
import sys
import types

import pytest

LOT = "26PTIN1689/PSS/11501-C1-DR"
GOOD, OTHER, REJECTED = LOT + "-1", LOT + "-2", LOT + "-FM"
W1675, W16, W155 = "SKF11771/TRUE NAVY/16.75X3.5", "SKF11771/TRUE NAVY/16X3.5", "SKF11358/TRUE NAVY/15.5X3.5"

# repack -> [(item, batch, is_output)], newest first
REPACKS = {
    "RP/26/06994": [(W1675, LOT, 0), (W16, REJECTED, 1)],
    "RP/26/06982": [(W1675, LOT, 0), (W16, GOOD, 1), (W1675, LOT, 0), (W155, OTHER, 1)],
}
BATCH_ITEM = {LOT: W1675, GOOD: W16, REJECTED: W16, OTHER: W155}


class _D(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


class Refused(Exception):
    pass


@pytest.fixture
def po(monkeypatch):
    qi = {"207840": 0, "207844": 1}  # roll -> all pcs rejected

    def sql(query, params=None, as_dict=False):
        q = " ".join(query.split())
        if "`tabCC Roll Details`" in q:
            r = params["roll_no"]
            return [_D(qi_report="REPCC/5630", qi_doctype="QI CC Report Details", item_code=W1675,
                       batch=LOT, roll_weight=9.5, pcs_qty=280, all_rejected=qi[r], stock_uom="Pcs")]
        if "SELECT DISTINCT se.name" in q:
            return [_D(name=n) for n, rows in REPACKS.items()
                    if any(b == params["b"] and not out for _i, b, out in rows)]
        if "UNION" in q:
            return [(n, i) for n, rows in REPACKS.items() for i, b, _o in rows if b in params["b"]]
        if "sbb.item_code IN" in q:
            return []
        rows = REPACKS[params["se"]]
        if "!= '' FROM" in q:
            return rows
        if "d.t_warehouse" in q:
            return [_D(item_code=i, batch_no=b) for i, b, out in rows if out]
        return [(b, None) for _i, b, out in rows if not out]

    def throw(msg, *a, **k):
        raise Refused(msg)

    frappe = types.ModuleType("frappe")
    frappe._ = lambda m: m
    frappe.whitelist = lambda *a, **k: (lambda f: f)
    frappe.throw = throw
    frappe.local = types.SimpleNamespace()
    frappe.ValidationError = Exception
    frappe.db = types.SimpleNamespace(sql=sql, get_value=lambda dt, name, f: BATCH_ITEM.get(name))
    utils = types.ModuleType("frappe.utils")
    utils.__getattr__ = lambda name: (lambda v=None, *a: float(v or 0))
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    monkeypatch.setitem(sys.modules, "frappe.utils", utils)
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).resolve().parents[1]))
    for name in [m for m in sys.modules if m.startswith("pranera_roll")]:
        monkeypatch.delitem(sys.modules, name)
    return importlib.import_module("pranera_roll.api.pick_order")


def test_good_roll_goes_to_the_planned_batch(po):
    row = po._get_qi_roll("207840", None, {GOOD})
    assert (row.batch, row.item_code, row.total_qty) == (GOOD, W16, 280)


def test_sticker_with_the_qi_batch_does_the_same(po):
    assert po._get_qi_roll("207840", LOT, {GOOD}).batch == GOOD


def test_fully_rejected_roll_is_not_moved_to_the_good_batch(po):
    assert po._get_qi_roll("207844", None, {GOOD}).batch == REJECTED


def test_sticker_naming_the_rejected_batch_is_not_moved_to_the_good_one(po):
    with pytest.raises(Refused):  # unchanged by this fix
        po._get_qi_roll("207840", REJECTED, {GOOD})


def test_unrelated_plan_still_mismatches(po):
    assert po._get_qi_roll("207840", None, {"SOME/OTHER"}).batch == REJECTED


def test_two_planned_batches_ask_the_worker(po, monkeypatch):
    monkeypatch.setitem(REPACKS, "RP/OLD", [(W1675, LOT, 0), (W16, LOT + "-X", 1)])
    with pytest.raises(po.BatchChoiceRequired):
        po._get_qi_roll("207840", None, {GOOD, LOT + "-X"})
