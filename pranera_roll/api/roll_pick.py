"""
pranera_roll/api/roll_pick.py

Server-side Stock Entry builder for the Roll Pick Assignment (Pick Order)
flow — copied from pranera_roll/api/knit.py, keeping ONLY the pieces the
pick-order execution flow depends on:

  * _get_warehouse_address
  * get_batch_warehouse_overrides
  * get_pick_qty_targets
  * create_roll_picking_entry   (incl. the authoritative tolerance check)

Everything else in knit.py (Job Card / roll packing / reconciliation / QI /
yarn consumption) is out of scope for the Roll app and deliberately not
copied. create_roll_picking_entry is NOT exposed as a whitelisted endpoint
here — in this app it is only ever reached server-side through
api.pick_order.submit_pick_order, so there is no reason to give it its own
public URL.
"""
import frappe
import json
from frappe import _
from frappe.utils import now_datetime, today, get_datetime, getdate, nowtime, cint, flt

from pranera_roll.access import FLOOR, require

# Allowed +/- quantity around a Pick Order's targets. Single source of truth —
# pick_order.py sends these to the app. Fabric (all Kgs together), collar and
# cuff are each checked on their own. Small targets get SMALL_TARGET_PCT of the
# target instead, when that is less.
COLLAR, CUFF = "Collar", "Cuff"
KGS_TOLERANCE = 30.0
PCS_TOLERANCE = {COLLAR: 150.0, CUFF: 300.0}
# Also the whole allowance for anything else (e.g. Pcs that are neither collar
# nor cuff).
SMALL_TARGET_PCT = 0.10



def transfer_series(warehouse_pairs, posting_date=None):
    """Material Transfer naming series by building (Warehouse.building):
    BM/ when every source and target warehouse is in the same building (moving inside the
    building), MT/ otherwise: building to building, to or from an In Transit warehouse
    (Warehouse Category "In Transit" or Warehouse Type "Transit"), or a warehouse with no
    building set.
    The year part follows the posting date when that series exists (BM/27/ in 2027),
    else the latest one in the Stock Entry series list (BM/26/)."""
    whs = {w for pair in warehouse_pairs for w in pair if w}
    wmeta = frappe.get_meta("Warehouse")
    flds = ["name", "building"] + [f for f in ("warehouse_type", "warehouse_category") if wmeta.has_field(f)]
    info = {w.name: w for w in frappe.get_all("Warehouse", filters={"name": ["in", list(whs)]}, fields=flds)} if whs else {}
    buildings = {n: w.get("building") for n, w in info.items()}
    # a move to or from an In Transit warehouse is building to building (MT/), even when the
    # In Transit warehouse is set to the receiving building
    transit = {n for n, w in info.items() if w.get("warehouse_category") == "In Transit" or w.get("warehouse_type") == "Transit"}
    pairs = [(s, t) for s, t in warehouse_pairs if s or t]
    inside = bool(pairs) and all(
        s not in transit and t not in transit and s and t
        and buildings.get(s) and buildings.get(s) == buildings.get(t) for s, t in pairs)
    return _series_for("BM" if inside else "MT", posting_date)


def _series_for(prefix, posting_date=None):
    import re
    options = [o.strip() for o in (frappe.get_meta("Stock Entry").get_options("naming_series") or "").split("\n")]
    want = "{0}/{1}/".format(prefix, getdate(posting_date or today()).strftime("%y"))
    if want in options:
        return want
    same = sorted(o for o in options if re.fullmatch(re.escape(prefix) + r"/\d{2}/", o))
    return same[-1] if same else "{0}/26/".format(prefix)

def _get_warehouse_address(warehouse):
    """
    Looks up the Address linked to a Warehouse. Warehouse has no forward
    Link field to Address — the relationship only exists the other way,
    via a Dynamic Link row on the Address doc (parenttype=Address,
    link_doctype=Warehouse, link_name=<warehouse>) — so this can't be done
    with a simple fetch_from and has to be a real lookup.
    """
    if not warehouse:
        return None
    return frappe.db.get_value(
        "Dynamic Link",
        {"link_doctype": "Warehouse", "link_name": warehouse, "parenttype": "Address"},
        "parent",
    )


