"""
pranera_roll/api/gstin_transfer.py
Whitelisted methods behind the roll-app "GSTIN Transfer" pages.

One company, several GSTINs. Goods move between them as a sale:

    Tamil Nadu  : Sales Invoice (update stock)   + Roll Packing Lists, Outward
    Maharashtra : Purchase Receipt against it    + Roll Packing Lists, Inward

  Link between the two sides   Purchase Receipt.sales_invoice
  Link to the rolls            Roll Packing List.document_type / document_name
                               (one list per batch: the site's server script
                               roll_packing_list_single_batch allows no more)

Dashboard   list_transfers, get_transfer
Sending     get_sell_options, get_pick_transfer, resolve_roll, create_sales_invoice
            (always a draft - rate check, e-invoice and e-way bill stay in
            ERPNext), get_suggested_rolls, add_packing_lists, cancel_packing_list
Receiving   get_receipt_defaults, create_receipt

Rolls: finished rolls are numbered by the QI reports and those numbers overlap
with Roll records, so they're stored in Roll Packing List Item.qi_roll_no and
never in roll_no (see patches/v1_5). A roll is identified by batch + number.

Rules without database access are in gstin_rules.py; what happens to the lists
when an invoice or receipt is cancelled or deleted is in gstin_transfer_events.py.
"""
import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, nowdate

from pranera_roll.access import RECEIVE, SEND, has_access, require
from pranera_roll import gstin_rules as rules

RPL, RPL_ITEM = "Roll Packing List", "Roll Packing List Item"
SI, PR = "Sales Invoice", "Purchase Receipt"
LIST_LIMIT = 500


# ── GSTINs, warehouses ────────────────────────────────────────────────────

def _own_gstins():
    """GSTINs on the company's own addresses that share their PAN with another."""
    gstins = {
        g for g in frappe.get_all(
            "Address", filters={"is_your_company_address": 1, "gstin": ["is", "set"]}, pluck="gstin")
        if len(g) == 15
    }
    return sorted(g for g in gstins if any(rules.is_own_transfer(g, o) for o in gstins))


def _gstin_info(gstin):
    return {"gstin": gstin, "state": rules.state_name(gstin), "short": rules.state_short(gstin)}


def _address_gstins_by_warehouse():
    rows = frappe.db.sql(
        """SELECT dl.link_name AS warehouse, a.gstin FROM `tabDynamic Link` dl
        JOIN `tabAddress` a ON a.name = dl.parent
        WHERE dl.parenttype = 'Address' AND dl.link_doctype = 'Warehouse'
          AND IFNULL(a.gstin, '') != '' AND a.disabled = 0""", as_dict=True)
    out = {}
    for r in rows:
        out.setdefault(r.warehouse, set()).add(r.gstin)
    return out


def receiving_warehouses(to_gstin, company):
    """Warehouses that belong to a GSTIN. Known from (any of):
      * the warehouse's own Address carrying that GSTIN
      * its Building having that state
      * its Building (or the warehouse itself) already having received goods for
        that GSTIN on a submitted transfer receipt
    Never offered: a warehouse whose Address carries another of our GSTINs, or
    one in a building that another of our GSTINs sends from - so one receipt
    booked into the wrong place doesn't turn that building into a valid choice."""
    own = set(_own_gstins())
    addresses = _address_gstins_by_warehouse()
    used = [
        w for w, sup in frappe.db.sql(
            """SELECT DISTINCT i.warehouse, p.supplier_gstin FROM `tabPurchase Receipt Item` i
            JOIN `tabPurchase Receipt` p ON p.name = i.parent
            WHERE p.docstatus = 1 AND p.company_gstin = %s AND IFNULL(p.sales_invoice, '') != ''""", to_gstin)
        if rules.is_own_transfer(sup, to_gstin)
    ]
    has_building = frappe.get_meta("Warehouse").has_field("building")
    fields = ["name"] + (["building"] if has_building else [])
    warehouses = frappe.get_all(
        "Warehouse", filters={"company": company, "is_group": 0, "disabled": 0}, fields=fields, order_by="name asc")
    building_of = {w.name: w.get("building") for w in warehouses}
    others = tuple(own - {to_gstin}) or ("",)
    senders = set(frappe.db.sql_list(
        """SELECT DISTINCT i.warehouse FROM `tabSales Invoice Item` i
        JOIN `tabSales Invoice` s ON s.name = i.parent
        WHERE s.docstatus = 1 AND s.update_stock = 1 AND s.is_return = 0
          AND s.company_gstin IN %(o)s AND s.billing_address_gstin IN %(own)s
          AND IFNULL(i.warehouse, '') != ''""", {"o": others, "own": tuple(own) or ("",)}))
    sender_buildings = {building_of.get(w) for w in senders} - {None, ""}
    used = [w for w in used if w not in senders and building_of.get(w) not in sender_buildings]
    buildings = {building_of.get(w) for w in used} - {None, ""}
    if has_building:
        state = rules.state_name(to_gstin)
        buildings |= set(frappe.get_all("Building", filters={"state": state}, pluck="name"))
    out = []
    for w in warehouses:
        mine = addresses.get(w.name, set())
        if (mine & own) - {to_gstin} or w.name in senders:
            continue
        if to_gstin in mine or w.name in used or (w.get("building") and w.building in buildings):
            out.append({"name": w.name, "building": w.get("building") or ""})
    return out


def _tax_template(doctype, gstin, company, kind="OUT"):
    """"OUT STATE MH - PSS" - inter-state (IGST) template of a state;
    kind "IN" for the CGST + SGST one."""
    abbr = frappe.get_cached_value("Company", company, "abbr")
    name = f"{kind} STATE {rules.state_short(gstin)} - {abbr}"
    if not frappe.db.exists(doctype, {"name": name, "company": company, "disabled": 0}):
        frappe.throw(_("{0} {1} not found. It is needed for GST on this document.").format(_(doctype), name))
    return name


def _series(doctype, prefix, route):
    d = getdate(nowdate())
    options = (frappe.get_meta(doctype).get_field("naming_series").options or "").split("\n")
    series = rules.choose_series(options, prefix, d.year, d.month)
    if not series:
        frappe.throw(_("No {0} series for {1} this financial year ({2}…). Add it to the series list first.")
                     .format(_(doctype), route, prefix or "?"))
    return series


def _route_label(from_gstin, to_gstin):
    return f"{rules.state_name(from_gstin)} → {rules.state_name(to_gstin)}"


# ── Reading one or many invoices ──────────────────────────────────────────

