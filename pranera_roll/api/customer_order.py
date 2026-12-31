"""
pranera_roll/api/customer_order.py
Whitelisted methods behind the roll-app "Customer Orders" pages: Sales Orders of
a state's customers, which Sell to Customer (customer_sale.py) then invoices.
An order is optional there: walk-in customers are sold to without one.

Number series: chosen per state on the page by a System Manager and kept as a
site default (SERIES_KEY). It is one of ERPNext's own Sales Order series.

The site's Sales Order form has rules that only run in the browser. An order made
here must pass them too, so they are repeated: a CRM Deal is needed, every rate is
above 0, "With Packing" needs a transporter, and some series belong to another
state (gstin_rules.ORDER_SERIES_STATE).

Pending = ordered - delivered - on draft invoices. Invoices made in the app wait
as drafts, so without the last part an order could be billed twice.
"""
import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from pranera_roll import gstin_rules as rules
from pranera_roll.access import CUSTOMER, FULL_ACCESS_ROLE, require
from pranera_roll.api import customer_sale as cs
from pranera_roll.api import gstin_transfer as gt

SO, SI, DEAL = "Sales Order", gt.SI, "CRM Deal"
SERIES_KEY = "pranera_roll_order_series_{0}"
# not sold against any more
DONE = ["Closed", "Completed", "Cancelled", "On Hold"]


def _check(ptype="read"):
    require(CUSTOMER)
    frappe.has_permission(SO, ptype, throw=True)


def _select(fieldname):
    field = frappe.get_meta(SO).get_field(fieldname)
    return [o for o in (field.options or "").split("\n") if o] if field else []


# ── Number series ─────────────────────────────────────────────────────────

def _is_admin():
    return FULL_ACCESS_ROLE in frappe.get_roles()


def _series_options():
    return [o.strip() for o in _select("naming_series") if o.strip()]


def _series(gstin):
    """(series, "") or ("", why it can't be used)."""
    saved = frappe.db.get_default(SERIES_KEY.format(gstin[:2]))
    if not saved:
        return "", _("No number series is set for {0} orders yet").format(rules.state_name(gstin))
    today = getdate(nowdate())
    series = rules.series_of_year(saved, _series_options(), today.year, today.month)
    if not series:
        return "", _("Series {0} is not in ERPNext's Sales Order series for this financial year").format(saved)
    return series, ""


def _series_info(gstin):
    series, error = _series(gstin)
    return {"series": series, "series_error": error}


@frappe.whitelist(methods=["POST"])
def set_series(gstin, series, add=0):
    """The number series of a state's orders. add: put a new one on ERPNext's list."""
    _check()
    frappe.only_for(FULL_ACCESS_ROLE)
    if gstin not in cs._sellers():
        frappe.throw(_("Sales to customers from GSTIN {0} are not set up in the app").format(gstin))
    series = (series or "").strip()
    options = _series_options()
    if cint(add) and series not in options:
        today = getdate(nowdate())
        problem = rules.new_series_problem(series, today.year, today.month)
        if problem:
            frappe.throw(_(problem))
    elif series not in options:
        frappe.throw(_("{0} is not a Sales Order series").format(series or "?"))
    state = rules.order_series_state(series)
    if state and state != gstin[:2]:
        frappe.throw(_("{0} is for {1} orders, it can't be used for {2}").format(
            series, rules.state_name(state), rules.state_name(gstin)))
    if series not in options:
        _add_series(options + [series])
    frappe.db.set_default(SERIES_KEY.format(gstin[:2]), series)
    return _series_info(gstin)


def _add_series(options):
    """The same as saving the list in ERPNext's Document Naming Settings."""
    doc = frappe.get_doc("Document Naming Settings")
    doc.transaction_type = SO
    doc.naming_series_options = "\n".join(options)
    # keep the empty first line: people must choose a series on the form
    doc.user_must_always_select = cint((frappe.get_meta(SO).get_field("naming_series").options or "").startswith("\n"))
    doc.update_series()


# ── Reading orders ────────────────────────────────────────────────────────