def get_batch_warehouse_overrides(roll_pick_assignment):
    """Always {} — for EVERY pick type, the Source Warehouse the worker
    selects on the Pick Order Execution page wins for every roll: scans
    are recorded against it, changing it mid-session moves every
    already-scanned roll to it, and the Stock Entry rows are built from it.

    Previously only "From Batch" behaved this way; the other pick types
    used the per-batch Warehouse on the Assignment's Batch Items rows, so
    the worker's selection was silently ignored. That per-batch Warehouse
    is now only the supervisor's planning hint, not a binding override.

    Kept as a function (callers still fall back to source_warehouse for any
    batch missing from the map) so a per-type override can be reintroduced
    in one place if ever needed."""
    return {}


def _uom_label(uom):
    return uom or "Kgs"


def _collar_cuff_kinds(item_codes):
    """{item_code: "Collar" | "Cuff"} from the Item Group name (e.g.
    FABRIC/KNITS/POLY/MARS CUFF Y). Other items are left out."""
    codes = sorted({c for c in item_codes if c})
    if not codes:
        return {}
    out = {}
    for r in frappe.get_all("Item", filters={"name": ["in", codes]}, fields=["name", "item_group"]):
        group = (r.item_group or "").upper()
        if "COLLAR" in group:
            out[r.name] = COLLAR
        elif "CUFF" in group:
            out[r.name] = CUFF
    return out


def row_kinds(rows):
    """Kind of each row of {item_code, uom}, in order: Collar or Cuff for
    those items in Pcs, else "" — so all Kgs stay one total."""
    is_pcs = [_uom_label(r.get("uom")).lower() == "pcs" for r in rows]
    kinds = _collar_cuff_kinds(r.get("item_code") for r, pcs in zip(rows, is_pcs) if pcs)
    return [kinds.get(r.get("item_code"), "") if pcs else "" for r, pcs in zip(rows, is_pcs)]


def pick_qty_by_group(rows):
    """{(kind, uom): qty} for rows of {item_code, uom, qty}."""
    out = {}
    for r, kind in zip(rows, row_kinds(rows)):
        key = (kind, _uom_label(r.get("uom")))
        out[key] = out.get(key, 0.0) + flt(r.get("qty"))
    return out


def tolerance_for(kind, uom, target):
    """Allowed +/- quantity around a target, in the target's own UOM."""
    pct = flt(target) * SMALL_TARGET_PCT
    if kind in PCS_TOLERANCE:
        return min(PCS_TOLERANCE[kind], pct)
    if _uom_label(uom).lower() == "kgs":
        return min(KGS_TOLERANCE, pct)
    return pct


def tolerance_band(kind, uom, target):
    """(min, max) for a target."""
    tolerance = tolerance_for(kind, uom, target)
    return round(target - tolerance, 3), round(target + tolerance, 3)


def within_tolerance(kind, uom, target, picked):
    low, high = tolerance_band(kind, uom, target)
    return low <= round(flt(picked), 3) <= high


def get_pick_qty_targets(assignment_doc):
    """A Roll Pick Assignment's pick targets — {(kind, uom): qty}, see
    pick_qty_by_group — derived from its own Batch Items, NOT from the
    doctype's "Pick Qty (by UOM)" field or pick_qty: pick_qty adds Kgs and
    Pcs into one meaningless number. Fabric (Kgs), collar (Pcs) and cuff
    (Pcs) are each checked against their own scanned total.

    The Batch Item row may not carry an item_code, so it falls back to the
    Batch master's item.

    Falls back to a single Kgs target from pick_qty when there are no Batch
    Items at all (e.g. "From Work Order" / "Manual Roll Pick" flows, which
    are always plain weight picks)."""
    rows = assignment_doc.batch_items or []
    if not rows:
        return {("", "Kgs"): flt(assignment_doc.pick_qty)} if assignment_doc.pick_qty else {}
    batches = sorted({r.batch for r in rows if r.batch})
    batch_item = {b.name: b.item for b in frappe.get_all(
        "Batch", filters={"name": ["in", batches]}, fields=["name", "item"])} if batches else {}
    return pick_qty_by_group([
        {"item_code": r.get("item_code") or r.get("item") or batch_item.get(r.batch),
         "uom": r.stock_uom, "qty": r.qty}
        for r in rows
    ])