INVOICE_FIELDS = [
    "name", "posting_date", "docstatus", "status", "customer", "customer_name", "company", "company_gstin",
    "billing_address_gstin", "shipping_address_name", "net_total", "total_taxes_and_charges",
    "grand_total", "update_stock", "ewaybill", "vehicle_no", "no_of_boxes_or_rolls", "amended_from",
]


def _invoice_fields(*extra):
    meta = frappe.get_meta(SI)
    std = {"name", "docstatus"}
    return [f for f in (*INVOICE_FIELDS, *extra) if f in std or meta.has_field(f)]


def _load(invoices):
    """{invoice name: {lines, extra, receipts, packing_lists}} with few queries."""
    names = tuple(i.name for i in invoices)
    if not names:
        return {}
    items = frappe.db.sql(
        """SELECT i.parent, i.name, i.idx, i.item_code, i.item_name, IFNULL(i.batch_no, '') AS batch_no,
               i.stock_qty, i.stock_uom, i.warehouse, s.is_return, s.return_against
        FROM `tabSales Invoice Item` i
        JOIN `tabSales Invoice` s ON s.name = i.parent
        JOIN `tabItem` it ON it.name = i.item_code
        WHERE it.is_stock_item = 1
          AND (i.parent IN %(n)s OR (s.return_against IN %(n)s AND s.docstatus = 1 AND s.is_return = 1))
        ORDER BY i.parent, i.idx""", {"n": names}, as_dict=True)
    receipts = frappe.db.sql(
        """SELECT name, sales_invoice, docstatus, posting_date, is_return, set_warehouse, owner,
               total_taxes_and_charges, net_total
        FROM `tabPurchase Receipt` WHERE sales_invoice IN %(n)s AND docstatus < 2
        ORDER BY creation""", {"n": names}, as_dict=True)
    receipt_items = frappe.db.sql(
        """SELECT i.parent, i.item_code, IFNULL(i.batch_no, '') AS batch_no, i.stock_qty, i.warehouse,
               p.docstatus, p.sales_invoice
        FROM `tabPurchase Receipt Item` i JOIN `tabPurchase Receipt` p ON p.name = i.parent
        WHERE p.sales_invoice IN %(n)s AND p.docstatus < 2 ORDER BY i.parent, i.idx""",
        {"n": names}, as_dict=True)
    lists = _packing_rows([(SI, n) for n in names] + [(PR, r.name) for r in receipts])

    out = {}
    for n in names:
        lines = rules.build_lines([r for r in items if r.parent == n],
                                  [r for r in items if r.is_return and r.return_against == n])
        mine = [r for r in receipts if r.sales_invoice == n]
        extra = rules.apply_receipts(lines, [r for r in receipt_items if r.sales_invoice == n])
        for r in mine:
            r.warehouses = sorted({i.warehouse for i in receipt_items if i.parent == r.name and i.warehouse})
        sent = [r for r in lists if r.document_type == SI and r.document_name == n]
        got = [r for r in lists if r.document_type == PR and r.document_name in {p.name for p in mine}]
        out[n] = frappe._dict(lines=lines, extra=extra, receipts=mine, sent=sent, got=got)
    return out


def _packing_rows(documents, docstatus=1):
    """Roll rows of the Packing Lists linked to these (doctype, name) documents."""
    if not documents:
        return []
    has_qi = frappe.get_meta(RPL_ITEM).has_field("qi_roll_no")
    qi = "IFNULL(i.qi_roll_no, '')" if has_qi else "''"
    report = "IFNULL(i.qi_report, '')" if has_qi else "''"
    rows = frappe.db.sql(
        f"""SELECT p.name AS packing_list, p.document_type, p.document_name, i.idx,
               IFNULL(i.roll_no, '') AS roll_record, {qi} AS qi_roll_no, {report} AS qi_report,
               i.item_code, IFNULL(i.batch, '') AS batch, i.uom, i.roll_weight, i.total_qty
        FROM `tabRoll Packing List Item` i JOIN `tabRoll Packing List` p ON p.name = i.parent
        WHERE i.parenttype = 'Roll Packing List' AND p.docstatus = %(ds)s
          AND p.document_type IN %(t)s AND p.document_name IN %(n)s
        ORDER BY p.creation, i.idx""",
        {"ds": docstatus, "t": tuple({d for d, _n in documents}), "n": tuple({n for _d, n in documents})},
        as_dict=True)
    wanted = set(documents)
    return [_as_roll(r) for r in rows if (r.document_type, r.document_name) in wanted]


def _as_roll(r):
    r.roll = r.roll_record or r.qi_roll_no
    r.source = "Roll" if r.roll_record else "QI"
    r.key = rules.roll_key(r.batch, r.roll)
    r.qty = flt(r.total_qty) if _is_pcs(r.uom) else flt(r.roll_weight, 3)
    r.roll_weight = flt(r.roll_weight, 3)
    return r


def _is_pcs(uom):
    return (uom or "").strip().lower() in ("pcs", "nos")


def _warnings(inv, data, warehouses):
    """Things on the receipts that look wrong. warehouses: names that belong
    to the receiving GSTIN (empty = not known, so not checked)."""
    out = []
    for r in data.receipts:
        state = _("draft") if r.docstatus == 0 else _("submitted")
        wrong = [w for w in r.warehouses if warehouses and w not in warehouses]
        if wrong:
            out.append({"level": "error", "receipt": r.name, "text": _(
                "{0} ({1}) receives into {2}, which is not a {3} warehouse").format(
                    r.name, state, ", ".join(wrong), rules.state_name(inv.billing_address_gstin))})
        if not r.is_return and flt(inv.total_taxes_and_charges) > 0 and flt(r.total_taxes_and_charges) == 0:
            out.append({"level": "error", "receipt": r.name, "text": _(
                "{0} ({1}) has no GST, but the invoice charged {2}").format(
                    r.name, state, frappe.format_value(inv.total_taxes_and_charges, {"fieldtype": "Currency"}))})
    for e in data.extra:
        out.append({"level": "warn", "text": _("Received {0} of {1} {2}, more than was invoiced").format(
            e["qty"], e["item_code"], e["batch"])})
    return out


def _check_read():
    frappe.has_permission(SI, "read", throw=True)


# ── Dashboard ─────────────────────────────────────────────────────────────