def _lines(names):
    """{order: [its lines, with what is still open]}"""
    out = {n: [] for n in names}
    if not names:
        return out
    rows = frappe.db.sql(
        """SELECT i.name, i.parent, i.item_code, i.item_name, i.uom, i.qty, i.net_rate AS rate,
               i.delivery_date, i.delivered_qty AS delivered,
               IFNULL((SELECT SUM(x.qty) FROM `tabSales Invoice Item` x JOIN `tabSales Invoice` s ON s.name = x.parent
                       WHERE x.so_detail = i.name AND s.docstatus = 0 AND s.is_return = 0), 0) AS in_draft
        FROM `tabSales Order Item` i WHERE i.parent IN %(n)s AND i.parenttype = 'Sales Order'
        ORDER BY i.delivery_date, i.idx""", {"n": tuple(names)}, as_dict=True)
    for r in rows:
        r.pending = rules.order_pending(r.qty, r.delivered, r.in_draft)
        out[r.parent].append(r)
    return out


def _orders(filters):
    """Orders this user may read, newest first, with their lines."""
    fields = ["name", "customer", "customer_name", "transaction_date", "delivery_date", "docstatus", "status",
              "grand_total", "customer_address", "shipping_address_name", "set_warehouse", "po_no"]
    if frappe.get_meta(SO).has_field("workflow_state"):
        fields.append("workflow_state")
    rows = frappe.get_list(SO, filters=filters, fields=fields, order_by="creation desc", limit_page_length=200)
    lines = _lines([r.name for r in rows])
    for r in rows:
        r["lines"] = lines[r.name]
    return rows


def open_orders(gstin, customer):
    """Submitted orders of a customer with something left, for Sell to Customer."""
    if not frappe.has_permission(SO, "read"):
        return []
    rows = _orders({"company_gstin": gstin, "customer": customer, "docstatus": 1, "status": ["not in", DONE]})
    return [r for r in rows if any(x.pending > 0 for x in r["lines"])]


def order_to_sell(name, gstin, customer):
    """The order an invoice is made against, and its lines."""
    doc = frappe.get_doc(SO, name)
    doc.check_permission("read")
    if doc.customer != customer:
        frappe.throw(_("{0} is an order of {1}").format(name, doc.customer))
    if doc.company_gstin != gstin:
        frappe.throw(_("{0} is not a {1} order").format(name, rules.state_name(gstin)))
    if doc.docstatus != 1:
        frappe.throw(_("{0} is not submitted").format(name))
    if doc.status in DONE:
        frappe.throw(_("{0} is {1}").format(name, _(doc.status)))
    return doc, _lines([name])[name]


@frappe.whitelist()
def get_options():
    _check()
    admin = _is_admin()
    sellers = [{**gt._gstin_info(g), "warehouses": cs._warehouses(g), **_series_info(g),
                "choices": [s for s in _series_options() if rules.order_series_state(s) in ("", g[:2])] if admin else []}
               for g in cs._sellers()]
    return {"sellers": sellers, "is_admin": admin, "can_create": bool(frappe.has_permission(SO, "create")),
            "delivery_terms": _select("delivery_terms"), "packing_types": _select("packing_type"),
            "needs_deal": frappe.get_meta(SO).has_field("custom_crm_deal")}


@frappe.whitelist()
def list_orders(gstin):
    """Drafts and open orders of one of our GSTINs."""
    _check()
    if gstin not in cs._sellers():
        frappe.throw(_("Sales to customers from GSTIN {0} are not set up in the app").format(gstin))
    return _orders({"company_gstin": gstin, "docstatus": ["<", 2],
                    "status": ["not in", ["Closed", "Completed", "Cancelled"]]})


# ── New order ─────────────────────────────────────────────────────────────

@frappe.whitelist()
def get_customer(customer, gstin):
    """Addresses, and the terms of this customer's last order."""
    _check()
    out = cs.get_customer(customer, gstin)
    meta = frappe.get_meta(SO)
    fields = [f for f in ("payment_terms", "delivery_terms", "delivery_to", "packing_type", "transporter_name")
              if meta.has_field(f)]
    last = frappe.get_all(SO, filters={"customer": customer, "docstatus": 1}, fields=fields,
                          order_by="creation desc", limit=1) if fields else []
    last = last[0] if last else {}
    out["terms"] = {f: (last.get(f) or "") for f in fields}
    return out


