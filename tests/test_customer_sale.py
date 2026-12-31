"""
Sell to Customer (api/customer_sale.py) with a stand-in for Frappe.
Run without a site:  python -m pytest tests/test_customer_sale.py
"""
import importlib
import pathlib
import sys
import types

import pytest

ROOT = str(pathlib.Path(__file__).resolve().parents[1])
MH, WH = "27AAECP8397C1Z3", "SOLAPUR READY FOR DISPATCH - PSS"
ITEM, B1, B2, OLD = "SKF11355WOC/WHITE", "26PT1/A-WOC", "26PT1/B-WOC", "25PT9/Z-WOC"


class D(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__

    def update(self, *a, **k):
        super().update(*a, **k)
        return self


class Stop(Exception):
    pass


def flt(v, p=None):
    v = float(v or 0)
    return round(v, p) if p is not None else v


@pytest.fixture
def app(monkeypatch):
    def throw(msg, exc=None, **k):
        raise Stop(msg)

    f = types.ModuleType("frappe")
    f._dict, f._, f.throw = D, (lambda s: s), throw
    f.PermissionError = PermissionError
    f.whitelist = lambda *a, **k: (lambda fn: fn)
    f.parse_json = lambda x: x
    f.has_permission = lambda *a, **k: True
    f.roles = ["Roll App Customer Sales"]
    f.get_roles = lambda u=None: f.roles
    f.session = D(user="x")
    f.messages = []
    f.msgprint = lambda m, **k: f.messages.append(m)
    u = types.ModuleType("frappe.utils")
    u.cint, u.flt = (lambda v: int(float(v or 0))), flt
    u.getdate, u.nowdate = (lambda d=None: d), (lambda: "2026-12-31")
    f.utils = u
    pick = types.ModuleType("pranera_roll.api.pick_order")
    pick._repack_related_batches = lambda b: {b, OLD} if b == "25PT9/Z" else {b}
    out = types.ModuleType("pranera_roll.api.outward_request")
    out._batch_balances = lambda bs, from_building=None: [
        D(batch=b, warehouse=WH, qty=q) for b, q in f.stock.items() if b in bs]
    for name in [m for m in sys.modules if m.split(".")[0] in ("frappe", "pranera_roll")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.syspath_prepend(ROOT)
    for name, mod in {"frappe": f, "frappe.utils": u}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    cs = importlib.import_module("pranera_roll.api.customer_sale")
    for name, mod in {"pranera_roll.api.pick_order": pick, "pranera_roll.api.outward_request": out}.items():
        monkeypatch.setitem(sys.modules, name, mod)
    f.stock = {B1: 100.0, OLD: 60.0}
    yield types.SimpleNamespace(f=f, cs=cs, gt=cs.gt)
    for name in [m for m in sys.modules if m.split(".")[0] in ("frappe", "pranera_roll")]:
        sys.modules.pop(name, None)


def row(app, roll, batch=B1, dt="Purchase Receipt", name="IRECTM26/169", ds=1, w=25.0):
    return app.gt._as_roll(D(document_type=dt, document_name=name, receipt_docstatus=ds if dt[0] == "P" else None,
                             roll_record="", qi_roll_no=roll, qi_report="QI1", item_code=ITEM, batch=batch,
                             uom="Kgs", roll_weight=w, total_qty=0))


def place(app, rows):
    return app.cs.rules.roll_positions(rows)


def find(app, value, rows):
    return app.cs._find(value, place(app, rows), WH)


def test_received_roll_can_be_sold(app):
    roll, unlisted = find(app, f"{ITEM}#{B1}#1#501", [row(app, "501")])
    assert (roll.roll, roll.qty, unlisted) == ("501", 25.0, False)
    assert find(app, "501", [row(app, "501")])[0].batch == B1


def test_not_sellable(app):
    sold = [row(app, "501"), row(app, "501", dt="Sales Invoice", name="MHGB26/00013")]
    with pytest.raises(Stop, match="already on invoice MHGB26/00013"):
        find(app, "501", sold)
    with pytest.raises(Stop, match="not submitted yet"):
        find(app, "501", [row(app, "501", ds=0)])
    with pytest.raises(Stop, match="no stock of batch"):
        find(app, "601", [row(app, "601", batch=B2)])
    with pytest.raises(Stop, match="more than one batch"):
        find(app, "501", [row(app, "501"), row(app, "501", batch=B2)])


def test_sold_and_received_back(app):
    rows = [row(app, "501"), row(app, "501", dt="Sales Invoice", name="MHPT26/1"), row(app, "501", name="IRECTM26/170")]
    assert find(app, "501", rows)[0].document_name == "IRECTM26/170"


def qi(app, batch):
    app.gt._resolve_roll = lambda v, *a: {"key": "", "roll": v.split("#")[-1], "source": "QI", "qi_report": "Q", "item_code": ITEM,
                                          "batch": batch, "uom": "Kgs", "qty": 20.0, "roll_weight": 20.0, "total_qty": 0}


def test_roll_received_before_lists(app):
    qi(app, OLD)
    roll, unlisted = find(app, f"{ITEM}#{OLD}#1#77", [])
    assert unlisted and roll.batch == OLD and roll.qty == 20.0
    # its batch has a receipt list and this roll is not on it
    with pytest.raises(Stop, match="not on any receipt or roll count"):
        find(app, f"{ITEM}#{OLD}#1#77", [row(app, "78", batch=OLD)])
    # batch never came here
    qi(app, "26PT5/TN")
    with pytest.raises(Stop, match="never received"):
        find(app, f"{ITEM}#26PT5/TN#1#77", [])
    # already sold through the app
    qi(app, OLD)
    with pytest.raises(Stop, match="already on invoice"):
        find(app, f"{ITEM}#{OLD}#1#77", [row(app, "77", batch=OLD, dt="Sales Invoice", name="MHGB26/9")])


def test_old_roll_of_a_repacked_batch(app):
    qi(app, "25PT9/Z")
    app.f.db = D(get_value=lambda *a: "NEW-ITEM")
    roll, unlisted = find(app, f"{ITEM}#25PT9/Z#1#77", [])
    assert unlisted and (roll.batch, roll.item_code) == (OLD, "NEW-ITEM")


# ── the invoice ───────────────────────────────────────────────────────────

class Doc(D):
    def set(self, k, v):
        self[k] = v

    def append(self, k, v):
        self.setdefault(k, []).append(D(v))

    def run_method(self, m):
        pass   # ERPNext's set_missing_values does not fill sales_team

    def insert(self):
        assert self.sales_team, "MandatoryError: sales_team"
        self.name, self.total_taxes_and_charges = "MHGB26/00013", 1
        self.grand_total = sum(i.qty * (i.rate or 0) for i in self["items"])

    def check_permission(self, p):
        pass


@pytest.fixture
def sale(app):
    f, cs, gt = app.f, app.cs, app.gt
    app.rows, app.lists, app.events = [row(app, "501"), row(app, "502")], [], []
    addr = {"in": D(name="in", gst_state_number="27", gstin="27X", gst_category="Registered Regular"),
            "out": D(name="out", gst_state_number="33", gstin="33X", gst_category="Registered Regular"),
            "sez": D(name="sez", gst_state_number="27", gstin="27X", gst_category="SEZ"),
            "in no gstin": D(name="in no gstin", gst_state_number="27", gst_category="Unregistered"),
            "out no gstin": D(name="out no gstin", gst_state_number="33", gst_category="Unregistered"),
            "no state": D(name="no state", gst_category="Unregistered"),
            "abroad": D(name="abroad", gst_category="Overseas")}

    def new_doc(dt):
        app.doc = Doc(meta=D(has_field=lambda x: True, get_field=lambda x: D(reqd=1)))
        app.doc["items"] = []
        app.doc.__dict__["items"] = app.doc["items"]
        return app.doc

    def positions(g):
        app.events.append("read")
        return place(app, app.rows)

    f.new_doc = new_doc
    f.get_doc = lambda dt, n: Doc(name=n, disabled=0)
    f.get_meta = lambda dt: D(has_field=lambda x: True, get_field=lambda x: D(reqd=1))
    f.get_cached_value = lambda dt, n, fld: "Kgs"
    f.get_cached_doc = lambda dt, n: D(sales_team=[] if n == "NO TEAM" else [
        D(sales_person="Rahul", allocated_percentage=60, commission_rate="1"),
        D(sales_person="Asha", allocated_percentage=40)])
    f.db = D(commit=lambda: app.events.append("commit"), sql=lambda *a, **k: app.events.append("lock"),
             get_single_value=lambda dt, fld: app.tax_by)
    app.tax_by = "Shipping Address"
    cs._check_place = lambda g, w: "PSS"
    cs._addresses = lambda c: list(addr.values())
    cs._last_sale = lambda g, c=None: D(company_address="Solapur", selling_price_list="Fabric Sholapur Price List")
    cs._positions = positions
    gt._series = lambda dt, prefix, route: prefix + "26/.#####"
    gt._tax_template = lambda dt, g, c, kind="OUT": f"{kind} STATE MH - PSS"
    gt._template_rows = lambda dt, n: []
    gt._make_packing_lists = lambda dt, n, t, r: app.lists.append((dt, n, t, [x.roll for x in r]))

    def make(rolls=("501", "502"), address="in", customer="KAMUN GARMENT", **k):
        return cs.create_invoice(MH, WH, customer, address, [
            {"roll": r, "source": "QI", "item_code": ITEM, "batch": B1, "uom": "Kgs", "roll_weight": 9999} for r in rolls], **k)
    app.make = make
    return app


def test_invoice(sale):
    r = sale.make(rates={f"{ITEM}|{B1}": 385}, purchase_by="A", purchaser_mobile_no="9", sales_type="Counter")
    line = sale.doc["items"][0]
    # weight is the receipt's, not what the page sent
    assert (line.qty, line.rate, line.batch_no, line.warehouse, line.no_of_rolls) == (50.0, 385.0, B1, WH, 2)
    assert sale.doc.naming_series == "MHGB26/.#####" and sale.doc.taxes_and_charges == "IN STATE MH - PSS"
    assert sale.lists == [("Sales Invoice", "MHGB26/00013", "Outward", ["501", "502"])]
    assert r["no_rate"] == [] and r["rolls"] == 2
    # the customer's whole sales team, as the invoice form would copy it
    assert [(t.sales_person, t.allocated_percentage) for t in sale.doc.sales_team] == [("Rahul", 60), ("Asha", 40)]
    # locked before the packing lists are read
    assert sale.events == ["commit", "lock", "read"]


def test_tax_by_state(sale):
    sale.make(address="out")
    assert sale.doc.taxes_and_charges == "OUT STATE MH - PSS"
    sale.make(address="sez")
    assert sale.doc.taxes_and_charges == "OUT STATE MH - PSS"


@pytest.mark.parametrize("bill, ship, by_shipping, by_billing", [
    ("in", "out", "OUT", "IN"),                    # the shipping address has its own GSTIN
    ("out", "in", "IN", "OUT"),
    ("in", "out no gstin", "IN", "IN"),            # only the billing address has one
    ("out", "in no gstin", "OUT", "OUT"),
    ("in no gstin", "out no gstin", "OUT", "IN"),  # neither has
    ("out no gstin", "in no gstin", "IN", "OUT"),
    ("sez", "in", "OUT", "OUT"),
    ("abroad", None, "OUT", "OUT"),
    ("abroad", "in no gstin", "IN", "IN"),         # delivered inside our state
])
def test_tax_when_shipped_elsewhere(sale, bill, ship, by_shipping, by_billing):
    for setting, kind in (("Shipping Address", by_shipping), ("Billing Address", by_billing)):
        sale.tax_by = setting
        sale.make(address=bill, shipping_address=ship)
        assert sale.doc.taxes_and_charges == f"{kind} STATE MH - PSS", setting


def test_address_without_a_state(sale):
    with pytest.raises(Stop, match="Address no state has no GST state"):
        sale.make(address="in no gstin", shipping_address="no state")
    sale.make(address="in", shipping_address="no state")   # the billing GSTIN decides
    assert sale.doc.taxes_and_charges == "IN STATE MH - PSS"


def test_refused(sale):
    with pytest.raises(Stop, match="address of"):
        sale.make(address="someone else's")
    with pytest.raises(Stop, match="no sales person"):
        sale.make(customer="NO TEAM")
    with pytest.raises(Stop, match="can't be negative"):
        sale.make(rates={f"{ITEM}|{B1}": -1})
    sale.f.stock[B1] = 40.0
    with pytest.raises(Stop, match="has only 40"):
        sale.make()
    sale.f.roles = ["GSTIN Transfer Sender", "GSTIN Transfer Receiver", "Roll App User"]
    with pytest.raises(Stop, match="You need the role"):
        sale.make()
    assert sale.lists == []


def test_own_gstin_sale_copies_the_sales_team(sale):
    """Tamil Nadu to Maharashtra (gstin_transfer.create_sales_invoice)."""
    gt = sale.gt
    sale.f.roles = ["GSTIN Transfer Sender"]
    sale.f.db.update(get_value=lambda *a: MH)
    gt._pick_list_rolls = lambda se: ({}, [])
    gt._verify_rolls = lambda rolls, known=(): [row(sale, r.roll) for r in rolls]
    gt._already_sent = lambda *a: {}
    gt._last_sale = lambda *a: None
    gt._company_address = lambda *a: "Tirupur"
    r = gt.create_sales_invoice("33AAECP8397C1ZA", MH, "OUR SOLAPUR", "addr", WH,
                                [{"roll": "501", "source": "QI", "item_code": ITEM, "batch": B1, "uom": "Kgs"}])
    assert r["rolls"] == 1 and [t.sales_person for t in sale.doc.sales_team] == ["Rahul", "Asha"]
    with pytest.raises(Stop, match="no sales person"):
        gt.create_sales_invoice("33AAECP8397C1ZA", MH, "NO TEAM", "addr", WH,
                                [{"roll": "501", "source": "QI", "item_code": ITEM, "batch": B1, "uom": "Kgs"}])


def test_no_rate_is_reported(sale):
    assert sale.make()["no_rate"] == [ITEM]


# ── cancel and amend ──────────────────────────────────────────────────────

def test_amend_links_the_rolls_again(sale):
    ev = importlib.import_module("pranera_roll.gstin_transfer_events")
    old = [row(sale, "501"), row(sale, "502"), row(sale, "601", batch=B2)]
    sale.gt._packing_rows = lambda docs, docstatus=1: old if docstatus == 2 else []
    sale.gt._already_sent = lambda rolls, g, inv: {old[1].key: "MHGB26/00020"}
    doc = D(doctype="Sales Invoice", name="MHGB26/00013-1", amended_from="MHGB26/00013", company_gstin=MH,
            billing_address_gstin="27BJJPK7888P1ZZ")
    doc.__dict__["items"] = [D(item_code=ITEM, batch_no=B1, stock_qty=50.0)]
    ev.relink_amended_sale(doc)
    assert sale.lists == [("Sales Invoice", "MHGB26/00013-1", "Outward", ["501"])]
    assert len(sale.f.messages) == 1
    # own-GSTIN transfers keep their own flow; new invoices are left alone
    sale.lists.clear()
    doc.billing_address_gstin = "33AAECP8397C1ZA"
    ev.relink_amended_sale(doc)
    ev.relink_amended_sale(D(doctype="Sales Invoice", name="X"))
    assert sale.lists == []


def test_cancel_cancels_the_lists(sale):
    ev = importlib.import_module("pranera_roll.gstin_transfer_events")
    done = []
    sale.f.get_all = lambda dt, filters=None, pluck=None: ["RPL/1"]
    sale.f.get_doc = lambda dt, n: types.SimpleNamespace(flags=D(), cancel=lambda: done.append(n))
    ev.cancel_packing_lists(D(doctype="Sales Invoice", name="MHGB26/1", company_gstin=MH, billing_address_gstin=None))
    assert done == ["RPL/1"]
    ev.cancel_packing_lists(D(doctype="Purchase Receipt", name="PREC26/1"))
    assert done == ["RPL/1"]


# ── roll stock and roll count (api/roll_stock.py) ─────────────────────────

def counted(app, roll, batch=OLD, wh=WH, w=20.0):
    r = row(app, roll, batch=batch, dt="Warehouse", name=wh, w=w)
    r.location, r.packing_list = wh, "RPL/9"
    return r


@pytest.fixture
def count(sale):
    sale.f.roles = ["GSTIN Transfer Receiver"]
    sale.rs = importlib.import_module("pranera_roll.api.roll_stock")
    sale.rows = []
    qi(sale, OLD)
    sale.save = lambda *rolls: sale.rs.save_count(MH, WH, [
        {"roll": r, "source": "QI", "item_code": ITEM, "batch": OLD, "uom": "Kgs", "roll_weight": 1} for r in rolls])
    return sale


def test_counted_roll_can_be_sold_others_not(app):
    qi(app, OLD)
    roll, unlisted = find(app, f"{ITEM}#{OLD}#1#77", [counted(app, "77")])
    assert roll.roll == "77" and not unlisted
    with pytest.raises(Stop, match="not on any receipt or roll count"):
        find(app, f"{ITEM}#{OLD}#1#78", [counted(app, "77")])


def test_save_count(count):
    assert count.save("77", "78")["rolls"] == 2
    assert count.lists == [("Warehouse", WH, "Inward", ["77", "78"])]
    assert count.events[:3] == ["commit", "lock", "read"]


def test_count_refused(count):
    count.rows = [counted(count, "77")]
    with pytest.raises(Stop, match="already counted"):
        count.save("77")
    count.rows = [row(count, "77", batch=OLD)]
    with pytest.raises(Stop, match="needs no counting"):
        count.save("77")
    count.rows = [row(count, "77", batch=OLD, ds=0)]
    with pytest.raises(Stop, match="Submit that receipt"):
        count.save("77")
    count.rows = [row(count, "77", batch=OLD, dt="Sales Invoice", name="MHGB26/9")]
    with pytest.raises(Stop, match="is on invoice MHGB26/9"):
        count.save("77")
    count.f.roles = ["Roll App Customer Sales"]
    with pytest.raises(Stop, match="You need the role"):
        count.save("77")
    assert count.lists == []


def test_count_stops_at_the_stock(count):
    # 60 in stock, 40 counted before: one more roll of 20 fits, two don't
    count.rows = [counted(count, "1"), counted(count, "2")]
    count.save("77")
    with pytest.raises(Stop, match="add up to 80.*only 60"):
        count.save("77", "78")
    # rolls counted in another warehouse don't use up this one's stock
    count.rows = [counted(count, "1", wh="OTHER"), counted(count, "2", wh="OTHER")]
    count.save("77", "78", "79")


def test_get_stock(count):
    count.f.db.update(sql=lambda *a, **k: [
        D(warehouse=WH, item_code=ITEM, batch=OLD, qty=60.0), D(warehouse="OTHER", item_code=ITEM, batch=OLD, qty=10.0),
        D(warehouse=WH, item_code="SWATCH", batch="", qty=50.0)])
    count.cs._sellers = lambda: [MH]
    count.cs._warehouses = lambda g: [D(name=WH), D(name="OTHER")]
    count.f.get_all = lambda *a, **k: [D(name=ITEM, item_name="White", stock_uom="Kgs")]
    count.rows = [counted(count, "77"), counted(count, "78", wh="EMPTY NOW"), counted(count, "9", batch="SOLD OUT"),
                  counted(count, "80"), row(count, "80", batch=OLD, dt="Sales Invoice", name="MHGB26/9")]
    d = count.rs.get_stock()
    main = next(r for r in d["rows"] if r["warehouse"] == WH)
    assert [r["roll"] for r in main["rolls"]] == ["77", "78"]   # sold 80 is out; 78 follows the stock
    assert (main["qty"], main["roll_qty"], main["unmatched"]) == (60.0, 40.0, 20.0)
    assert [r["roll"] for r in d["gone"]] == ["9"] and d["loose"][0]["item_code"] == "SWATCH"
    assert d["can_count"]
    count.f.roles = ["Roll App User"]
    with pytest.raises(Stop, match="GSTIN Transfer Sender or GSTIN Transfer Receiver or Roll App Customer Sales"):
        count.rs.get_stock()


def test_undo_count(count):
    done = []
    doc = D(document_type="Warehouse", document_name=WH, docstatus=1, roll_packing_list_item=[D(batch=OLD)], flags=D(),
            cancel=lambda: done.append(1))
    count.f.get_doc = lambda dt, n: doc
    mine = counted(count, "77")
    count.gt._packing_rows = lambda docs, docstatus=1: [mine]
    sold = row(count, "77", batch=OLD, dt="Sales Invoice", name="MHGB26/9")
    count.rows = [mine, sold]
    with pytest.raises(Stop, match="sold since: 77"):
        count.rs.undo_count("RPL/9", MH)
    count.rows = [mine]
    count.rs.undo_count("RPL/9", MH)
    assert done == [1]