def _stamp_sales_order_on_items(se, sales_order):
    """RFB/ (To Sales Order) Stock Entries: link every item row back to its
    Sales Order line, using the same per-row fields the other RFB entries
    already carry on Stock Entry Detail:
        sales_order        -> Sales Order (Link)
        sales_order_ref    -> Sales Order name
        sales_order_detail -> Sales Order Item row name
        sales_order_rate   -> that line's rate

    Rows are matched to SO lines by item_code. When an SO has the same item
    on more than one line, the first line (by idx) that still has
    undelivered qty wins, falling back to the first line. A row whose item
    isn't on the SO keeps sales_order / sales_order_ref but no detail/rate.
    Fields missing on this site are skipped rather than erroring."""
    if not sales_order:
        return

    meta = frappe.get_meta("Stock Entry Detail")
    has = {f: meta.has_field(f) for f in
           ("sales_order", "sales_order_ref", "sales_order_detail", "sales_order_rate")}

    so_lines = frappe.get_all(
        "Sales Order Item",
        filters={"parent": sales_order, "parenttype": "Sales Order"},
        fields=["name", "item_code", "rate", "qty", "delivered_qty"],
        order_by="idx asc",
    )
    by_item = {}
    for line in so_lines:
        by_item.setdefault(line.item_code, []).append(line)

    def _pick_line(item_code):
        lines = by_item.get(item_code) or []
        for line in lines:
            if flt(line.qty) - flt(line.delivered_qty) > 0:
                return line
        return lines[0] if lines else None

    for row in se.items:
        if has["sales_order"]:
            row.sales_order = sales_order
        if has["sales_order_ref"]:
            row.sales_order_ref = sales_order
        line = _pick_line(row.item_code)
        if not line:
            continue
        if has["sales_order_detail"]:
            row.sales_order_detail = line.name
        if has["sales_order_rate"]:
            # Data field; existing RFB rows store it as e.g. "375", "16"
            row.sales_order_rate = "{0:g}".format(flt(line.rate))


def _batch_qty_in_warehouse(batch_no, warehouse, item_code=None):
    """Current stock of one batch in one warehouse (ERPNext's own
    batch-qty logic, so Serial and Batch Bundle entries are counted)."""
    from erpnext.stock.doctype.batch.batch import get_batch_qty
    try:
        qty = get_batch_qty(batch_no=batch_no, warehouse=warehouse, item_code=item_code)
    except TypeError:  # older signature without item_code
        qty = get_batch_qty(batch_no=batch_no, warehouse=warehouse)
    if isinstance(qty, list):
        qty = sum(flt(r.get("qty")) for r in qty if r.get("warehouse") == warehouse)
    return flt(qty)


