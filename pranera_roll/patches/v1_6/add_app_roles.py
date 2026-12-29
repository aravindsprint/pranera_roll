"""
pranera_roll/patches/v1_6/add_app_roles.py

Creates the Roll App roles (access.py) and gives "Roll App User" to everyone who
uses the app today, so nobody on the floor is locked out by the deploy.

The Employee flag custom_can_access_knitting_app alone is not enough to find
them: the app never enforced it, and many daily pickers don't have it. So anyone
enabled who, any of:
  * has that flag, or the Roll Picker role
  * in the last 90 days made a Roll, Roll Packing List, Roll Wise Pick List,
    Roll Pick Assignment or Outward Request, or was assigned a pick order

The GSTIN Transfer roles are given to nobody: that is for the administrator.
Roles are created here because fixtures are synced only after patches.
"""
import frappe
from frappe.utils import add_days, nowdate

ROLES = ("Roll App User", "GSTIN Transfer Sender", "GSTIN Transfer Receiver")
ACTIVITY = (
    ("Roll", "owner"), ("Roll Packing List", "owner"), ("Roll Wise Pick List", "owner"),
    ("Roll Pick Assignment", "owner"), ("Roll Pick Assignment", "assigned_to"), ("Outward Request", "owner"),
)


def execute():
    for role in ROLES:
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1, "is_custom": 1}).insert(
                ignore_permissions=True)
    added = [u for u in sorted(current_users()) if give_role(u, "Roll App User")]
    print(f"Roll App User given to {len(added)} users")


def current_users():
    users = set(frappe.get_all("Has Role", filters={"role": "Roll Picker", "parenttype": "User"}, pluck="parent"))
    if frappe.db.has_column("Employee", "custom_can_access_knitting_app"):
        users |= set(frappe.get_all(
            "Employee", filters={"status": "Active", "custom_can_access_knitting_app": 1}, pluck="user_id"))
    since = add_days(nowdate(), -90)
    for doctype, field in ACTIVITY:
        if frappe.db.exists("DocType", doctype) and frappe.db.has_column(doctype, field):
            users |= set(frappe.get_all(doctype, filters={"creation": [">=", since]}, pluck=field, distinct=True))
    users -= {None, "", "Administrator", "Guest"}
    return set(frappe.get_all("User", filters={"name": ["in", list(users) or [""]], "enabled": 1}, pluck="name"))


def give_role(user, role):
    """Adds the row directly: saving the whole User could fail on (or change)
    something unrelated in an old user record."""
    if frappe.db.exists("Has Role", {"parent": user, "parenttype": "User", "role": role}):
        return False
    row = frappe.get_doc({
        "doctype": "Has Role", "parent": user, "parenttype": "User", "parentfield": "roles", "role": role,
        "idx": frappe.db.count("Has Role", {"parent": user, "parenttype": "User"}) + 1,
    })
    row.db_insert()
    frappe.clear_cache(user=user)
    return True
