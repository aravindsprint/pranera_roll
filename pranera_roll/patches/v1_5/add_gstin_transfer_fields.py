"""
pranera_roll/patches/v1_5/add_gstin_transfer_fields.py

GSTIN Transfer (Tamil Nadu invoice -> Maharashtra receipt).

Roll Packing List Item.qi_roll_no / qi_report: finished rolls are numbered by
the QI reports, not by the Roll doctype, and the two numberings overlap (QI
roll 213908 is finished white fabric; Roll 213908 is a greige roll of another
item). `roll_no` is a Link to Roll, so a QI roll number there would point at
the wrong roll. QI rolls go into qi_roll_no and roll_no stays empty; rolls
that really are Roll records keep using roll_no.

Purchase Receipt.sales_invoice already exists on erp.pranera.in (it's how
receipts name the invoice they're for); it is created only where it's missing.

Idempotent. Custom Fields, since both doctypes belong to other apps.
"""
import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
    fields = {}
    if not frappe.get_meta("Purchase Receipt").has_field("sales_invoice"):
        fields["Purchase Receipt"] = [{
            "fieldname": "sales_invoice", "label": "Sales Invoice", "fieldtype": "Link",
            "options": "Sales Invoice", "insert_after": "supplier_delivery_note",
        }]
    if frappe.db.exists("DocType", "Roll Packing List Item"):
        fields["Roll Packing List Item"] = [
            {"fieldname": "qi_roll_no", "label": "QI Roll No", "fieldtype": "Data",
             "insert_after": "roll_no", "in_list_view": 1, "read_only": 1,
             "description": "Finished roll number from the QI report (not a Roll record)"},
            {"fieldname": "qi_report", "label": "QI Report", "fieldtype": "Data",
             "insert_after": "qi_roll_no", "read_only": 1},
        ]
    if fields:
        create_custom_fields(fields, ignore_validate=True, update=True)
