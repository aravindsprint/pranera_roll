"""
pranera_roll/api/customer_sale.py
Whitelisted methods behind the roll-app "Sell to Customer" page.

Last step of the chain: Tamil Nadu invoice -> Maharashtra receipt (both in
gstin_transfer.py) -> invoice from Maharashtra to a customer, with a Roll
Packing List per batch. The invoice is always a draft: rate check, e-invoice
and e-way bill stay in ERPNext.

Which rolls can be sold, going by the last packing list a roll is on:
  * on a submitted receipt of this GSTIN    yes
  * on a roll count of its warehouses (api/roll_stock.py)    yes
  * on a draft receipt / already on an invoice    no
  * on no list: only when its whole batch has none, i.e. it was received before
    receipts had roll lists, and wasn't counted yet. It is then taken from its
    QI report / Roll record and marked `unlisted`. Earlier sales of such a batch are not on any list
    either, so only the batch's stock limits it.
Always: the warehouse must hold the batch, and enough of it.
"""
import frappe
from frappe import _
from frappe.utils import flt, nowdate

from pranera_roll import gstin_rules as rules
from pranera_roll.access import CUSTOMER, require
from pranera_roll.api import gstin_transfer as gt

RPL, RPL_ITEM, SI, PR = gt.RPL, gt.RPL_ITEM, gt.SI, gt.PR


def _check():
    require(CUSTOMER)
    frappe.has_permission(SI, "read", throw=True)


def _sellers():
    return [g for g in gt._own_gstins() if rules.customer_series_prefix(g)]


def _check_place(gstin, warehouse):
    """The company, once the warehouse is known to belong to this GSTIN."""
    if gstin not in _sellers():
        frappe.throw(_("Sales to customers from GSTIN {0} are not set up in the app").format(gstin))
    if warehouse not in {w["name"] for w in _warehouses(gstin)}:
        frappe.throw(_("{0} is not a {1} warehouse").format(warehouse, rules.state_name(gstin)))
    return frappe.db.get_value("Warehouse", warehouse, "company")


def _warehouses(gstin):
    companies = frappe.db.sql_list(
        """SELECT DISTINCT dl.link_name FROM `tabDynamic Link` dl JOIN `tabAddress` a ON a.name = dl.parent
        WHERE dl.parenttype = 'Address' AND dl.link_doctype = 'Company' AND a.gstin = %s
          AND a.is_your_company_address = 1 AND a.disabled = 0""", gstin)
    return [w for c in companies for w in gt.receiving_warehouses(gstin, c)]


@frappe.whitelist()
def get_options():
    _check()
    out = [{**gt._gstin_info(g), "warehouses": _warehouses(g)} for g in _sellers()]
    field = frappe.get_meta(SI).get_field("sales_type")
    return {
        "sellers": out,
        "sales_types": [o for o in (field.options or "").split("\n") if o and o != "Internal"] if field else [],
        "can_create": bool(frappe.has_permission(SI, "create")),
    }


# ── Customer ──────────────────────────────────────────────────────────────

@frappe.whitelist()
def search_customers(txt=None):
    _check()
    or_filters = None
    if (txt or "").strip():
        like = ["like", f"%{txt.strip()}%"]
        or_filters = {"name": like, "customer_name": like}
    return frappe.get_list("Customer", filters={"disabled": 0}, or_filters=or_filters,
                           fields=["name", "customer_name", "gstin"] if frappe.get_meta("Customer").has_field("gstin")
                           else ["name", "customer_name"], order_by="customer_name asc", limit_page_length=25)


def _addresses(customer):
    """Billing / shipping addresses of a customer, never one of our own GSTINs
    (those sales belong on Sell to Own GSTIN)."""
    own = set(gt._own_gstins())
    rows = frappe.db.sql(
        """SELECT a.name, a.address_type AS type, a.city, a.gstin, a.gst_state_number, a.gst_category, a.state
        FROM `tabAddress` a JOIN `tabDynamic Link` dl ON dl.parent = a.name
        WHERE dl.parenttype = 'Address' AND dl.link_doctype = 'Customer' AND dl.link_name = %s AND a.disabled = 0
        ORDER BY a.is_primary_address DESC, a.address_type, a.name""", customer, as_dict=True)
    return [r for r in rows if (r.gstin or "") not in own]