@frappe.whitelist()
def list_transfers(from_gstin=None, to_gstin=None, from_date=None, to_date=None, txt=None):
    """Submitted invoices between our own GSTINs, each with what has happened
    on the receiving side. Without a route, opens on Tamil Nadu -> Maharashtra."""
    _check_read()
    own = _own_gstins()
    if not from_gstin and not to_gstin:
        from_gstin = next((g for g in own if g.startswith("33")), None)
        to_gstin = next((g for g in own if g.startswith("27") and rules.is_own_transfer(from_gstin, g)), None)
    today = getdate(nowdate())
    start = getdate(from_date) if from_date else getdate(f"{today.year if today.month > 3 else today.year - 1}-04-01")
    filters = [
        ["docstatus", "=", 1], ["is_return", "=", 0],
        ["posting_date", "between", [start, getdate(to_date) if to_date else today]],
        ["company_gstin", "in", [from_gstin] if from_gstin else own or [""]],
        ["billing_address_gstin", "in", [to_gstin] if to_gstin else own or [""]],
    ]
    if txt:
        filters.append(["name", "like", f"%{txt.strip()}%"])
    invoices = [
        i for i in frappe.get_list(SI, filters=filters, fields=_invoice_fields(),
                                   order_by="posting_date desc, creation desc", limit_page_length=LIST_LIMIT + 1)
        if rules.is_own_transfer(i.company_gstin, i.billing_address_gstin)
    ]
    capped = len(invoices) > LIST_LIMIT
    invoices = invoices[:LIST_LIMIT]
    data = _load(invoices)
    warehouses = {}
    rows = []
    for i in invoices:
        d = data[i.name]
        route = (i.billing_address_gstin, i.company)
        if route not in warehouses:
            warehouses[route] = {w["name"] for w in receiving_warehouses(*route)}
        units = {}
        for l in d.lines:
            u = units.setdefault(l["uom"], {"uom": l["uom"], "qty": 0.0, "received": 0.0})
            u["qty"] = round(u["qty"] + l["qty"], 3)
            u["received"] = round(u["received"] + min(l["received"], l["qty"]), 3)
        rows.append({
            "name": i.name, "posting_date": i.posting_date, "customer_name": i.customer_name,
            "ship_to": i.shipping_address_name, "net_total": i.net_total, "grand_total": i.grand_total,
            "from_state": rules.state_name(i.company_gstin), "to_state": rules.state_name(i.billing_address_gstin),
            "vehicle_no": i.get("vehicle_no"), "days": (today - getdate(i.posting_date)).days,
            "status": rules.transfer_status(d.lines, d.receipts),
            "units": list(units.values()), "batches": len(d.lines),
            "receipts": [{"name": r.name, "docstatus": r.docstatus, "posting_date": r.posting_date} for r in d.receipts],
            "rolls_sent": len({r.key for r in d.sent}), "rolls_received": len({r.key for r in d.got}),
            "warnings": _warnings(i, d, warehouses[route]),
        })
    return {
        "from_gstin": from_gstin, "to_gstin": to_gstin, "from_date": start,
        "gstins": [_gstin_info(g) for g in own], "rows": rows, "capped": capped,
    }


def _get_invoice(name, ptype="read", for_update=False):
    doc = frappe.get_doc(SI, name)
    doc.check_permission("read")
    if doc.is_return or not rules.is_own_transfer(doc.company_gstin, doc.billing_address_gstin):
        frappe.throw(_("{0} is not a sale between our own GSTINs").format(name))
    if for_update:
        # Two people working on the same invoice: the second waits here, then
        # sees the first one's receipt / packing list.
        frappe.db.sql("SELECT name FROM `tabSales Invoice` WHERE name = %s FOR UPDATE", name)
    return doc


@frappe.whitelist()
def get_transfer(name):
    inv = _get_invoice(name)
    d = _load([inv])[inv.name]
    warehouses = {w["name"] for w in receiving_warehouses(inv.billing_address_gstin, inv.company)}
    sent, source = _expected_rolls(inv, d)
    received = {r.key: r.document_name for r in d.got}
    receipt_status = {r.name: r.docstatus for r in d.receipts}
    for line in d.lines:
        line_rolls = [r for r in d.sent if r.batch == line["batch"] and r.item_code == line["item_code"]]
        line["packed_rolls"] = len(line_rolls)
        line["packed_qty"] = round(sum(r.qty for r in line_rolls), 3)
        line["received_rolls"] = len({r.key for r in d.got if r.batch == line["batch"]})
    return {
        "invoice": {f: inv.get(f) for f in _invoice_fields()},
        "from": _gstin_info(inv.company_gstin), "to": _gstin_info(inv.billing_address_gstin),
        "status": rules.transfer_status(d.lines, d.receipts) if inv.docstatus == 1 else "",
        "lines": d.lines,
        "receipts": d.receipts,
        "warnings": _warnings(inv, d, warehouses),
        # rolls to tick on the receiving side; roll_source says where they come from
        "roll_source": source,
        "rolls": [{
            "key": r.key, "roll": r.roll, "batch": r.batch, "item_code": r.item_code, "uom": r.uom,
            "qty": r.qty, "roll_weight": r.roll_weight,
            "received_on": received.get(r.key, ""),
            "received_docstatus": receipt_status.get(received.get(r.key)),
        } for r in sent],
        "packing_lists": _list_summary(d.sent + d.got),
        "can_pack": _can_pack(),
        "can_receive": has_access(RECEIVE) and bool(frappe.has_permission(PR, "create")),
        "can_submit_receipt": has_access(RECEIVE) and bool(frappe.has_permission(PR, "submit")),
    }


def _list_summary(rows):
    out = {}
    for r in rows:
        s = out.setdefault(r.packing_list, {
            "name": r.packing_list, "document_type": r.document_type, "document_name": r.document_name,
            "batch": r.batch, "item_code": r.item_code, "uom": r.uom, "rolls": 0, "qty": 0.0,
        })
        s["rolls"] += 1
        s["qty"] = round(s["qty"] + r.qty, 3)
    return list(out.values())


# ── Rolls: where they come from ───────────────────────────────────────────

def _pick_list_rolls(stock_entry):
    """Rolls of the Roll Wise Pick List that moved the goods to the billing
    warehouse (Sales Invoice.stock_entry -> custom_roll_wise_pick_list)."""
    if not stock_entry or not frappe.get_meta("Stock Entry").has_field("custom_roll_wise_pick_list"):
        return None, []
    pick = frappe.db.get_value("Stock Entry", stock_entry, "custom_roll_wise_pick_list")
    if not pick:
        return None, []
    rows = frappe.get_all(
        "Roll Wise Pick Item", filters={"parent": pick, "parenttype": "Roll Wise Pick List", "roll_no": ["is", "set"]},
        fields=["roll_no", "item_code", "batch", "qty", "roll_weight", "uom"], order_by="idx asc")
    reports = _qi_reports(rows)
    real = _real_rolls(rows)
    out = {}
    for r in rows:
        is_roll = rules.roll_key(r.batch, r.roll_no) in real
        roll = _as_roll(frappe._dict(
            roll_record=r.roll_no if is_roll else "", qi_roll_no="" if is_roll else r.roll_no,
            qi_report="" if is_roll else reports.get(rules.roll_key(r.batch, r.roll_no), ""),
            item_code=r.item_code, batch=r.batch or "", uom=r.uom,
            roll_weight=r.roll_weight, total_qty=cint(r.qty) if _is_pcs(r.uom) else 0))
        out.setdefault(roll.key, roll)
    return pick, list(out.values())


