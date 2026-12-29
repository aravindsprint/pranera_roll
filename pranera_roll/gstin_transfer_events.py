"""
pranera_roll/gstin_transfer_events.py

Keeps the packing lists of a GSTIN transfer in step with their document.

A submitted Roll Packing List that points at an invoice / receipt would stop
that document from being cancelled or deleted ("linked with ..."). Invoices to
Maharashtra are cancelled and amended regularly, so the lists are cancelled
with their document. An amended invoice offers the same rolls again
(api/gstin_transfer._suggested).

Only touches lists of invoices between our own GSTINs and of receipts that
name a sales_invoice; every other document returns at once.
"""
import frappe

from pranera_roll.gstin_rules import is_own_transfer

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
    if not _is_transfer(doc):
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