def _last_sale(gstin, customer=None):
    filters = {"docstatus": 1, "is_return": 0, "update_stock": 1, "company_gstin": gstin,
               "naming_series": ["like", f"{rules.customer_series_prefix(gstin)}%"]}
    if customer:
        filters["customer"] = customer
    meta = frappe.get_meta(SI)
    fields = ["name", "posting_date", "company_address", "customer_address", "shipping_address_name",
              "selling_price_list"] + [f for f in ("sales_type", "purchase_by", "purchaser_mobile_no")
                                       if meta.has_field(f)]
    rows = frappe.get_all(SI, filters=filters, fields=fields, order_by="posting_date desc, creation desc", limit=1)
    return rows[0] if rows else frappe._dict()


@frappe.whitelist()
def get_customer(customer, gstin):
    _check()
    doc = frappe.get_doc("Customer", customer)
    doc.check_permission("read")
    addresses = _addresses(customer)
    last = _last_sale(gstin, customer)
    return {
        "name": doc.name, "customer_name": doc.customer_name, "addresses": addresses,
        "last": {k: (last.get(k) or "") for k in ("name", "customer_address", "shipping_address_name", "sales_type",
                                                  "purchase_by", "purchaser_mobile_no")},
        # the invoice form requires a sales person; it comes from the customer
        "no_sales_person": bool(_needs_sales_team() and not doc.get("sales_team")),
    }


@frappe.whitelist()
def get_open_orders(customer, gstin):
    """Orders the rolls can be sold against. None is fine: a walk-in sale."""
    _check()
    from pranera_roll.api.customer_order import open_orders
    return open_orders(gstin, customer)


def _needs_sales_team():
    field = frappe.get_meta(SI).get_field("sales_team")
    return bool(field and field.reqd)


# ── Rolls ─────────────────────────────────────────────────────────────────

def _positions(gstin):
    """Every roll on a packing list of this GSTIN's receipts, invoices and roll
    counts, with the last list it is on. location: where that list put it."""
    counted = tuple(w["name"] for w in _warehouses(gstin)) or ("",)
    rows = frappe.db.sql(
        """SELECT p.name AS packing_list, p.document_type, p.document_name, r.docstatus AS receipt_docstatus,
               IFNULL(i.roll_no, '') AS roll_record, IFNULL(i.qi_roll_no, '') AS qi_roll_no,
               IFNULL(i.qi_report, '') AS qi_report, i.item_code, IFNULL(i.batch, '') AS batch, i.uom,
               i.roll_weight, i.total_qty,
               CASE p.document_type WHEN 'Warehouse' THEN p.document_name
                    WHEN 'Purchase Receipt' THEN IFNULL((
                        SELECT x.warehouse FROM `tabPurchase Receipt Item` x WHERE x.parent = r.name
                          AND x.item_code = i.item_code AND x.batch_no = i.batch LIMIT 1), r.set_warehouse) END AS location
        FROM `tabRoll Packing List` p
        JOIN `tabRoll Packing List Item` i ON i.parent = p.name AND i.parenttype = 'Roll Packing List'
        LEFT JOIN `tabSales Invoice` s ON p.document_type = 'Sales Invoice' AND s.name = p.document_name
        LEFT JOIN `tabPurchase Receipt` r ON p.document_type = 'Purchase Receipt' AND r.name = p.document_name
        WHERE p.docstatus = 1
          AND ((p.document_type = 'Sales Invoice' AND p.transaction_type = 'Outward' AND s.company_gstin = %(g)s)
            OR (p.document_type = 'Purchase Receipt' AND p.transaction_type = 'Inward' AND r.company_gstin = %(g)s)
            OR (p.document_type = 'Warehouse' AND p.transaction_type = 'Inward' AND p.document_name IN %(w)s))
        ORDER BY p.creation, p.name, i.idx""", {"g": gstin, "w": counted}, as_dict=True)
    return rules.roll_positions([gt._as_roll(r) for r in rows])


def _stock(batches, warehouse):
    from pranera_roll.api.outward_request import _batch_balances
    return {b.batch: b.qty for b in _batch_balances(list(batches)) if b.warehouse == warehouse}


def _payload(r, unlisted=False):
    return {**gt._roll_payload(r), "receipt": "" if unlisted else r.document_name, "unlisted": unlisted}


@frappe.whitelist()
def get_rolls(gstin, warehouse):
    """Received rolls not sold yet, of the batches this warehouse holds."""
    _check()
    _check_place(gstin, warehouse)
    rolls = [r for r in _positions(gstin).values() if rules.roll_state(r) == "in hand"]
    stock = _stock({r.batch for r in rolls}, warehouse)
    return {"rolls": [_payload(r) for r in rolls if r.batch in stock], "stock": stock}


@frappe.whitelist()
def resolve_roll(value, gstin, warehouse):
    _check()
    _check_place(gstin, warehouse)
    roll, unlisted = _find(value, _positions(gstin), warehouse)
    return _payload(roll, unlisted)