def _real_rolls(rows):
    """Keys of rows whose number is a Roll record of the SAME batch. A Roll
    with that number but another batch is a different, unrelated roll."""
    nos = list({r.roll_no for r in rows if r.roll_no})
    if not nos:
        return set()
    fields = ["name", "batch"] + (["current_batch"] if frappe.get_meta("Roll").has_field("current_batch") else [])
    batches = {r.name: {r.batch, r.get("current_batch")} - {None, ""}
               for r in frappe.get_all("Roll", filters={"name": ["in", nos]}, fields=fields)}
    return {rules.roll_key(r.batch, r.roll_no) for r in rows if r.batch and r.batch in batches.get(r.roll_no, ())}


def _qi_reports(rows):
    out = {}
    nos = tuple({r.roll_no for r in rows if r.roll_no})
    batches = tuple({r.batch for r in rows if r.batch})
    if not nos or not batches:
        return out
    for child, parent in (("Roll Details", "QI Report Details"), ("CC Roll Details", "QI CC Report Details")):
        if not frappe.db.exists("DocType", parent):
            continue
        for r in frappe.db.sql(
            f"""SELECT q.name, q.batch_no, d.roll_no FROM `tab{child}` d JOIN `tab{parent}` q ON q.name = d.parent
            WHERE d.parenttype = %(p)s AND q.docstatus = 1 AND q.batch_no IN %(b)s AND d.roll_no IN %(r)s""",
            {"p": parent, "b": batches, "r": nos}, as_dict=True):
            out[rules.roll_key(r.batch_no, r.roll_no)] = r.name
    return out


def _suggested(inv):
    """(where from, rolls) for an invoice with no packing list of its own: the
    lists of the cancelled invoice it amends, else its pick list."""
    batches = {(r.batch_no or "") for r in inv.items}
    if inv.get("amended_from"):
        rolls = [r for r in _packing_rows([(SI, inv.amended_from)], docstatus=2) if r.batch in batches]
        if rolls:
            return inv.amended_from, list({r.key: r for r in rolls}.values())
    pick, rolls = _pick_list_rolls(inv.get("stock_entry"))
    return pick, [r for r in rolls if r.batch in batches]


def _expected_rolls(inv, data):
    if data.sent:
        return list({r.key: r for r in data.sent}.values()), "packing"
    source, rolls = _suggested(inv)
    return rolls, (source or "")


def _already_sent(rolls, gstin, invoice=None):
    """{roll key: invoice} for rolls this GSTIN has already sold on another
    invoice and hasn't received back since."""
    batches = tuple({r.batch for r in rolls if r.batch})
    if not batches:
        return {}
    keys = {r.key for r in rolls}
    rows = frappe.db.sql(
        """SELECT DISTINCT p.document_type, p.document_name, p.creation, IFNULL(i.batch, '') AS batch,
               IFNULL(NULLIF(i.roll_no, ''), i.qi_roll_no) AS roll, IFNULL(s.company_gstin, r.company_gstin) AS gstin
        FROM `tabRoll Packing List Item` i
        JOIN `tabRoll Packing List` p ON p.name = i.parent AND p.docstatus = 1
        LEFT JOIN `tabSales Invoice` s ON p.document_type = 'Sales Invoice' AND s.name = p.document_name
        LEFT JOIN `tabPurchase Receipt` r ON p.document_type = 'Purchase Receipt' AND r.name = p.document_name
        WHERE i.batch IN %(b)s AND p.document_type IN ('Sales Invoice', 'Purchase Receipt')
        ORDER BY p.creation ASC""", {"b": batches}, as_dict=True)
    last = {}
    for r in rows:
        key = rules.roll_key(r.batch, r.roll)
        if key in keys and r.gstin == gstin and r.document_name != invoice:
            last[key] = r
    return {k: r.document_name for k, r in last.items() if r.document_type == SI}


@frappe.whitelist()
def resolve_roll(value, batches=None, from_gstin=None, invoice=None):
    """A scanned sticker / typed roll number on the sending side -> the roll.
    batches (optional): the batches it may belong to."""
    require(SEND)
    return _resolve_roll(value, batches, from_gstin, invoice)


def _resolve_roll(value, batches=None, from_gstin=None, invoice=None):
    from pranera_roll.api.pick_order import _get_qi_roll

    _check_read()
    batches = frappe.parse_json(batches) if isinstance(batches, str) else (batches or [])
    no, batch, item = rules.parse_sticker(value)
    if not no:
        frappe.throw(_("This sticker has no roll number. Type the number printed on it."))

    record = None
    if frappe.db.exists("Roll", no):
        r = frappe.get_doc("Roll", no)
        roll_batch = r.get("current_batch") or r.batch
        roll_item = r.get("current_item") or r.item_code
        # Only when the sticker or the invoice says so: a bare number can also
        # be a QI roll with the same number.
        if roll_batch and (roll_batch == batch or roll_batch in batches or (item and roll_item == item)):
            record = _as_roll(frappe._dict(
                roll_record=r.name, qi_roll_no="", qi_report="", item_code=roll_item, batch=roll_batch,
                uom=r.stock_uom or "Kgs", roll_weight=flt(r.get("current_weight")) or flt(r.roll_weight),
                total_qty=cint(r.get("correct_qty")) or cint(r.total_qty)))
    if not record:
        q = _get_qi_roll(no, batch, batches or None)
        record = _as_roll(frappe._dict(
            roll_record="", qi_roll_no=no, qi_report=q.qi_report, item_code=q.item_code, batch=q.batch,
            uom=q.stock_uom, roll_weight=q.roll_weight, total_qty=cint(q.total_qty)))
    if batches and record.batch not in batches:
        frappe.throw(_("Roll {0} is batch {1}, which is not on this invoice").format(no, record.batch))
    if from_gstin:
        other = _already_sent([record], from_gstin, invoice).get(record.key)
        if other:
            frappe.throw(_("Roll {0} was already sold on {1}").format(no, other))
    return _roll_payload(record)


