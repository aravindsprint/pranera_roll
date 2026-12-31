"""
pranera_roll/api/roll_stock.py
Whitelisted methods behind the roll-app "Roll Stock" and "Roll Count" pages of
a state that sells to customers (Maharashtra).

Stock     quantities are the Stock Ledger's; the rolls shown under them are
          those the packing lists say are in hand (customer_sale._positions).
          The difference is shown, never hidden: fabric not counted yet, or
          sold in ERPNext without a packing list.

Count     for rolls received before receipts had roll lists. A saved count is
          one submitted Roll Packing List per batch, Inward, linked to the
          Warehouse. It never changes stock quantities. From then on those
          rolls are in hand like received ones, and rolls of a counted batch
          that were not counted can't be sold.
"""
import frappe
from frappe import _
from frappe.utils import flt

from pranera_roll import gstin_rules as rules
from pranera_roll.access import CUSTOMER, RECEIVE, SEND, has_access, require
from pranera_roll.api import customer_sale as cs
from pranera_roll.api import gstin_transfer as gt

RPL = gt.RPL


def _ledger(warehouses):
    """Positive balances: [{warehouse, item_code, batch, qty}], batch "" when none."""
    if not warehouses:
        return []
    return frappe.db.sql(
        """SELECT sle.warehouse, sle.item_code, COALESCE(sbe.batch_no, sle.batch_no, '') AS batch,
               SUM(COALESCE(sbe.qty, sle.actual_qty)) AS qty
        FROM `tabStock Ledger Entry` sle
        LEFT JOIN `tabSerial and Batch Entry` sbe ON sbe.parent = sle.serial_and_batch_bundle
        WHERE sle.warehouse IN %(w)s AND sle.is_cancelled = 0
        GROUP BY sle.warehouse, sle.item_code, batch HAVING qty > %(eps)s""",
        {"w": tuple(warehouses), "eps": 0.001}, as_dict=True)


@frappe.whitelist()
def get_stock(gstin=None):
    require(SEND, RECEIVE, CUSTOMER)
    sellers = cs._sellers()
    gstin = gstin or (sellers[0] if sellers else "")
    if gstin not in sellers:
        frappe.throw(_("Roll stock of GSTIN {0} is not set up in the app").format(gstin or "?"))
    warehouses = [w["name"] for w in cs._warehouses(gstin)]
    ledger = _ledger(warehouses)
    stock = {}
    for b in ledger:
        if b.batch:
            stock.setdefault(b.batch, {})[b.warehouse] = flt(b.qty)
    in_hand = [r for r in cs._positions(gstin).values() if rules.roll_state(r) == "in hand"]
    placed, gone = rules.place_rolls(in_hand, stock)
    items = {i.name: i for i in frappe.get_all(
        "Item", filters={"name": ["in", list({b.item_code for b in ledger}) or [""]]},
        fields=["name", "item_name", "stock_uom"])}
    rows, loose = [], []
    for b in sorted(ledger, key=lambda x: (x.item_code, x.batch, x.warehouse)):
        item = items.get(b.item_code) or frappe._dict()
        row = {"warehouse": b.warehouse, "item_code": b.item_code, "item_name": item.item_name or "",
               "uom": item.stock_uom or "", "qty": round(flt(b.qty), 3)}
        if not b.batch:
            loose.append(row)
            continue
        rolls = placed.get((b.warehouse, b.batch), [])
        known = round(sum(r.qty for r in rolls), 3)
        rows.append({**row, "batch": b.batch, "roll_qty": known, "unmatched": round(row["qty"] - known, 3),
                     "rolls": [_roll(r) for r in sorted(rolls, key=lambda r: str(r.roll))]})
    return {
        "sellers": [gt._gstin_info(g) for g in sellers], "gstin": gstin, "warehouses": warehouses,
        "rows": rows, "loose": loose,
        # in hand by the lists, but the ledger has none of the batch left
        "gone": [{**_roll(r), "batch": r.batch, "item_code": r.item_code} for r in gone],
        "can_count": has_access(RECEIVE),
    }


def _roll(r):
    return {"key": r.key, "roll": r.roll, "qty": r.qty, "uom": r.uom,
            "counted": r.document_type == "Warehouse", "document": r.document_name}


# ── Count ─────────────────────────────────────────────────────────────────

@frappe.whitelist()
def get_count_options(gstin=None):
    """Warehouses to count, and the counts saved so far."""
    require(RECEIVE)
    sellers = cs._sellers()
    gstin = gstin or (sellers[0] if sellers else "")
    warehouses = [w["name"] for w in cs._warehouses(gstin)] if gstin in sellers else []
    lists = frappe.get_all(RPL, filters={
        "docstatus": 1, "document_type": "Warehouse", "transaction_type": "Inward",
        "document_name": ["in", warehouses or [""]]},
        fields=["name", "document_name as warehouse", "creation", "owner", "total_roll_weight", "total_pcs_qty"],
        order_by="creation desc", limit_page_length=0)
    rolls = {}
    for r in gt._packing_rows([("Warehouse", w) for w in warehouses]):
        rolls.setdefault(r.packing_list, []).append(r)
    for l in lists:
        mine = rolls.get(l.name, [])
        l.update({"rolls": len(mine), "batch": mine[0].batch if mine else "",
                  "item_code": mine[0].item_code if mine else ""})
    return {"gstin": gstin, "state": rules.state_name(gstin), "warehouses": warehouses, "lists": lists}


