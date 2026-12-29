"""
pranera_roll/api/order_items.py
Purchase Order items for the Create Rolls page's "Purchase Order" tab.
"""
import frappe
from frappe import _

from pranera_roll.access import FLOOR, require


@frappe.whitelist()
def get_po_items(purchase_order):
    """Items on a Purchase Order for the Create Rolls page. Replaces the
    knit_get_po_items Server Script, which returned the row's Material
    Request (e.g. 26PTIN1736-1) as `project` — not a Project, so creating
    the Roll failed with "Could not find Project". `project` is now the PO
    row's Project; the Material Request is used only when the row has no
    Project and a Project of that name exists."""
    require(FLOOR)
    if not purchase_order:
        frappe.throw(_("purchase_order is required"))
    frappe.has_permission("Purchase Order", "read", purchase_order, throw=True)
    rows = frappe.db.sql(
        """
        select poi.item_code, poi.item_name, poi.project, poi.material_request, poi.warehouse
        from `tabPurchase Order Item` poi
        where poi.parent = %s
        order by poi.idx asc
        """,
        (purchase_order,), as_dict=True,
    )
    for r in rows:
        if not r.project and r.material_request and frappe.db.exists("Project", r.material_request):
            r.project = r.material_request
        r.project = r.project or ""
        r.update(frappe.db.get_value(
            "Item", r.item_code, ["commercial_name", "color", "width", "stock_uom"], as_dict=True
        ) or {})
    return rows
