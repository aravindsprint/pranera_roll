"""Keep Work Order on plain "Material Transfer" Stock Entries.

ERPNext v15.128.0 added StockEntry.clear_links_hidden_for_purpose(), run from
before_validate. It blanks `work_order` (and `job_card`) on every Stock Entry
whose purpose is not a manufacturing one (WORK_ORDER_PURPOSES), which now
includes plain "Material Transfer". Up to v15.127.0 ERPNext kept work_order on
"Material Transfer" (validate_work_order only cleared it for other purposes).

This app relies on that: "To Work Order" picks become Material Transfers
tagged with their Work Order (api/roll_pick.py), and Desk users set the field
by hand too. After the 9 Dec 2026 upgrade they all lost it on save.

This restores the pre-v15.128 behaviour for "Material Transfer" only;
everything else ERPNext's method does is unchanged.

Same fix as pranera_knit/stock_entry_work_order.py. Both apps can be
installed together: each copy unwraps to ERPNext's original method through
the shared `_pranera_original` marker before wrapping, so the method is only
ever wrapped once, whichever app loads last.

The patch is applied when this module is imported. The Stock Entry
"before_validate" doc_event in hooks.py points here: Frappe resolves (imports)
doc_event handlers before it runs the controller's own before_validate, so the
patch is in place in every worker before ERPNext's method runs.
"""

from erpnext.stock.doctype.stock_entry.stock_entry import StockEntry

KEEP_WORK_ORDER_PURPOSES = ("Material Transfer",)

_current = getattr(StockEntry, "clear_links_hidden_for_purpose", None)
# If the class already holds a wrapper (a module reload, or pranera_knit's
# copy of this fix), unwrap it, so we never wrap a wrapper.
_original = getattr(_current, "_pranera_original", _current)


def _clear_links_hidden_for_purpose(self):
    work_order = self.work_order if self.purpose in KEEP_WORK_ORDER_PURPOSES else None
    _original(self)
    if work_order:
        self.work_order = work_order


_clear_links_hidden_for_purpose._pranera_original = _original


def _apply():
    # Older ERPNext (no such method): nothing to patch.
    if _original is None:
        return
    StockEntry.clear_links_hidden_for_purpose = _clear_links_hidden_for_purpose


_apply()


def before_validate(doc, method=None):
    """doc_event: no work of its own. Its only job is to make sure this module
    (and so the patch above) is imported before ERPNext's before_validate runs
    — see the module docstring."""
    return None
