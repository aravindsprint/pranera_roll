"""
pranera_roll/access.py

Who may use which part of the Roll App.

    Roll App User             pick orders, rolls, QI rolls, stock, verify, outward request
    GSTIN Transfer Sender     Sell to Own GSTIN, packing lists of those invoices
    GSTIN Transfer Receiver   receiving those invoices (Purchase Receipt), roll count
    Roll App Customer Sales   Sell to Customer (invoice + packing lists), Customer Orders
    System Manager            everything
    any but Roll App User     the state's roll-wise stock (read only)

The app hides pages by get_access(); the methods behind them call require(), so
a page hidden in the menu can't be used by calling its method either. These roles
come on top of ERPNext's own permissions, they never replace them: a Receiver
still needs the right to create Purchase Receipts.

Reading the GSTIN Transfer list is not tied to a role here - it needs the right
to read Sales Invoices, so accounts can use the ERPNext dashboard
(/app/gstin-transfer) without an app role.

"Verify Rolls" and roll creation call other apps' methods (textiles_and_garments,
knit_* Server Scripts). Their pages are hidden without Roll App User, but those
methods keep their own permission rules.
"""
import frappe
from frappe import _

FLOOR, SEND, RECEIVE, CUSTOMER = "floor", "gstin_send", "gstin_receive", "customer_sell"
FEATURE_ROLE = {
    FLOOR: "Roll App User",
    SEND: "GSTIN Transfer Sender",
    RECEIVE: "GSTIN Transfer Receiver",
    CUSTOMER: "Roll App Customer Sales",
}
FULL_ACCESS_ROLE = "System Manager"


def has_access(feature, user=None):
    roles = set(frappe.get_roles(user or frappe.session.user))
    return bool(roles & {FEATURE_ROLE[feature], FULL_ACCESS_ROLE})


def require(*features):
    """Any one of the features is enough."""
    if not any(has_access(f) for f in features):
        frappe.throw(
            _("You need the role {0} for this. Ask your system administrator to add it to your user.")
            .format(_(" or ").join(FEATURE_ROLE[f] for f in features)),
            frappe.PermissionError,
        )


@frappe.whitelist()
def get_access():
    return {"user": frappe.session.user, **{f: has_access(f) for f in FEATURE_ROLE}}