@frappe.whitelist()
def check_roll(value, gstin, warehouse):
    """One scan while counting."""
    require(RECEIVE)
    cs._check_place(gstin, warehouse)
    roll = _countable(value, cs._positions(gstin), warehouse, {})
    return gt._roll_payload(roll)


def _countable(value, positions, warehouse, seen):
    """A roll no list knows about, of a batch in stock here; else why not."""
    from pranera_roll.api.pick_order import _repack_related_batches

    def in_stock(batch):
        if batch not in seen:
            seen[batch] = batch in cs._stock([batch], warehouse)
        return seen[batch]

    def refuse(r, no):
        state = rules.roll_state(r)
        if state == "sold":
            frappe.throw(_("Roll {0} is on invoice {1}. If it is really here, that invoice is wrong or it was "
                           "returned.").format(no, r.document_name))
        if state == "draft":
            frappe.throw(_("Roll {0} is on receipt {1}. Submit that receipt instead of counting the roll.").format(
                no, r.document_name))
        if r.document_type == "Warehouse":
            frappe.throw(_("Roll {0} is already counted, in {1}").format(no, r.document_name))
        frappe.throw(_("Roll {0} needs no counting: it is on receipt {1}").format(no, r.document_name))

    no, batch, item = rules.parse_sticker(value)
    if not no:
        frappe.throw(_("This sticker has no roll number. Type the number printed on it."))
    hits = [r for r in positions.values() if str(r.roll).lower() == no.lower()]
    related = _repack_related_batches(batch) if batch and hits and all(r.batch != batch for r in hits) else ()
    known, ambiguous = rules.pick_roll(hits, batch, item, related)
    if ambiguous:
        frappe.throw(_("Roll {0} is in more than one batch. Scan its sticker.").format(no))
    if known:
        refuse(known, no)
    roll = cs._from_report(value, no, warehouse, in_stock)
    if roll.key in positions:
        refuse(positions[roll.key], no)
    return roll


@frappe.whitelist(methods=["POST"])
def save_count(gstin, warehouse, rolls):
    """Records counted rolls. Every roll is looked up again; a batch's rolls may
    not weigh more than its stock in this warehouse."""
    require(RECEIVE)
    cs._check_place(gstin, warehouse)
    asked = gt._parse_rolls(rolls)
    if not asked:
        frappe.throw(_("Scan the rolls first"))
    cs._lock_batches({r.batch for r in asked})
    positions, seen, found = cs._positions(gstin), {}, {}
    for r in asked:
        roll = _countable(f"{r.item_code}#{r.batch}#{r.roll}", positions, warehouse, seen)
        found[roll.key] = roll
    rolls = list(found.values())

    batches = {r.batch for r in rolls}
    stock = cs._stock(batches, warehouse)
    total = {}
    for r in [*rolls, *(p for p in positions.values() if p.batch in batches and p.location == warehouse
                        and rules.roll_state(p) == "in hand")]:
        total[r.batch] = round(total.get(r.batch, 0) + r.qty, 3)
    for b in sorted(batches):
        if rules.over_packed(stock.get(b, 0), total[b]):
            frappe.throw(_("Batch {0}: the rolls add up to {1}, but ERPNext has only {2} in {3}. Correct the stock in "
                           "ERPNext, or check whether some rolls belong to another warehouse.").format(
                               b, total[b], stock.get(b, 0), warehouse))
    lists = gt._make_packing_lists("Warehouse", warehouse, "Inward", rolls)
    for r in rolls:
        if r.roll_record:
            frappe.db.set_value("Roll", r.roll_record, "warehouse", warehouse)
    return {"rolls": len(rolls), "lists": lists}


@frappe.whitelist(methods=["POST"])
def undo_count(packing_list, gstin):
    """Takes back one saved batch, as long as none of its rolls was sold."""
    require(RECEIVE)
    doc = frappe.get_doc(RPL, packing_list)
    if doc.document_type != "Warehouse" or doc.docstatus != 1:
        frappe.throw(_("{0} is not a saved roll count").format(packing_list))
    cs._check_place(gstin, doc.document_name)
    cs._lock_batches({r.batch for r in doc.roll_packing_list_item if r.batch})
    positions = cs._positions(gstin)
    moved = [r for r in gt._packing_rows([("Warehouse", doc.document_name)]) if r.packing_list == packing_list
             and (positions.get(r.key) or r).packing_list != packing_list]
    if moved:
        frappe.throw(_("These rolls were sold since: {0}").format(", ".join(r.roll for r in moved)))
    doc.flags.ignore_permissions = True
    doc.cancel()
    return {"cancelled": packing_list}