@frappe.whitelist()
def search_deals(customer, txt=None):
    """CRM Deals to link: the customer's own, or any when searching."""
    _check()
    meta = frappe.get_meta(DEAL)
    fields = ["name", "organization", "status", "creation"]
    if (txt or "").strip():
        like = ["like", f"%{txt.strip()}%"]
        any_of = {"name": like, "organization": like}
    else:
        name = frappe.db.get_value("Customer", customer, "customer_name")
        any_of = {"organization": ["in", list({customer, name or customer})]}
        if meta.has_field("custom_customer"):
            any_of["custom_customer"] = customer
    return frappe.get_list(DEAL, or_filters=any_of, fields=fields, order_by="creation desc", limit_page_length=25)


@frappe.whitelist()
def search_items(gstin, warehouse, txt=None):
    """Items to order: what the warehouse holds, or any sales item when searching."""
    _check()
    cs._check_place(gstin, warehouse)
    stock = {r.item_code: r.qty for r in frappe.db.sql(
        """SELECT b.item_code, b.actual_qty AS qty FROM `tabBin` b JOIN `tabItem` i ON i.name = b.item_code
        WHERE b.warehouse = %s AND b.actual_qty > 0 AND i.has_batch_no = 1""", warehouse, as_dict=True)}
    filters = {"disabled": 0, "is_sales_item": 1, "has_variants": 0}
    any_of = None
    words = (txt or "").split()
    if words:
        like = ["like", "%" + "%".join(words) + "%"]
        any_of = {"name": like, "item_name": like}
    else:
        filters["name"] = ["in", list(stock) or [""]]
    rows = frappe.get_list("Item", filters=filters, or_filters=any_of, fields=["name", "item_name", "stock_uom"],
                           order_by="name asc", limit_page_length=30)
    return [{"item_code": r.name, "item_name": r.item_name, "uom": r.stock_uom, "stock": flt(stock.get(r.name))}
            for r in rows]


@frappe.whitelist()
def get_last_rate(item_code, customer, gstin):
    """What this customer last paid for the item, from this GSTIN."""
    _check()
    rows = frappe.db.sql(
        """SELECT i.net_rate, s.name FROM `tabSales Invoice Item` i JOIN `tabSales Invoice` s ON s.name = i.parent
        WHERE i.item_code = %s AND s.customer = %s AND s.company_gstin = %s AND s.docstatus = 1 AND s.is_return = 0
        ORDER BY s.posting_date DESC, s.creation DESC LIMIT 1""", (item_code, customer, gstin), as_dict=True)
    return {"rate": flt(rows[0].net_rate), "invoice": rows[0].name} if rows else {"rate": 0, "invoice": ""}


def _order_items(items, warehouse, delivery_date):
    rows, seen = [], set()
    for r in (frappe.parse_json(items) if isinstance(items, str) else items) or []:
        code, qty, rate = r.get("item_code"), flt(r.get("qty")), flt(r.get("rate"))
        if code in seen:
            frappe.throw(_("{0} is on the order twice").format(code))
        seen.add(code)
        if qty <= 0 or rate <= 0:
            frappe.throw(_("Enter the quantity and rate of {0}").format(code))
        uom = frappe.get_cached_value("Item", code, "stock_uom")
        if not uom:
            frappe.throw(_("Item {0} not found").format(code))
        rows.append({"item_code": code, "qty": qty, "rate": rate, "uom": uom, "stock_uom": uom, "conversion_factor": 1,
                     "warehouse": warehouse, "delivery_date": delivery_date})
    if not rows:
        frappe.throw(_("Add an item first"))
    return rows


