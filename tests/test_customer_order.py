"""
Customer Orders (api/customer_order.py) and selling against one, with a stand-in
for Frappe.  python -m pytest tests/test_customer_order.py
"""
import importlib
import sys
import types

import pytest
from test_customer_sale import B1, B2, D, ITEM, MH, WH, Doc, Stop, app, row, sale  # noqa: F401

SERIES = "\nSOJV/26/.#\nPTSOL/26/.#\nSURATSO/26/.#\nSP26/.####"
ITEM2 = "SKF11355WOC/BLACK"


@pytest.fixture
def orders(sale):   # noqa: F811
    f = sale.f
    co = importlib.import_module("pranera_roll.api.customer_order")
    sale.co, sale.defaults, sale.options = co, {"pranera_roll_order_series_27": "PTSOL/26/.#"}, SERIES
    f.utils.getdate = co.getdate = lambda d=None: __import__("datetime").date.fromisoformat(str(d)[:10])
    sale.no_field = set()

    def meta(dt):
        opts = {"naming_series": sale.options, "packing_type": "With Packing\nWithout Packing"}
        return D(has_field=lambda x: x not in sale.no_field, get_field=lambda x: D(reqd=1, options=opts.get(x, "")))
    f.get_meta = meta
    f.only_for = lambda r: r in f.roles or f.throw("only for " + r)
    f.db.get_default = sale.defaults.get
    f.db.set_default = sale.defaults.__setitem__
    sale.cs._sellers = lambda: [MH]
    make = f.new_doc

    def new_doc(dt):
        doc = make(dt)
        doc.doctype = dt
        old = doc.insert
        doc.__dict__["insert"] = lambda: (old(), doc.update(name="PTSOL/26/316") if dt == "Sales Order" else None)
        return doc
    f.new_doc = new_doc

    def order(items=((ITEM, 40, 389),), **k):
        args = dict(delivery_date="2026-12-31", crm_deal="CRM-DEAL-1", payment_terms="Standard",
                    delivery_terms="Ex MILL", delivery_to="Solapur", packing_type="Without Packing")
        args.update(k)
        return co.create_order(MH, WH, "KAMUN GARMENT", args.pop("address", "in"),
                               [dict(item_code=i, qty=q, rate=r) for i, q, r in items], **args)
    sale.order = order

    # an existing order to sell against
    sale.so = Doc(name="PTSOL/26/300", customer="KAMUN GARMENT", company_gstin=MH, docstatus=1, status="To Deliver and Bill",
                  selling_price_list="Order Price List", payment_terms_template="30 days",
                  sales_team=[D(sales_person="From order", allocated_percentage=100)])
    sale.so_lines = [D(name="L1", item_code=ITEM, pending=60.0, rate=389.0)]
    get = f.get_doc
    f.get_doc = lambda dt, n=None: sale.so if dt == "Sales Order" else get(dt, n)
    co._lines = lambda names: {names[0]: sale.so_lines}
    return sale


def test_new_order(orders):
    r = orders.order()
    d = orders.doc
    assert r["name"] == "PTSOL/26/316" and d.doctype == "Sales Order"
    assert (d.naming_series, d.company_address, d.custom_crm_deal) == ("PTSOL/26/.#", "Solapur", "CRM-DEAL-1")
    assert d.taxes_and_charges == "IN STATE MH - PSS" and d.set_warehouse == WH
    line = d["items"][0]
    assert (line.item_code, line.qty, line.rate, line.warehouse) == (ITEM, 40.0, 389.0, WH)
    assert [t.sales_person for t in d.sales_team] == ["Rahul", "Asha"]
    assert d.custom_pick_from is None
    orders.order(address="out")
    assert orders.doc.taxes_and_charges == "OUT STATE MH - PSS"


@pytest.mark.parametrize("change, message", [
    (dict(crm_deal=None), "CRM Deal"),
    (dict(packing_type="With Packing", transporter_name=" "), "transporter"),
    (dict(delivery_date="2026-12-30"), "in the past"),
    (dict(delivery_date=None), "in the past"),
    (dict(items=()), "Add an item"),
    (dict(items=((ITEM, 40, 0),)), "quantity and rate"),
    (dict(items=((ITEM, 0, 389),)), "quantity and rate"),
    (dict(items=((ITEM, 1, 1), (ITEM, 2, 1))), "twice"),
    (dict(address="someone else's"), "address of"),
])
def test_order_refused(orders, change, message):
    with pytest.raises(Stop, match=message):
        orders.order(**change)


def test_no_deal_field_no_deal_needed(orders):
    orders.no_field = {"custom_crm_deal"}
    assert orders.order(crm_deal=None)["name"]


def test_order_needs_a_series(orders):
    orders.defaults.clear()
    with pytest.raises(Stop, match="No number series"):
        orders.order()
    orders.defaults["pranera_roll_order_series_27"] = "GONE/26/.#"
    with pytest.raises(Stop, match="GONE"):
        orders.order()


def test_set_series(orders):
    co, f = orders.co, orders.f
    with pytest.raises(Stop, match="only for System Manager"):
        co.set_series(MH, "PTSOL/26/.#")
    f.roles = ["System Manager"]
    assert co.set_series(MH, "SP26/.####") == {"series": "SP26/.####", "series_error": ""}
    for series, message in (("SOJV/26/.#", "for Tamil Nadu"), ("SURATSO/26/.#", "for Gujarat"), ("SOMH/26/.#", "is not a")):
        with pytest.raises(Stop, match=message):
            co.set_series(MH, series)
    assert orders.defaults["pranera_roll_order_series_27"] == "SP26/.####"