def _find(value, positions, warehouse, seen=None):
    """A scanned sticker / typed number -> (roll, unlisted), or an error that
    says why it can't be sold. seen: stock looked up before, when finding many."""
    from pranera_roll.api.pick_order import _repack_related_batches

    seen = {} if seen is None else seen

    def in_stock(batch):
        if batch not in seen:
            seen[batch] = batch in _stock([batch], warehouse)
        return seen[batch]

    no, batch, item = rules.parse_sticker(value)
    if not no:
        frappe.throw(_("This sticker has no roll number. Type the number printed on it."))
    hits = [r for r in positions.values() if str(r.roll).lower() == no.lower()]
    related = _repack_related_batches(batch) if batch and hits and all(r.batch != batch for r in hits) else ()
    roll, ambiguous = rules.pick_roll(hits, batch, item, related)
    if ambiguous:
        frappe.throw(_("Roll {0} is in more than one batch. Scan its sticker, or tap it in the list.").format(no))
    if roll:
        state = rules.roll_state(roll)
        if state == "sold":
            frappe.throw(_("Roll {0} is already on invoice {1}").format(no, roll.document_name))
        if state == "draft":
            frappe.throw(_("Roll {0} is on receipt {1}, which is not submitted yet").format(no, roll.document_name))
        if not in_stock(roll.batch):
            frappe.throw(_("Roll {0}: {1} has no stock of batch {2}").format(no, warehouse, roll.batch))
        return roll, False

    # Received before receipts had roll lists
    roll = _from_report(value, no, warehouse, in_stock)
    if any(r.batch == roll.batch and r.document_type in (PR, "Warehouse") for r in positions.values()):
        frappe.throw(_("Roll {0} is not on any receipt or roll count of batch {1}").format(no, roll.batch))
    sold = positions.get(roll.key)
    if sold:
        frappe.throw(_("Roll {0} is already on invoice {1}").format(no, sold.document_name))
    return roll, True


def _from_report(value, no, warehouse, in_stock):
    """A roll on none of our lists, from its QI report or Roll record. Its batch
    must be in stock in the warehouse."""
    from pranera_roll.api.pick_order import _repack_related_batches

    p = gt._resolve_roll(value)
    if not in_stock(p["batch"]):
        # repacked since its QI report: the one linked batch that is here
        here = list(_stock(_repack_related_batches(p["batch"]), warehouse))
        if len(here) != 1:
            frappe.throw(_("Roll {0} was never received here: {1} has no stock of batch {2}").format(
                no, warehouse, p["batch"]))
        p["batch"] = here[0]
        p["item_code"] = frappe.db.get_value("Batch", here[0], "item") or p["item_code"]
    return gt._as_roll(gt._from_payload(p))


# ── Invoice ───────────────────────────────────────────────────────────────

def sale_party(gstin, company, customer, customer_address, shipping_address=None):
    """The checked customer, and the address and GST fields of a Sales Invoice or
    Sales Order to them: {"customer": doc, "fields": {...}}"""
    party = frappe.get_doc("Customer", customer)
    party.check_permission("read")
    if party.disabled:
        frappe.throw(_("Customer {0} is disabled").format(customer))
    addresses = {a.name: a for a in _addresses(customer)}
    billing = addresses.get(customer_address)
    if not billing or (shipping_address and shipping_address not in addresses):
        frappe.throw(_("Pick a billing and shipping address of {0}").format(customer))
    shipping = addresses.get(shipping_address) or billing
    by_shipping = frappe.db.get_single_value(
        "Accounts Settings", "determine_address_tax_category_from") == "Shipping Address"
    place = rules.supply_state(billing, shipping, by_shipping)
    if not place:
        frappe.throw(_("Address {0} has no GST state. Set it in ERPNext first.").format(
            (shipping if by_shipping else billing).name))
    kind = rules.tax_kind(gstin, place, billing.gst_category)
    last = _last_sale(gstin, customer) or _last_sale(gstin)
    return {"customer": party, "fields": {
        "company_address": last.get("company_address") or gt._company_address(gstin, company),
        "customer_address": billing.name, "shipping_address_name": shipping.name,
        "taxes_and_charges": gt._tax_template("Sales Taxes and Charges Template", gstin, company, kind),
    }}


def _lock_batches(batches):
    """Two people selling the same rolls: the second waits here and then sees
    the first one's packing lists. The commit (nothing is written yet) ends this
    request's read snapshot, which would otherwise hide them."""
    frappe.db.commit()  # nosemgrep
    for b in sorted(batches):
        frappe.db.sql("SELECT name FROM `tabBatch` WHERE name = %s FOR UPDATE", b)