def _split_batch_across_warehouses(item_code, batch_no, qty, preferred_warehouse, plan_warehouses):
    """Splits `qty` of one batch into [(warehouse, qty), ...] so no row
    takes more than that warehouse actually holds.

    Order of preference: the Source Warehouse the worker selected first,
    then the Assignment's Batch Items warehouses for this batch, in plan
    order. Only those warehouses are considered — material is never pulled
    silently from some unrelated warehouse that happens to hold the batch.

    When everything fits in the selected warehouse (the normal case), this
    returns a single row, i.e. exactly the old behaviour."""
    qty = flt(qty, 3)
    if not batch_no or qty <= 0:
        return [(preferred_warehouse, qty)]

    candidates = [preferred_warehouse] + [w for w in plan_warehouses if w and w != preferred_warehouse]
    if len(candidates) == 1:
        return [(preferred_warehouse, qty)]

    splits, remaining, available = [], qty, {}
    for wh in candidates:
        if remaining <= 0.0005:
            break
        available[wh] = _batch_qty_in_warehouse(batch_no, wh, item_code)
        take = flt(min(remaining, available[wh]), 3)
        if take > 0:
            splits.append((wh, take))
            remaining = flt(remaining - take, 3)

    if remaining > 0.0005:
        frappe.throw(_(
            "Batch {0} only has {1} in the planned warehouses ({2}), but {3} was picked."
        ).format(
            batch_no,
            flt(sum(available.values()), 3),
            ", ".join(f"{wh}: {flt(q, 3)}" for wh, q in available.items()),
            qty,
        ))
    return splits