def test_add_series(orders):
    co, f = orders.co, orders.f
    f.roles = ["System Manager"]
    saved = D()

    def update():
        orders.options = ("\n" if saved.user_must_always_select else "") + saved.naming_series_options
    saved.update_series = update
    get = f.get_doc
    f.get_doc = lambda dt, n=None: saved if dt == "Document Naming Settings" else get(dt, n)
    for bad in ("somh/26/.#", "SOMH/25/.#", "SOMH/26/", "SOMH", ""):
        with pytest.raises(Stop, match="Write the series"):
            co.set_series(MH, bad, add=1)
    with pytest.raises(Stop, match="for Tamil Nadu"):
        co.set_series(MH, "SOJV/X/26/.#", add=1)
    assert co.set_series(MH, "SOMH/26/.#", add=1)["series"] == "SOMH/26/.#"
    assert orders.options == SERIES + "\nSOMH/26/.#"   # the others and the empty first line stay


def test_series_moves_to_the_new_year(orders):
    r = sys.modules["pranera_roll.gstin_rules"]
    assert r.series_of_year("PTSOL/26/.#", ["PTSOL/26/.#"], 2027, 3) == "PTSOL/26/.#"
    assert r.series_of_year("PTSOL/26/.#", ["PTSOL/26/.#", "PTSOL/27/.#"], 2027, 4) == "PTSOL/27/.#"
    assert r.series_of_year("PTSOL/26/.#", ["PTSOL/26/.#"], 2027, 4) is None
    assert r.series_of_year("SP26/.####", ["SP27/.####"], 2027, 4) == "SP27/.####"


# ── Selling against an order ──────────────────────────────────────────────

def test_invoice_against_order(orders):
    orders.make(sales_order="PTSOL/26/300")
    line = orders.doc["items"][0]
    assert (line.sales_order, line.so_detail, line.rate) == ("PTSOL/26/300", "L1", 389.0)
    assert orders.doc.selling_price_list == "Order Price List" and orders.doc.payment_terms_template == "30 days"
    assert [t.sales_person for t in orders.doc.sales_team] == ["From order"]
    orders.make(sales_order="PTSOL/26/300", rates={f"{ITEM}|{B1}": 380})
    assert orders.doc["items"][0].rate == 380.0


def test_walk_in_has_no_order(orders):
    orders.make()
    line = orders.doc["items"][0]
    assert line.sales_order is None and line.so_detail is None
    assert [t.sales_person for t in orders.doc.sales_team] == ["Rahul", "Asha"]


@pytest.mark.parametrize("change, message", [
    (dict(customer="SOMEONE"), "is an order of SOMEONE"),
    (dict(company_gstin="33AAECP8397C1ZA"), "is not a Maharashtra order"),
    (dict(docstatus=0), "is not submitted"),
    (dict(status="Closed"), "is Closed"),
    (dict(status="On Hold"), "is On Hold"),
])
def test_wrong_order(orders, change, message):
    orders.so.update(change)
    with pytest.raises(Stop, match=message):
        orders.make(sales_order="PTSOL/26/300")
    assert orders.lists == []


def test_item_not_on_the_order(orders):
    orders.so_lines[0].item_code = ITEM2
    with pytest.raises(Stop, match="Not on order"):
        orders.make(sales_order="PTSOL/26/300")
    assert orders.lists == []


def test_allot(orders):
    r = sys.modules["pranera_roll.gstin_rules"]
    order = [dict(name="a", item_code="X", pending=0, rate=5), dict(name="b", item_code="X", pending=30, rate=6),
             dict(name="c", item_code="X", pending=100, rate=7)]
    lines = [dict(item_code="X", qty=50), dict(item_code="X", qty=30), dict(item_code="X", qty=60),
             dict(item_code="X", qty=9, rate=1), dict(item_code="Z", qty=1)]
    assert r.allot_to_order(lines, order) == ["Z"]
    assert [x.get("so_detail") for x in lines] == ["c", "b", "c", "c", None]
    assert [x.get("rate") for x in lines] == [7, 6, 7, 1, None]
    assert r.order_pending(50, 20, 24.5) == 5.5 and r.order_pending(50, 52.6, 0) == 0


# ── Submitting ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("transitions, ok", [
    ([dict(action="Submit", next_state="Submitted")], True),
    ([dict(action="Send for T&A", next_state="Awaiting for T&A")], False),
    ([], False),
])
def test_submit_goes_through_the_workflow(orders, transitions, ok):
    done = []
    wf = types.ModuleType("frappe.model.workflow")
    wf.get_workflow_name = lambda dt: "Sales Order Workflow"
    wf.get_workflow = lambda dt: D(states=[D(state="Submitted", doc_status="1"), D(state="Awaiting for T&A", doc_status="0")])
    wf.get_transitions = lambda doc: transitions
    wf.apply_workflow = lambda doc, action: done.append(action)
    sys.modules["frappe.model"], sys.modules["frappe.model.workflow"] = types.ModuleType("frappe.model"), wf
    orders.f.db.get_value = lambda *a, **k: D(docstatus=1, status="To Deliver and Bill")
    orders.so.docstatus = 0
    if ok:
        assert orders.co.submit_order("PTSOL/26/300")["docstatus"] == 1
        assert done == ["Submit"]
    else:
        with pytest.raises(Stop, match="can't submit"):
            orders.co.submit_order("PTSOL/26/300")
        assert done == []


def test_role_needed(orders):
    orders.f.roles = ["GSTIN Transfer Receiver"]
    for call in (orders.co.get_options, lambda: orders.co.list_orders(MH), orders.order,
                 lambda: orders.co.submit_order("PTSOL/26/300")):
        with pytest.raises(Stop, match="You need the role"):
            call()
