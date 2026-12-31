"""
pranera_roll/gstin_transfer_events.py

Keeps the packing lists of a GSTIN transfer in step with their document.

A submitted Roll Packing List that points at an invoice / receipt would stop
that document from being cancelled or deleted ("linked with ..."). Invoices to
Maharashtra are cancelled and amended regularly, so the lists are cancelled
with their document. An amended invoice offers the same rolls again
(api/gstin_transfer._suggested).

Invoices to customers made in the app (api/customer_sale.py) work the same,
except that an amended one gets its lists back by itself.

Receipts are only touched when they name a sales_invoice between our GSTINs.
"""
import frappe

from pranera_roll.gstin_rules import is_own_transfer, over_packed

RPL = "Roll Packing List"


def _is_transfer(doc):
    if doc.doctype == "Sales Invoice":
        return is_own_transfer(doc.get("company_gstin"), doc.get("billing_address_gstin"))
    return bool(doc.get("sales_invoice")) and is_own_transfer(doc.get("supplier_gstin"), doc.get("company_gstin"))


def _lists(doc):
    return frappe.get_all(RPL, filters={
        "document_type": doc.doctype, "document_name": doc.name, "docstatus": 1,
        "transaction_type": "Outward" if doc.doctype == "Sales Invoice" else "Inward",
    }, pluck="name")


def cancel_packing_lists(doc, method=None):
    # Invoices: any outward list, whoever the customer is
    if doc.doctype != "Sales Invoice" and not _is_transfer(doc):
        return
    for name in _lists(doc):
        rpl = frappe.get_doc(RPL, name)
        rpl.flags.ignore_permissions = True
        rpl.cancel()


def on_receipt_submit(doc, method=None):
    """Rolls that are Roll records now stand in the receiving warehouse."""
    if not _is_transfer(doc):
        return
    warehouse = {r.batch_no: r.warehouse for r in doc.items if r.batch_no}
    lists = _lists(doc)
    if not lists:
        return
    for r in frappe.get_all("Roll Packing List Item", filters={
            "parent": ["in", lists], "parenttype": RPL, "roll_no": ["is", "set"]}, fields=["roll_no", "batch"]):
        if warehouse.get(r.batch):
            frappe.db.set_value("Roll", r.roll_no, "warehouse", warehouse[r.batch])


def relink_amended_sale(doc, method=None):
    """Amended invoice to a customer: the rolls of the cancelled one go on it
    again, except batches no longer on it, or now billed for less than the
    rolls weigh, and rolls sold elsewhere since."""
    if not doc.get("amended_from") or doc.get("is_return") or _is_transfer(doc):
        return
    from pranera_roll.api import gstin_transfer as gt

    old = {r.key: r for r in gt._packing_rows([(doc.doctype, doc.amended_from)], docstatus=2)}
    if not old:
        return
    sold = gt._already_sent(list(old.values()), doc.company_gstin, doc.name)
    billed, packed = {}, {}
    for r in doc.items:
        k = (r.item_code, r.batch_no or "")
        billed[k] = billed.get(k, 0) + (r.stock_qty or r.qty or 0)
    rolls = [r for r in old.values() if r.key not in sold]
    for r in rolls:
        packed[(r.item_code, r.batch)] = packed.get((r.item_code, r.batch), 0) + r.qty
    keep = [r for r in rolls if (r.item_code, r.batch) in billed
            and not over_packed(billed[(r.item_code, r.batch)], packed[(r.item_code, r.batch)])]
    if keep:
        gt._make_packing_lists(doc.doctype, doc.name, "Outward", keep)
    if len(keep) < len(old):
        frappe.msgprint(frappe._("{0} of {1} rolls of {2} were linked to this invoice. The others were sold "
                                 "elsewhere, or their batch was removed or reduced.").format(
                                     len(keep), len(old), doc.amended_from))