@frappe.whitelist(methods=["POST"])
def create_invoice(gstin, warehouse, customer, customer_address, rolls, shipping_address=None, sales_type=None,
                   purchase_by=None, purchaser_mobile_no=None, rates=None, sales_order=None):
    """Draft Sales Invoice, one row per batch, plus its packing lists.
    rates (optional): {"item|batch": rate}; otherwise the order's rate, or without
    an order the price list decides.
    sales_order (optional): the order these rolls are for. Not needed for walk-in customers."""
    _check()
    frappe.has_permission(SI, "create", throw=True)
    company = _check_place(gstin, warehouse)
    asked = gt._parse_rolls(rolls)
    if not asked:
        frappe.throw(_("Scan or tap the rolls first"))
    rates = frappe.parse_json(rates) if isinstance(rates, str) else (rates or {})

    party = sale_party(gstin, company, customer, customer_address, shipping_address)
    _lock_batches({r.batch for r in asked})
    order, order_lines = None, []
    if sales_order:
        from pranera_roll.api.customer_order import order_to_sell
        order, order_lines = order_to_sell(sales_order, gstin, customer)
    positions = _positions(gstin)
    found, seen = {}, {}
    for r in asked:
        roll, _unlisted = _find(f"{r.item_code}#{r.batch}#{r.roll}", positions, warehouse, seen)
        found[roll.key] = roll
    rolls = list(found.values())
    lines = gt._batch_lines(rolls, warehouse)
    for line in lines:
        key = f'{line["item_code"]}|{line["batch_no"]}'
        rate = flt(rates.get(key))
        if rate < 0:
            frappe.throw(_("The rate of {0} can't be negative").format(line["item_code"]))
        if rate:
            line["rate"] = rate
    if order:
        missing = rules.allot_to_order(lines, order_lines)
        if missing:
            frappe.throw(_("Not on order {0}: {1}. Sell it on an invoice of its own.").format(
                sales_order, ", ".join(sorted(set(missing)))))
        for line in lines:
            line["sales_order"] = sales_order
    wanted = {(line["item_code"], line["batch_no"]): line["rate"] for line in lines if line.get("rate")}

    last = _last_sale(gstin, customer) or _last_sale(gstin)
    doc = frappe.new_doc(SI)
    doc.update({
        "naming_series": gt._series(SI, rules.customer_series_prefix(gstin),
                                    _("{0} customers").format(rules.state_name(gstin))),
        "company": company, "customer": customer, "posting_date": nowdate(), "update_stock": 1,
        "ignore_pricing_rule": 1, **party["fields"],
    })
    price_list = party["customer"].get("default_price_list") or last.get("selling_price_list")
    if order:
        # what ERPNext's own "Create > Sales Invoice" takes over from the order
        price_list = order.get("selling_price_list") or price_list
        for f in ("payment_terms_template", "project", "sales_partner", "commission_rate"):
            if order.get(f):
                doc.set(f, order.get(f))
        for r in order.get("sales_team") or []:
            doc.append("sales_team", {"sales_person": r.sales_person, "allocated_percentage": r.allocated_percentage,
                                      "commission_rate": r.commission_rate})
    if price_list:
        doc.selling_price_list = price_list
    for f, v in {"sales_type": sales_type, "purchase_by": purchase_by, "purchaser_mobile_no": purchaser_mobile_no,
                 "no_of_boxes_or_rolls": str(len(rolls)),
                 "total_quantity": round(sum(l["qty"] for l in lines), 3)}.items():
        if v and doc.meta.has_field(f):
            doc.set(f, v)
    for line in lines:
        doc.append("items", line)
    doc.set("taxes", gt._template_rows("Sales Taxes and Charges Template", doc.taxes_and_charges))
    doc.run_method("set_missing_values")
    gt._fill_sales_team(doc)
    doc.insert()
    for d in doc.items:
        rate = wanted.get((d.item_code, d.batch_no))
        if rate and abs(flt(d.rate) - rate) > 0.01:
            frappe.throw(_("{0}: ERPNext changed the rate from {1} to {2}. Nothing was saved.").format(
                d.item_code, rate, d.rate))
    gt._make_packing_lists(SI, doc.name, "Outward", rolls)
    return {"name": doc.name, "rolls": len(rolls), "grand_total": doc.grand_total,
            "no_rate": [d.item_code for d in doc.items if not flt(d.rate)],
            "no_tax": not flt(doc.total_taxes_and_charges)}