def _roll_payload(r):
    return {"key": r.key, "roll": r.roll, "source": r.source, "qi_report": r.qi_report or "",
            "item_code": r.item_code, "batch": r.batch, "uom": r.uom, "qty": r.qty,
            "roll_weight": r.roll_weight, "total_qty": cint(r.total_qty)}


def _parse_rolls(rolls):
    """Rolls sent by the page. Weights and pieces are taken from the QI report /
    Roll record / pick list again in _verify_rolls, never from the page."""
    rolls = frappe.parse_json(rolls) if isinstance(rolls, str) else (rolls or [])
    out = {}
    for r in rolls:
        r = frappe._dict(r)
        real = r.source == "Roll"
        roll = _as_roll(frappe._dict(
            roll_record=r.roll if real else "", qi_roll_no="" if real else r.roll, qi_report=r.qi_report or "",
            item_code=r.item_code, batch=r.batch or "", uom=r.uom,
            roll_weight=r.roll_weight, total_qty=cint(r.total_qty)))
        if not roll.roll or not roll.batch:
            frappe.throw(_("Roll {0} has no batch").format(roll.roll or "?"))
        out[roll.key] = roll
    return list(out.values())


def _verify_rolls(rolls, known=()):
    """Replaces each roll with the server's own record of it."""
    known = {r.key: r for r in known}
    return [known.get(r.key) or _as_roll(_from_payload(
        _resolve_roll(f"{r.item_code}#{r.batch}#{r.roll}", batches=[r.batch]))) for r in rolls]


def _from_payload(p):
    p = frappe._dict(p)
    real = p.source == "Roll"
    return p.update({"roll_record": p.roll if real else "", "qi_roll_no": "" if real else p.roll})


# ── Packing lists ─────────────────────────────────────────────────────────

def _can_pack():
    return has_access(SEND) and bool(frappe.has_permission(RPL, "create") or frappe.has_permission(SI, "create"))


def _make_packing_lists(document_type, document_name, transaction_type, rolls):
    """One submitted Roll Packing List per batch, linked to the document."""
    by_batch = {}
    for r in rolls:
        by_batch.setdefault((r.item_code, r.batch), []).append(r)
    names = []
    for (item_code, batch), group in by_batch.items():
        doc = frappe.new_doc(RPL)
        doc.update({
            "naming_series": "RPL/.####", "posting_date": nowdate(), "transaction_type": transaction_type,
            "document_type": document_type, "document_name": document_name,
            "total_roll_weight": round(sum(r.roll_weight for r in group), 3),
            "total_pcs_qty": sum(cint(r.total_qty) for r in group),
        })
        for r in group:
            doc.append("roll_packing_list_item", {
                "roll_no": r.roll_record or None, "qi_roll_no": r.qi_roll_no or None, "qi_report": r.qi_report or None,
                "item_code": item_code, "batch": batch, "uom": r.uom,
                "roll_weight": r.roll_weight, "total_qty": cint(r.total_qty),
            })
        # Floor users don't have rights on the doctype itself; the callers check
        # their right to the invoice / receipt instead.
        doc.flags.ignore_permissions = True
        doc.insert()
        doc.submit()
        names.append(doc.name)
    return names


@frappe.whitelist()
def get_suggested_rolls(name):
    require(SEND)
    inv = _get_invoice(name)
    source, rolls = _suggested(inv)
    packed = {r.key for r in _packing_rows([(SI, name)])}
    sent = _already_sent(rolls, inv.company_gstin, name)
    return {"source": source or "",
            "rolls": [_roll_payload(r) for r in rolls if r.key not in packed and r.key not in sent]}


@frappe.whitelist(methods=["POST"])
def add_packing_lists(name, rolls):
    """Links rolls to an invoice (draft or submitted)."""
    require(SEND)
    if not _can_pack():
        frappe.throw(_("You don't have permission to make packing lists"), frappe.PermissionError)
    inv = _get_invoice(name, for_update=True)
    if inv.docstatus == 2:
        frappe.throw(_("{0} is cancelled").format(name))
    rolls = _verify_rolls(_parse_rolls(rolls), known=_suggested(inv)[1])
    if not rolls:
        frappe.throw(_("Scan or load the rolls first"))
    existing = _packing_rows([(SI, name)])
    packed = {r.key for r in existing}
    again = [r.roll for r in rolls if r.key in packed]
    if again:
        frappe.throw(_("Already on a packing list of this invoice: {0}").format(", ".join(again)))
    sent = _already_sent(rolls, inv.company_gstin, name)
    if sent:
        frappe.throw(_("Already sold on another invoice: {0}").format(
            ", ".join(f"{k.split('|')[-1]} ({v})" for k, v in sent.items())))

    billed = {}
    for r in inv.items:
        k = (r.item_code, r.batch_no or "")
        billed[k] = billed.get(k, 0) + flt(r.stock_qty)
    totals = {}
    for r in existing + rolls:
        totals[(r.item_code, r.batch)] = totals.get((r.item_code, r.batch), 0) + r.qty
    for key, qty in totals.items():
        if key not in billed:
            frappe.throw(_("{0} batch {1} is not on invoice {2}").format(*key, name))
        if rules.over_packed(billed[key], qty):
            frappe.throw(_("Batch {0}: rolls total {1}, but the invoice has only {2}").format(
                key[1], round(qty, 3), round(billed[key], 3)))
    _make_packing_lists(SI, name, "Outward", rolls)
    return get_transfer(name)


@frappe.whitelist(methods=["POST"])
def cancel_packing_list(packing_list):
    """Takes a batch's rolls off an invoice. Not once any of them is received."""
    require(SEND)
    if not _can_pack():
        frappe.throw(_("You don't have permission to cancel packing lists"), frappe.PermissionError)
    doc = frappe.get_doc(RPL, packing_list)
    if doc.document_type != SI or doc.docstatus != 1:
        frappe.throw(_("{0} is not a packing list of a Sales Invoice").format(packing_list))
    inv = _get_invoice(doc.document_name, for_update=True)
    data = _load([inv])[inv.name]
    got = {r.key for r in data.got}
    taken = [r.roll for r in data.sent if r.packing_list == packing_list and r.key in got]
    if taken:
        frappe.throw(_("Rolls already received in {0}: {1}").format(
            rules.state_name(inv.billing_address_gstin), ", ".join(taken)))
    doc.flags.ignore_permissions = True
    doc.cancel()
    return get_transfer(inv.name)


# ── Sending: draft Sales Invoice from rolls ───────────────────────────────