@frappe.whitelist(methods=["POST"])
def create_order(gstin, warehouse, customer, customer_address, items, delivery_date, shipping_address=None,
                 crm_deal=None, payment_terms=None, delivery_terms=None, delivery_to=None, packing_type=None,
                 transporter_name=None, po_no=None):
    """Draft Sales Order. submit_order() submits it."""
    _check("create")
    company = cs._check_place(gstin, warehouse)
    series, error = _series(gstin)
    if error:
        frappe.throw(_("{0}. A System Manager sets it on the Customer Orders page.").format(error))
    party = cs.sale_party(gstin, company, customer, customer_address, shipping_address)
    if not delivery_date or getdate(delivery_date) < getdate(nowdate()):
        frappe.throw(_("The delivery date can't be in the past"))
    rows = _order_items(items, warehouse, delivery_date)

    meta = frappe.get_meta(SO)
    if meta.has_field("custom_crm_deal"):
        if not crm_deal:
            frappe.throw(_("Link a CRM Deal. Your Sales Orders need one."))
        frappe.has_permission(DEAL, "read", crm_deal, throw=True)
    if packing_type == "With Packing" and not (transporter_name or "").strip():
        frappe.throw(_("Enter the transporter for an order with packing"))

    last = cs._last_sale(gstin, customer) or cs._last_sale(gstin)
    doc = frappe.new_doc(SO)
    doc.update({
        "naming_series": series, "company": company, "customer": customer, "order_type": "Sales",
        "transaction_date": nowdate(), "delivery_date": delivery_date, "set_warehouse": warehouse,
        "ignore_pricing_rule": 1, "po_no": po_no, **party["fields"],
    })
    price_list = party["customer"].get("default_price_list") or last.get("selling_price_list")
    if price_list:
        doc.selling_price_list = price_list
    for f, v in {"custom_crm_deal": crm_deal, "payment_terms": payment_terms, "delivery_terms": delivery_terms,
                 "delivery_to": delivery_to, "packing_type": packing_type, "transporter_name": transporter_name,
                 "submitted_by": frappe.session.user,
                 "total_quantity": str(round(sum(r["qty"] for r in rows if not gt._is_pcs(r["uom"])), 3))}.items():
        if v and meta.has_field(f):
            doc.set(f, v)
    if meta.has_field("custom_pick_from"):
        doc.custom_pick_from = None   # its first option, a Tamil Nadu place, is the default
    for r in rows:
        doc.append("items", r)
    doc.set("taxes", gt._template_rows("Sales Taxes and Charges Template", doc.taxes_and_charges))
    doc.run_method("set_missing_values")
    gt._fill_sales_team(doc)
    doc.insert()
    asked = {r["item_code"]: r["rate"] for r in rows}
    for d in doc.items:
        if abs(flt(d.rate) - asked.get(d.item_code, 0)) > 0.01:
            frappe.throw(_("{0}: ERPNext changed the rate from {1} to {2}. Nothing was saved.").format(
                d.item_code, asked.get(d.item_code), d.rate))
    return {"name": doc.name, "grand_total": doc.grand_total, "no_tax": not flt(doc.total_taxes_and_charges)}


@frappe.whitelist(methods=["POST"])
def submit_order(name):
    """Submits a draft the way its form does: through the Sales Order workflow
    when the site has one, so its roles and conditions apply."""
    _check()
    from frappe.model.workflow import apply_workflow, get_transitions, get_workflow, get_workflow_name

    doc = frappe.get_doc(SO, name)
    doc.check_permission("read")
    if doc.company_gstin not in cs._sellers():
        frappe.throw(_("{0} is not an order this app handles").format(name))
    if doc.docstatus != 0:
        frappe.throw(_("{0} is already submitted or cancelled").format(name))
    if get_workflow_name(SO):
        submitted = {s.state for s in get_workflow(SO).states if cint(s.doc_status) == 1}
        action = next((t["action"] for t in get_transitions(doc) if t["next_state"] in submitted), None)
        if not action:
            frappe.throw(_("You can't submit {0}. Ask someone who submits Sales Orders in ERPNext.").format(name))
        apply_workflow(doc, action)
    else:
        doc.submit()
    status = frappe.db.get_value(SO, name, ["docstatus", "status"], as_dict=True)
    return {"name": name, "docstatus": status.docstatus, "status": status.status}