def create_roll_picking_entry(pick_type=None, document_name=None, document=None,
                               source_warehouse=None, target_warehouse=None,
                               posting_date=None, date=None, project=None,
                               batch_no=None, from_work_order=None,
                               from_subcontracting=None, rolls=None, items=None,
                               required_items=None, scanned_roll=None,
                               roll_pick_assignment=None, submit_stock_entry=1):
    """
    Creates a Roll Wise Pick List + Stock Entry (Material Transfer) for the
    picked rolls/batches. Exact port of Node's POST /api/createRollPickingEntry
    (knit_app.js), adapted to call ERPNext directly via frappe.get_doc instead
    of proxying HTTP requests:

      STEP 1 — create + submit a "Roll Wise Pick List":
        * batch_wise_pick_item is always populated (one row per item+batch).
        * roll_wise_pick_item is populated only for genuine roll-level picks —
          a "batch transfer" (every roll's roll_no == its batch_no, i.e. the
          GKF "pick the whole batch" flow) skips this child table.

      STEP 2 — create + submit a Stock Entry (Material Transfer):
        * naming_series is "RFB/26/" for "To Sales Order" (ready for billing);
          otherwise by building (transfer_series): "BM/26/" when every source
          and target warehouse is in the same building, "MT/26/" building to
          building.
        * items are grouped by (item_code, batch_no) so multiple rolls of the
          same item/batch collapse into a single Stock Entry Detail row.
        * custom_batch_wise_packing_summary carries the batch/qty/roll-count
          breakdown for reporting.
        * work_order / sales_order / purchase_order / subcontracting_order /
          custom_reference_stock_entry / custom_reference_batch is set based
          on pick_type + document, and project / custom_from_work_order /
          custom_from_subcontracting are set when supplied.

    Accepts both the old simplified payload shape (document_name, items,
    scanned_roll, date) and the full Ionic-app payload shape (document,
    posting_date, rolls, required_items, batch_no, from_work_order,
    from_subcontracting) so either caller works unchanged.

    roll_pick_assignment: optional — when a fulfillment comes from the
    Pick Order flow (a supervisor-assigned task, see api/pick_order.py),
    pass the Roll Pick Assignment name here. On success this stamps that
    reference onto the created Roll Wise Pick List (for traceability) and
    marks the Order's status "Completed" — or "In Progress" if
    submit_stock_entry is falsy, since the material hasn't actually moved
    yet. Ordinary manual picks (no Pick Order behind them) omit this and
    nothing changes.

    submit_stock_entry: the Roll Wise Pick List is ALWAYS submitted
    regardless — it's just the record of what was picked. This only
    controls the Stock Entry's docstatus: truthy (default) submits it
    immediately as before; falsy inserts it as a draft for someone to
    review and submit manually later.
    """
    frappe.has_permission("Stock Entry", throw=True)

    # ── Normalize inputs (accept either payload shape / JSON strings) ──────
    document_name = document or document_name
    posting_date  = posting_date or date or today()
    rolls = rolls if rolls is not None else items
    if isinstance(rolls, str):
        rolls = json.loads(rolls)
    if isinstance(required_items, str):
        required_items = json.loads(required_items)
    rolls = rolls or []

    if not posting_date:
        frappe.throw(_("Posting date is required"))
    if not target_warehouse:
        frappe.throw(_("Target warehouse is required"))
    if not source_warehouse:
        frappe.throw(_("Source warehouse is required"))
    if not rolls:
        frappe.throw(_("At least one roll is required"))

    # When fulfilling a Pick Order, the fabric / collar / cuff targets (from
    # Batch Items, see get_pick_qty_targets) are the authoritative check —
    # validated here rather than only client-side, since this is the one
    # place a Pick Order's fulfillment actually becomes a real Stock
    # Entry. Each target is checked independently. Accounts
    # for whatever was already submitted against this Order in a prior
    # session too, so partial-then-resume fulfillment is checked against
    # the true cumulative total, not just this call's rolls.
    if roll_pick_assignment:
        assignment_doc = frappe.get_doc("Roll Pick Assignment", roll_pick_assignment)
        targets = get_pick_qty_targets(assignment_doc)

        if targets:
            prior_lists = frappe.get_all(
                "Roll Wise Pick List",
                filters={"roll_pick_assignment": roll_pick_assignment, "docstatus": 1},
                pluck="name",
            )
            prior_rows = frappe.get_all(
                "Roll Wise Pick Item",
                filters={"parenttype": "Roll Wise Pick List", "parent": ["in", prior_lists]},
                fields=["item_code", "qty", "uom"],
            ) if prior_lists else []

            picked = pick_qty_by_group(
                list(prior_rows)
                + [{"item_code": r.get("item_code"), "uom": r.get("uom"), "qty": r.get("qty")}
                   for r in rolls]
            )

            for (kind, uom), target in targets.items():
                if not target:
                    continue
                total_picked = picked.get((kind, uom), 0.0)
                if not within_tolerance(kind, uom, target, total_picked):
                    low, high = tolerance_band(kind, uom, target)
                    frappe.throw(_(
                        "Picked quantity {0} {1} is outside the allowed range {2} to {3} {1} "
                        "(target {4} \u00b1{5}) for Pick Order {6}"
                    ).format(round(total_picked, 3), f"{uom} {kind}".strip(), low, high,
                             round(target, 3), round(tolerance_for(kind, uom, target), 3),
                             roll_pick_assignment))

    try:
        # Stock Entry rows use the Source Warehouse selected on the execution
        # page for every pick type (get_batch_warehouse_overrides returns {}).
        batch_warehouse_overrides = get_batch_warehouse_overrides(roll_pick_assignment)

        def _warehouse_for_batch(batch_no):
            return batch_warehouse_overrides.get(batch_no) or source_warehouse

        # Batch Items warehouses, in plan order — where the supervisor saw
        # each batch's stock when the Assignment was made. Used only to know
        # where to spill over to when the selected warehouse doesn't hold
        # enough of a batch (see _split_batch_across_warehouses). Ported
        # from pranera_knit's create_roll_picking_entry.
        plan_warehouses = {}
        if roll_pick_assignment:
            for bi in frappe.get_all(
                "Roll Pick Batch Item",
                filters={"parenttype": "Roll Pick Assignment", "parent": roll_pick_assignment},
                fields=["batch", "warehouse"], order_by="idx asc",
            ):
                if bi.batch and bi.warehouse:
                    plan_warehouses.setdefault(bi.batch, [])
                    if bi.warehouse not in plan_warehouses[bi.batch]:
                        plan_warehouses[bi.batch].append(bi.warehouse)

        # ── STEP 1: Roll Wise Pick List ─────────────────────────────────────
        batch_wise = {}
        for roll in rolls:
            key = (roll.get("batch_no"), roll.get("item_code"))
            b = batch_wise.setdefault(key, {
                "item_code": roll.get("item_code"),
                "warehouse": _warehouse_for_batch(roll.get("batch_no")),
                "batch":     roll.get("batch_no"),
                "qty":       0.0,
                "uom":       roll.get("uom"),
            })
            b["qty"] += float(roll.get("qty") or 0)

        # One batch can sit in more than one warehouse (e.g. RPA-1206: the
        # same batch planned as 1453.72 kg in D01 + 178.88 kg in C06).
        # Moving the whole picked qty out of the single selected warehouse
        # then fails stock validation, so split each (batch, item) across
        # the warehouses that actually hold it: [(warehouse, qty), ...].
        # Applied to the Stock Entry only — the Roll Wise Pick List keeps
        # every row on the selected warehouse (its "Recompute Batch Wise
        # Pick Item from Rolls" Server Script needs batch-wise totals to
        # equal roll-wise totals per warehouse).
        batch_splits = {
            key: _split_batch_across_warehouses(
                b["item_code"], b["batch"], b["qty"],
                _warehouse_for_batch(b["batch"]),
                plan_warehouses.get(b["batch"]) or [],
            )
            for key, b in batch_wise.items()
        }

        is_batch_transfer = all(
            r.get("roll_no") == r.get("batch_no") for r in rolls
        )
        primary_batch = batch_no or rolls[0].get("batch_no")

        pick_list = frappe.new_doc("Roll Wise Pick List")
        pick_list.posting_date = posting_date
        pick_list.warehouse    = source_warehouse
        pick_list.batch        = primary_batch

        for b in batch_wise.values():
            pick_list.append("batch_wise_pick_item", {
                "item_code": b["item_code"],
                "warehouse": b["warehouse"],
                "batch":     b["batch"],
                "qty":       b["qty"],
                "uom":       b["uom"],
            })

        if not is_batch_transfer:
            for r in rolls:
                row = {
                    "item_code": r.get("item_code"),
                    "warehouse": _warehouse_for_batch(r.get("batch_no")),
                    "batch":     r.get("batch_no"),
                    "roll_no":   r.get("roll_no"),
                    "qty":       float(r.get("qty") or 0),
                    "uom":       r.get("uom"),
                }
                if r.get("qi_report"):
                    # Old roll from a QI Report Details row — no Roll doc
                    # behind it (or an unrelated Roll with the same number),
                    # so its weight is set here, never fetched from Roll.
                    row["qi_report"] = r.get("qi_report")
                    row["roll_weight"] = float(r.get("roll_weight") or 0)
                    row["custom_roll_weight"] = str(row["roll_weight"])
                pick_list.append("roll_wise_pick_item", row)

        # roll_no is a Link to Roll; a QI roll's number either doesn't exist
        # as a Roll or points at an unrelated one. Skip link validation (and
        # with it the roll_no.roll_weight fetch) for picks that include any.
        if any(r.get("qi_report") for r in rolls):
            pick_list.flags.ignore_links = True

        pick_list.insert(ignore_permissions=True)
        pick_list.submit()

        # ── STEP 2: Stock Entry ──────────────────────────────────────────────
        # One row per (item, batch, source warehouse) — see batch_splits.
        stock_entry_items = {}
        for key, b in batch_wise.items():
            for wh, q in batch_splits[key]:
                stock_entry_items[(b["item_code"], b["batch"], wh)] = {
                    "item_code":   b["item_code"],
                    "s_warehouse": wh,
                    "t_warehouse": target_warehouse,
                    "batch_no":    b["batch"],
                    "qty":         q,
                    "uom":         b["uom"],
                }

        if pick_type == "To Sales Order":
            naming_series = "RFB/26/"
        else:
            # MT/ building to building, BM/ inside one building (Warehouse.building)
            naming_series = transfer_series(
                [(i["s_warehouse"], i["t_warehouse"]) for i in stock_entry_items.values()]
                or [(source_warehouse, target_warehouse)], posting_date)

        se = frappe.new_doc("Stock Entry")
        se.naming_series         = naming_series
        se.stock_entry_type      = "Material Transfer"
        se.purpose               = "Material Transfer"
        se.company               = frappe.defaults.get_user_default("Company")
        # Explicitly set both posting_date AND posting_time (with
        # set_posting_time flagged on). Leaving posting_time unset here
        # used to crash with "combine() argument 2 must be datetime.time,
        # not None" — the auto-created Serial and Batch Bundle rows (from
        # use_serial_batch_fields=1 below) build a posting datetime via
        # datetime.combine(posting_date, posting_time) before Stock
        # Entry's own validate() gets a chance to default posting_time
        # to nowtime() for us.
        se.set_posting_time      = 1
        se.posting_date          = posting_date
        se.posting_time          = nowtime()
        se.custom_roll_wise_pick_list = pick_list.name

        # Stock Entry already ships with source_warehouse_address /
        # target_warehouse_address (standard fields, Link -> Address) —
        # normally auto-filled by the Desk form's JS when from_warehouse /
        # to_warehouse change. Since this Stock Entry is built server-side,
        # that JS never runs, so we fetch and set both explicitly here.
        # Applies to every pick_type — _get_warehouse_address() just returns
        # None when a warehouse has no linked Address, so this is harmless
        # for warehouses that don't have one set up.
        se.from_warehouse = source_warehouse
        se.to_warehouse   = target_warehouse
        se.source_warehouse_address = _get_warehouse_address(source_warehouse)
        se.target_warehouse_address = _get_warehouse_address(target_warehouse)

        for item in stock_entry_items.values():
            se.append("items", {
                "s_warehouse":  item["s_warehouse"],
                "t_warehouse":  item["t_warehouse"],
                "item_code":    item["item_code"],
                "qty":          item["qty"],
                "transfer_qty": item["qty"],
                "uom":          item["uom"],
                "stock_uom":    item["uom"],
                "conversion_factor": 1,
                "batch_no":     item["batch_no"],
                "use_serial_batch_fields": 1,
                "allow_zero_valuation_rate": 0,
            })

        for b in batch_wise.values():
            rolls_in_batch = [r for r in rolls if r.get("batch_no") == b["batch"]]
            se.append("custom_batch_wise_packing_summary", {
                "batch": b["batch"],
                "qty":   b["qty"],
                "no_of_rolls": 0 if is_batch_transfer else len(rolls_in_batch),
            })

        if pick_type and pick_type != "Manual Roll Pick" and document_name:
            if pick_type in ("From Work Order", "To Work Order"):
                se.work_order = document_name
                if pick_type == "To Work Order":
                    # Pull straight from the Work Order rather than trust
                    # whatever the caller passed through — the Work Order is
                    # the authoritative record of what's actually being
                    # manufactured (Roll Pick Assignment.project is set once
                    # at Assignment-creation time and can drift from it, and
                    # a caller isn't guaranteed to pass project at all).
                    wo_details = frappe.db.get_value(
                        "Work Order", document_name,
                        ["project", "commercial_name", "color", "required_dia"],
                        as_dict=True,
                    )
                    if wo_details:
                        if wo_details.project:
                            project = wo_details.project
                        se.fabric_name = wo_details.commercial_name
                        se.colour = wo_details.color
                        if wo_details.required_dia:
                            se.finishing_dia = str(wo_details.required_dia)
            elif pick_type == "To Sales Order":
                # RFB/ (ready for billing) transfers — stamp the Sales Order
                # on the Stock Entry's `sales_order` custom field (Link ->
                # Sales Order) so the RFB entry is traceable to its order.
                se.sales_order = document_name
                _stamp_sales_order_on_items(se, document_name)
            elif pick_type == "From Purchase Order":
                se.purchase_order = document_name
            elif pick_type in ("To Subcontracting Order", "From Subcontracting Order"):
                se.subcontracting_order = document_name
            elif pick_type == "From Stock Entry":
                se.custom_reference_stock_entry = document_name
            elif pick_type == "From Batch":
                se.custom_reference_batch = document_name

        if project:
            se.project = project
        if from_work_order:
            se.custom_from_work_order = from_work_order
        if from_subcontracting:
            se.custom_from_subcontracting = from_subcontracting

        se.insert(ignore_permissions=True)
        if cint(submit_stock_entry):
            se.submit()

        # Trace this Stock Entry back to the Pick Order it fulfilled (if any)
        # and close the Order out. Reuses the same Stock Entry, same rules,
        # same warehouse-sync hook — this is not a separate code path, just
        # an extra reference stamped on afterward.
        #
        # Status only goes to "Completed" once the Stock Entry itself is
        # submitted — a draft Stock Entry means the material hasn't
        # actually moved yet, so the Assignment is still "In Progress"
        # (someone still needs to review and submit that Stock Entry
        # before this pick is truly done).
        if roll_pick_assignment:
            pick_list.db_set("roll_pick_assignment", roll_pick_assignment, update_modified=False)
            frappe.db.set_value(
                "Roll Pick Assignment", roll_pick_assignment, "status",
                "Completed" if cint(submit_stock_entry) else "In Progress",
            )
            # The pick list -> assignment link only exists from this point,
            # so the Outward Request (if any) can't be resolved from the
            # on_submit hooks above — refresh it here (as pranera_knit does).
            from pranera_roll.outward_request_events import refresh_for_assignment
            refresh_for_assignment(roll_pick_assignment)

        frappe.db.commit()

        total_qty = sum(float(r.get("qty") or 0) for r in rolls)

        return {
            "success": True,
            "message": (
                "Roll Wise Pick List and Stock Entry created successfully"
                if cint(submit_stock_entry)
                else "Roll Wise Pick List created; Stock Entry saved as draft"
            ),
            "pick_list": pick_list.name,
            "stock_entry": se.name,
            "stock_entry_submitted": bool(cint(submit_stock_entry)),
            "transfer_type": "batch" if is_batch_transfer else "roll",
            "entry_type": "Material Transfer",
            "data": {
                "posting_date": posting_date,
                "pick_type": pick_type,
                "document": document_name,
                "project": project,
                "target_warehouse": target_warehouse,
                "source_warehouse": source_warehouse,
                "batch_no": primary_batch,
                "rolls_count": 0 if is_batch_transfer else len(rolls),
                "total_weight": round(total_qty, 2),
                "batches": len(batch_wise),
                "items": len(stock_entry_items),
            }
        }

    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), "create_roll_picking_entry")
        frappe.throw(str(e))


@frappe.whitelist()
def get_packed_rolls(roll_nos):
    """{roll_no: Roll Packing List name} for every roll in `roll_nos` that is
    already on a SUBMITTED Roll Packing List (drafts and cancelled ones don't
    count). The Rolls page refuses to create a new Roll Packing List if any
    selected roll is in this map. Roll Packing List Item is a child
    table (not readable via /api/resource for most users), so this goes
    through the parent's read permission instead."""
    require(FLOOR)
    if isinstance(roll_nos, str):
        roll_nos = frappe.parse_json(roll_nos)
    roll_nos = [r for r in (roll_nos or []) if r]
    if not roll_nos:
        return {}
    frappe.has_permission("Roll Packing List", "read", throw=True)
    rows = frappe.db.sql(
        """
        SELECT i.roll_no, i.parent
        FROM `tabRoll Packing List Item` i
        INNER JOIN `tabRoll Packing List` p ON p.name = i.parent
        WHERE i.parenttype = 'Roll Packing List'
          AND p.docstatus = 1
          AND i.roll_no IN %(roll_nos)s
        """,
        {"roll_nos": tuple(roll_nos)},
        as_dict=True,
    )
    return {r.roll_no: r.parent for r in rows}