@frappe.whitelist()
def get_sell_options(from_gstin, to_gstin):
    """Customers standing for the receiving GSTIN, their addresses, and what
    the last invoice to each one used."""
    require(SEND)
    _check_read()
    if not rules.is_own_transfer(from_gstin, to_gstin):
        frappe.throw(_("Pick two different GSTINs of our own company"))
    addresses = frappe.db.sql(
        """SELECT dl.link_name AS customer, c.customer_name, a.name, a.address_type, a.city
        FROM `tabDynamic Link` dl JOIN `tabAddress` a ON a.name = dl.parent
        JOIN `tabCustomer` c ON c.name = dl.link_name
        WHERE dl.parenttype = 'Address' AND dl.link_doctype = 'Customer' AND a.gstin = %s
          AND a.disabled = 0 AND c.disabled = 0
        ORDER BY c.customer_name, a.address_type, a.name""", to_gstin, as_dict=True)
    customers = {}
    for a in addresses:
        c = customers.setdefault(a.customer, {"name": a.customer, "customer_name": a.customer_name, "addresses": []})
        c["addresses"].append({"name": a.name, "type": a.address_type, "city": a.city or ""})
    for c in customers.values():
        last = _last_sale(from_gstin, to_gstin, c["name"])
        c["last"] = {k: last.get(k) for k in ("name", "posting_date", "customer_address", "shipping_address_name",
                                              "purchase_by", "purchaser_mobile_no")} if last else None
    rows = sorted(customers.values(), key=lambda c: str((c["last"] or {}).get("posting_date") or ""), reverse=True)
    return {"customers": rows, "can_create": bool(frappe.has_permission(SI, "create"))}


def _last_sale(from_gstin, to_gstin, customer=None):
    """Latest submitted fabric invoice on the route - company address, price
    list and sales type are carried over from it."""
    filters = {"docstatus": 1, "is_return": 0, "update_stock": 1,
               "company_gstin": from_gstin, "billing_address_gstin": to_gstin}
    if customer:
        filters["customer"] = customer
    prefix = rules.sales_series_prefix(from_gstin, to_gstin)
    fields = ["name", "posting_date", "company", "company_address", "customer_address", "shipping_address_name",
              "selling_price_list"]
    fields += [f for f in ("sales_type", "purchase_by", "purchaser_mobile_no") if frappe.get_meta(SI).has_field(f)]
    for f in ([dict(filters, naming_series=["like", f"{prefix}%"])] if prefix else []) + [filters]:
        rows = frappe.get_all(SI, filters=f, fields=fields, order_by="posting_date desc, creation desc", limit=1)
        if rows:
            return rows[0]
    return None


@frappe.whitelist()
def search_pick_transfers(txt=None):
    """Submitted transfers made from a pick list, newest first."""
    require(SEND)
    _check_read()
    if not frappe.get_meta("Stock Entry").has_field("custom_roll_wise_pick_list"):
        return []
    filters = {"docstatus": 1, "purpose": "Material Transfer", "custom_roll_wise_pick_list": ["is", "set"]}
    or_filters = None
    if txt:
        like = ["like", f"%{txt.strip()}%"]
        or_filters = {"name": like, "custom_roll_wise_pick_list": like}
    return frappe.get_all("Stock Entry", filters=filters, or_filters=or_filters, order_by="creation desc", limit=25,
                          fields=["name", "custom_roll_wise_pick_list as pick_list", "posting_date", "to_warehouse"])


@frappe.whitelist()
def get_pick_transfer(stock_entry, from_gstin=None):
    """Rolls that a pick-list transfer moved, and the warehouse they're in."""
    require(SEND)
    _check_read()
    row = frappe.db.get_value("Stock Entry", stock_entry, ["name", "docstatus"], as_dict=True)
    if not row or row.docstatus != 1:
        frappe.throw(_("Stock Entry {0} is not submitted").format(stock_entry))
    warehouses = frappe.get_all("Stock Entry Detail", filters={"parent": stock_entry, "t_warehouse": ["is", "set"]},
                                pluck="t_warehouse", distinct=True)
    if len(warehouses) != 1:
        frappe.throw(_("{0} moved goods into {1} warehouses; it must be one").format(stock_entry, len(warehouses)))
    pick, rolls = _pick_list_rolls(stock_entry)
    if not rolls:
        frappe.throw(_("{0} has no roll-wise pick list").format(stock_entry))
    sent = _already_sent(rolls, from_gstin) if from_gstin else {}
    return {"stock_entry": stock_entry, "pick_list": pick, "warehouse": warehouses[0],
            "rolls": [_roll_payload(r) for r in rolls if r.key not in sent],
            "already_sold": sent, "invoice": _invoice_of_transfer(stock_entry)}


def _invoice_of_transfer(stock_entry):
    if not frappe.get_meta(SI).has_field("stock_entry"):
        return None
    return frappe.db.get_value(SI, {"stock_entry": stock_entry, "docstatus": ["<", 2], "is_return": 0}, "name")


@frappe.whitelist(methods=["POST"])
def create_sales_invoice(from_gstin, to_gstin, customer, customer_address, warehouse, rolls,
                         shipping_address=None, stock_entry=None, purchase_by=None, purchaser_mobile_no=None):
    """Draft Sales Invoice, one row per batch, plus its packing lists."""
    require(SEND)
    frappe.has_permission(SI, "create", throw=True)
    if not rules.is_own_transfer(from_gstin, to_gstin):
        frappe.throw(_("Pick two different GSTINs of our own company"))
    if frappe.db.get_value("Address", customer_address, "gstin") != to_gstin:
        frappe.throw(_("Billing address {0} does not have GSTIN {1}").format(customer_address, to_gstin))
    if stock_entry:
        # Serialises two people billing the same transfer.
        frappe.db.sql("SELECT name FROM `tabStock Entry` WHERE name = %s FOR UPDATE", stock_entry)
        other = _invoice_of_transfer(stock_entry)
        if other:
            frappe.throw(_("{0} is already billed on {1}").format(stock_entry, other))
    rolls = _verify_rolls(_parse_rolls(rolls), known=_pick_list_rolls(stock_entry)[1])
    if not rolls:
        frappe.throw(_("Scan or load the rolls first"))
    sent = _already_sent(rolls, from_gstin)
    if sent:
        frappe.throw(_("Already sold: {0}").format(
            ", ".join(f"{k.split('|')[-1]} ({v})" for k, v in sent.items())))

    company = frappe.db.get_value("Warehouse", warehouse, "company")
    last = _last_sale(from_gstin, to_gstin, customer) or _last_sale(from_gstin, to_gstin) or frappe._dict()
    company_address = last.get("company_address") or _company_address(from_gstin, company)

    lines = _batch_lines(rolls, warehouse)

    doc = frappe.new_doc(SI)
    meta = doc.meta
    doc.update({
        "naming_series": _series(SI, rules.sales_series_prefix(from_gstin, to_gstin), _route_label(from_gstin, to_gstin)),
        "company": company, "customer": customer, "posting_date": nowdate(), "update_stock": 1,
        "company_address": company_address, "customer_address": customer_address,
        "shipping_address_name": shipping_address or customer_address,
        "taxes_and_charges": _tax_template("Sales Taxes and Charges Template", from_gstin, company),
        "ignore_pricing_rule": 1,
    })
    if last.get("selling_price_list"):
        doc.selling_price_list = last.selling_price_list
    for f, v in {"sales_type": "Internal", "stock_entry": stock_entry, "purchase_by": purchase_by,
                 "purchaser_mobile_no": purchaser_mobile_no, "no_of_boxes_or_rolls": str(len(rolls)),
                 "total_quantity": sum(l["qty"] for l in lines)}.items():
        if v and meta.has_field(f):
            doc.set(f, v)
    for line in lines:
        doc.append("items", line)
    doc.set("taxes", _template_rows("Sales Taxes and Charges Template", doc.taxes_and_charges))
    doc.run_method("set_missing_values")
    _fill_sales_team(doc)
    doc.insert()
    _make_packing_lists(SI, doc.name, "Outward", rolls)
    return {"name": doc.name, "rolls": len(rolls), "grand_total": doc.grand_total,
            "no_rate": [d.item_code for d in doc.items if not flt(d.rate)],
            "no_tax": not flt(doc.total_taxes_and_charges)}


def _fill_sales_team(doc):
    """The customer's sales team. Only the invoice form copies it (in the
    browser); set_missing_values doesn't, and this site requires it."""
    field = doc.meta.get_field("sales_team")
    if not field or doc.get("sales_team"):
        return
    for r in frappe.get_cached_doc("Customer", doc.customer).get("sales_team") or []:
        doc.append("sales_team", {"sales_person": r.sales_person, "allocated_percentage": r.allocated_percentage,
                                  "commission_rate": r.commission_rate})
    if field.reqd and not doc.get("sales_team"):
        frappe.throw(_("Customer {0} has no sales person. Add one to its Sales Team in ERPNext first.").format(
            doc.customer))


def _batch_lines(rolls, warehouse):
    """Invoice rows, one per batch. Stops if the warehouse has less than the rolls weigh."""
    from pranera_roll.api.outward_request import _batch_balances

    totals = {}
    for r in rolls:
        t = totals.setdefault((r.item_code, r.batch), frappe._dict(qty=0.0, rolls=0, uoms=set()))
        t.qty, t.rolls = round(t.qty + r.qty, 3), t.rolls + 1
        t.uoms.add("Pcs" if _is_pcs(r.uom) else "Kgs")
    stock = {b.batch: b.qty for b in _batch_balances([k[1] for k in totals]) if b.warehouse == warehouse}
    count_rolls = frappe.get_meta("Sales Invoice Item").has_field("no_of_rolls")
    lines = []
    for (item_code, batch), t in totals.items():
        uom = frappe.get_cached_value("Item", item_code, "stock_uom")
        if t.uoms != {"Pcs" if _is_pcs(uom) else "Kgs"}:
            frappe.throw(_("{0} is kept in {1}, but its rolls are in {2}").format(
                item_code, uom, ", ".join(sorted(t.uoms))))
        available = flt(stock.get(batch))
        if t.qty > available + rules.QTY_EPSILON:
            frappe.throw(_("Batch {0}: rolls total {1} {2}, but {3} has only {4}").format(
                batch, t.qty, uom, warehouse, available))
        line = {
            "item_code": item_code, "qty": t.qty, "uom": uom, "stock_uom": uom,
            "conversion_factor": 1, "warehouse": warehouse, "batch_no": batch, "use_serial_batch_fields": 1,
        }
        if count_rolls:
            line["no_of_rolls"] = t.rolls
        lines.append(line)
    return lines


def _template_rows(doctype, name):
    """Rows of a tax template. Read directly: ERPNext's own helper wants rights on
    the template master, which floor users don't have."""
    from frappe.model import child_table_fields, default_fields
    skip = {*default_fields, *child_table_fields}
    return [{k: v for k, v in row.as_dict().items() if k not in skip}
            for row in frappe.get_cached_doc(doctype, name).taxes]


def _company_address(gstin, company):
    rows = frappe.db.sql(
        """SELECT a.name FROM `tabAddress` a JOIN `tabDynamic Link` dl ON dl.parent = a.name
        WHERE dl.parenttype = 'Address' AND dl.link_doctype = 'Company' AND dl.link_name = %s
          AND a.gstin = %s AND a.is_your_company_address = 1 AND a.disabled = 0
        ORDER BY a.address_type = 'Billing' DESC, a.creation LIMIT 1""", (company, gstin))
    if not rows:
        frappe.throw(_("No company address with GSTIN {0}").format(gstin))
    return rows[0][0]


# ── Receiving: Purchase Receipt against the invoice ───────────────────────

def _supplier_for(from_gstin, to_gstin, company):
    """Supplier standing for the sending GSTIN: the one on the last submitted
    receipt of this route, else on any receipt from that GSTIN to one of ours."""
    base = {"docstatus": 1, "is_return": 0, "company": company, "supplier_gstin": from_gstin}
    for extra in ({"company_gstin": to_gstin}, {"company_gstin": ["in", _own_gstins()]}):
        rows = frappe.get_all(
            PR, filters={**base, **extra}, order_by="posting_date desc, creation desc", limit=1,
            fields=["supplier", "supplier_address", "received_at"] if frappe.get_meta(PR).has_field("received_at")
            else ["supplier", "supplier_address"])
        if rows:
            return rows[0]
    rows = frappe.db.sql(
        """SELECT s.name AS supplier, a.name AS supplier_address FROM `tabAddress` a
        JOIN `tabDynamic Link` dl ON dl.parent = a.name AND dl.parenttype = 'Address' AND dl.link_doctype = 'Supplier'
        JOIN `tabSupplier` s ON s.name = dl.link_name
        WHERE a.gstin = %s AND a.disabled = 0 AND s.disabled = 0 LIMIT 2""", from_gstin, as_dict=True)
    if len(rows) != 1:
        frappe.throw(_("Can't tell which Supplier stands for GSTIN {0}. Make the first receipt of this route in "
                       "ERPNext; later ones will use the same supplier.").format(from_gstin))
    return rows[0]


@frappe.whitelist()
def get_receipt_defaults(name):
    require(RECEIVE)
    inv = _get_invoice(name)
    supplier = _supplier_for(inv.company_gstin, inv.billing_address_gstin, inv.company)
    field = frappe.get_meta(PR).get_field("received_at")
    return {
        "supplier": supplier.supplier,
        "warehouses": receiving_warehouses(inv.billing_address_gstin, inv.company),
        "received_at": supplier.get("received_at") or "",
        "received_at_options": [o for o in (field.options or "").split("\n") if o] if field else [],
        "ship_to": inv.shipping_address_name or "",
    }


@frappe.whitelist(methods=["POST"])
def create_receipt(name, warehouse, rolls=None, quantities=None, received_at=None, submit=0):
    """Purchase Receipt for what arrived.

    rolls       roll keys ticked on the page (batches that have a roll list)
    quantities  [{item_code, batch, qty}] for lines without rolls
    Rates and tax come from the invoice; can be repeated for a part delivery."""
    require(RECEIVE)
    frappe.has_permission(PR, "create", throw=True)
    inv = _get_invoice(name, for_update=True)
    if inv.docstatus != 1:
        frappe.throw(_("{0} is not submitted yet").format(name))
    allowed = {w["name"] for w in receiving_warehouses(inv.billing_address_gstin, inv.company)}
    if warehouse not in allowed:
        frappe.throw(_("{0} is not a {1} warehouse. Give the warehouse an Address with GSTIN {2} (or set the state on "
                       "its Building) if it should be.").format(
                           warehouse, rules.state_name(inv.billing_address_gstin), inv.billing_address_gstin))

    data = _load([inv])[inv.name]
    expected, _source = _expected_rolls(inv, data)
    done = {r.key for r in data.got}
    open_rolls = {r.key: r for r in expected if r.key not in done}
    keys = set(frappe.parse_json(rolls) if isinstance(rolls, str) else (rolls or []))
    unknown = keys - set(open_rolls)
    if unknown:
        frappe.throw(_("Not open on this invoice (already received, or never sent): {0}").format(
            ", ".join(sorted(k.split("|")[-1] for k in unknown))))
    ticked = [open_rolls[k] for k in open_rolls if k in keys]
    typed = {}
    for q in (frappe.parse_json(quantities) if isinstance(quantities, str) else (quantities or [])):
        typed[(q.get("item_code"), q.get("batch") or "")] = flt(q.get("qty"))

    receive = []
    for line in data.lines:
        key = (line["item_code"], line["batch"])
        has_rolls = any(r.item_code == key[0] and r.batch == key[1] for r in expected)
        if has_rolls:
            of_line = [r for r in open_rolls.values() if (r.item_code, r.batch) == key]
            mine = [r for r in ticked if (r.item_code, r.batch) == key]
            if not mine:
                continue
            qty = rules.receipt_qty(line["balance"], sum(r.qty for r in of_line), sum(r.qty for r in mine),
                                    len(mine) == len(of_line))
            if qty <= 0:
                frappe.throw(_("Batch {0} is already fully received").format(key[1]))
        else:
            qty = typed.get(key, 0)
            if qty > line["balance"] + rules.QTY_EPSILON:
                frappe.throw(_("{0} {1}: only {2} is still open").format(key[0], key[1], line["balance"]))
        if qty > 0:
            receive.append((line, qty))
    if not receive:
        frappe.throw(_("Scan at least one roll, or enter a quantity"))

    doc = _build_receipt(inv, warehouse, receive, received_at, len(ticked))
    doc.insert()
    if flt(inv.total_taxes_and_charges) > 0 and flt(doc.total_taxes_and_charges) == 0:
        frappe.throw(_("The receipt came out without GST although {0} charged it. Check tax template {1}.").format(
            name, doc.taxes_and_charges))
    lists = _make_packing_lists(PR, doc.name, "Inward", ticked) if ticked else []
    if cint(submit):
        doc.submit()
    return {"name": doc.name, "docstatus": doc.docstatus, "rolls": len(ticked), "packing_lists": lists,
            "transfer": get_transfer(name)}


def _build_receipt(inv, warehouse, receive, received_at, roll_count):
    to_gstin = inv.billing_address_gstin
    supplier = _supplier_for(inv.company_gstin, to_gstin, inv.company)
    billing_address = _company_address(to_gstin, inv.company)
    source = {}
    for r in inv.items:
        source.setdefault((r.item_code, r.batch_no or ""), r)

    doc = frappe.new_doc(PR)
    doc.update({
        "naming_series": _series(PR, rules.receipt_series_prefix(inv.company_gstin, to_gstin),
                                 _route_label(inv.company_gstin, to_gstin)),
        "company": inv.company, "supplier": supplier.supplier, "supplier_address": supplier.supplier_address,
        "billing_address": billing_address, "shipping_address": billing_address,
        "posting_date": nowdate(), "sales_invoice": inv.name, "supplier_delivery_note": inv.name,
        "set_warehouse": warehouse, "ignore_pricing_rule": 1,
        "currency": inv.currency, "conversion_rate": inv.conversion_rate,
        "taxes_and_charges": _tax_template("Purchase Taxes and Charges Template", to_gstin, inv.company),
    })
    for f, v in {"received_at": received_at or supplier.get("received_at"), "submitted_by": frappe.session.user,
                 "quantity": round(sum(q for _l, q in receive), 3),
                 "countable_uom": "Rolls" if roll_count else None,
                 "no_of_countable_units": str(roll_count) if roll_count else None,
                 "vehicle_no": inv.get("vehicle_no")}.items():
        if v and doc.meta.has_field(f):
            doc.set(f, v)
    for line, qty in receive:
        r = source[(line["item_code"], line["batch"])]
        row = {
            "item_code": r.item_code, "item_name": r.item_name, "description": r.description,
            "qty": qty, "received_qty": qty, "uom": r.stock_uom, "stock_uom": r.stock_uom, "conversion_factor": 1,
            "warehouse": warehouse, "item_tax_template": r.item_tax_template,
            # taxable value per stock unit, i.e. after any invoice discount
            "rate": flt(r.net_rate) / (flt(r.conversion_factor) or 1),
            "price_list_rate": flt(r.net_rate) / (flt(r.conversion_factor) or 1),
        }
        if r.get("gst_hsn_code"):
            row["gst_hsn_code"] = r.gst_hsn_code
        if r.batch_no:
            row.update({"batch_no": r.batch_no, "use_serial_batch_fields": 1})
        doc.append("items", row)
    doc.set("taxes", _template_rows("Purchase Taxes and Charges Template", doc.taxes_and_charges))
    return doc
