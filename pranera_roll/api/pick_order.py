"""
pranera_roll/api/pick_order.py
Server-side whitelisted methods for the "Roll Pick Assignment" flow.

Copied from pranera_knit/api/pick_order.py for the standalone Roll app —
only the worker-side execution endpoints used by "My Pick Orders" and
"Pick Order Execution" are kept (get_my_pick_orders, get_pick_order_detail,
update_pick_order_execution, scan_pick_order_roll, remove_scanned_roll,
submit_pick_order) — plus the supervisor-side "Create Pick Order"
endpoints (search_work_orders, search_sales_orders, search_batches,
search_assignable_users, create_pick_order). create_pick_order inserts and
submits with normal permissions, so only users allowed to create/submit
Roll Pick Assignment can use it. References below to "knit.py" now mean
api/roll_pick.py in this app.

Roll Pick Assignment is a purpose-built doctype owned entirely by this
app (pranera_roll/knit_module/doctype/roll_pick_assignment) — not an
extension of another app's doctype, to avoid the cross-app drift issues
this app has hit before (Server Scripts and Custom Fields that only
existed on production and were never fixture-exported).

A supervisor sets a target weight (pick_qty) for a Work Order rather than
pre-selecting exact rolls — the worker free-scans rolls until the
cumulative picked weight falls within the allowance around that
target (fabric +/-30 Kgs, collar +/-150 Pcs, cuff +/-300 Pcs, or 10% if less).
Roll weights vary in the real world, so hitting an exact target
roll-by-roll isn't practical — a tolerance band is.

Validations that run on every scan:
  1. Packed & manufactured — the roll must appear in at least one submitted
     Roll Packing List whose Stock Entry field is set (i.e. it's actually
     been packed against a real, submitted Stock Entry — normally the
     Manufacture entry that produced it) — not just a bare Roll record
     that was created but never went through packing. A cut roll (e.g.
     "31873-1", split off "31873" by the separate Cut Rolls feature)
     never gets its own Roll Packing List row — only the roll it was cut
     from does — and the Roll doctype has no field linking a cut roll
     back to its parent, only the "<parent>-<n>" naming convention. So
     this check also walks that suffix off the scanned roll_no and
     accepts a match on any ancestor in the chain.
     When the Assignment has 'Allow Old Roll Scan' ticked, a roll that
     was never packed is also accepted when its batch was
     brought into stock by a submitted source document — Manufacture /
     Repack / Material Receipt Stock Entry, Purchase Receipt,
     Subcontracting Receipt or Stock Reconciliation — which covers old
     manufactured rolls and bought-in / subcontracted greige rolls
     (see _batch_received_into_stock).
  2. Project match (pick_type == "To Work Order" only) — the roll's
     Project must match the target Work Order's Project, so material
     doesn't get misrouted into an unrelated project's job.
  3. Batch match (whenever the Assignment is tied to a Work Order) — if
     the supervisor named specific batches (batch_items rows — optional
     for "To Work Order"), the roll's batch must be one of those. Other-
     wise it must be one this Work Order actually produced, per the
     is_finished_item rows of its own submitted Stock Entry (Manufacture)
     — not just any batch of the same item code sitting in the warehouse.
  4. No duplicate scan — a roll can't be scanned twice, either within
     this in-progress session or against a prior submitted session for
     this same Assignment.

── Roll Source (roll_source, patches/v1_4) ───────────────────────────────
"Roll" (default): everything above. "QI Report Details": old rolls that
only exist as a row in a submitted QI Report Details' Roll Details table,
stickered "item#batch#lot#roll_no". Looked up by roll_no + the sticker's
batch (_get_qi_roll); roll_weight / stock_uom come from that row. Checks
1 and 2 don't apply (no packing list, no project); 3 and 4 do.

There is deliberately NO check that Roll.warehouse matches the selected
Source Warehouse — Roll.warehouse is only ever pushed forward by
roll_wise_pick_list_events.py, scoped to a different app's Stock Entries,
so it's frequently stale for a roll's actual current location and isn't a
trustworthy gate. What gets recorded against the scan is the worker's
currently selected Source Warehouse on the execution page, for every pick
type — the per-batch Warehouse on the Assignment's Batch Items rows is
only a planning hint and is not used (see get_batch_warehouse_overrides,
in roll_pick.py).

The tolerance itself is enforced authoritatively server-side, in
knit.create_roll_picking_entry (not here) — that's the single point where
an Assignment's fulfillment actually becomes a real Stock Entry, so
that's where the final check has to live; a client-side-only check could
be bypassed by calling the API directly.

── Session persistence ──────────────────────────────────────────────────
Every scan is written immediately to the Assignment's own scanned_rolls
child table (see patches/v1_0/add_pick_order_persistence.py), not just
held in the browser's Pinia store. That means a worker can close the app,
lose signal, or come back the next shift, reopen the same Assignment, and
see exactly what they'd already scanned — nothing is lost until the final
submit_pick_order() call, which is also the only place scanned_rolls gets
cleared. execution_source_warehouse / execution_target_warehouse are the
worker's current, persisted choice for this session — they default to the
Assignment's own source_warehouse / target_warehouse but can be changed
independently (e.g. rolls turned out to be sitting somewhere else, or the
material needs to land somewhere other than originally planned) without
touching the original Assignment fields.
"""
import re

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from pranera_roll.access import FLOOR, require
from pranera_roll.api.roll_pick import (
    create_roll_picking_entry, get_batch_warehouse_overrides, get_pick_qty_targets,
    _batch_qty_in_warehouse,
    pick_qty_by_group, row_kinds, tolerance_band,
)


class BatchChoiceRequired(frappe.ValidationError):
    """A roll's batch was repacked into several batches and the server can't
    tell which one the roll is in. Instead of failing the scan, the
    candidates go back to the app so the worker picks the batch and the
    scan is retried with chosen_batch (see scan_pick_order_roll)."""

    def __init__(self, message, roll_no, candidates):
        super().__init__(message)
        self.roll_no = roll_no
        self.candidates = candidates



def _assert_assigned_to_me(doc):
    if doc.assigned_to != frappe.session.user:
        frappe.throw(_("This Pick Order is not assigned to you"), frappe.PermissionError)


def _resolve_document_name(doc):
    """Which linked document a pick_type points at — must mirror the
    pick_type branches in knit.create_roll_picking_entry() exactly, since
    that value is what gets stamped onto the resulting Stock Entry
    (se.work_order / se.subcontracting_order / etc). Falls back to
    work_order for any pick_type not listed here (From Work Order,
    Manual Roll Pick), matching the pre-existing default."""
    if doc.pick_type == "To Sales Order":
        return doc.sales_order
    if doc.pick_type in ("To Subcontracting Order", "From Subcontracting Order"):
        return doc.subcontracting_order
    return doc.work_order


def _valid_batches_for_work_order(work_order):
    """Batches of the finished good actually produced against this Work
    Order — read from its submitted Stock Entry (Manufacture) rows where
    is_finished_item=1, NOT from Roll.work_order. Roll.work_order is set
    once at roll-creation time and can drift; the Stock Entry (Manufacture)
    is the authoritative record of which batches this Work Order actually
    output (same is_finished_item convention already relied on for batch
    naming — see the dyeing/finishing batch tracing work)."""
    se_names = frappe.get_all(
        "Stock Entry",
        filters={"work_order": work_order, "stock_entry_type": "Manufacture", "docstatus": 1},
        pluck="name",
    )
    if not se_names:
        return set()
    batches = frappe.get_all(
        "Stock Entry Detail",
        filters={
            "parenttype": "Stock Entry",
            "parent": ["in", se_names],
            "is_finished_item": 1,
        },
        pluck="batch_no",
    )
    return {b for b in batches if b}


def _already_picked_qty(assignment_name):
    """Sum of roll qty already submitted against this Assignment in prior
    sessions (each a separate Roll Wise Pick List + Stock Entry) — lets a
    worker who partially fulfilled it earlier resume and see progress.
    (In normal operation there's only ever one submitted pick list per
    Assignment, since submit_pick_order marks it Completed — this mainly
    covers an amended/re-submitted Assignment.)"""
    linked = frappe.get_all(
        "Roll Wise Pick List",
        filters={"roll_pick_assignment": assignment_name, "docstatus": 1},
        pluck="name",
    )
    if not linked:
        return 0.0, []
    rows = frappe.get_all(
        "Roll Wise Pick Item",
        filters={"parenttype": "Roll Wise Pick List", "parent": ["in", linked]},
        fields=["roll_no", "item_code", "batch", "warehouse", "qty", "uom"],
    )
    total = sum(float(r.qty or 0) for r in rows)
    return total, rows


QI_SOURCE = "QI Report Details"


def _roll_source(doc):
    return doc.get("roll_source") or "Roll"


def _parse_scanned_value(value, roll_source):
    """Splits a scanned sticker into (roll_no, batch_from_qr).

    New stickers (Roll doctype):   item_code#batch#roll_no      (3 parts)
    Old stickers (QI Report):      item_code#batch#lot#roll_no  (4 parts)
    Anything without '#' is treated as a bare roll number (manual entry,
    or a frontend that already parsed it).
    """
    value = (value or "").strip()
    parts = [p.strip() for p in value.split("#")]
    if len(parts) == 2:
        # item_code#batch only — e.g. a label reprinted after a repack
        # (roll 145664: "SKF11945A/WHITE/60OW/W.AM#26PTIN1543/26-10167-1").
        # It names the batch but not the roll, so there is nothing to look
        # up; ask for the roll number instead of a misleading "not found".
        # The app then resends "<sticker>#<typed roll>", which keeps the batch.
        frappe.throw(_(
            "This sticker has no roll number (it only has item {0} and batch {1}). "
            "Type the roll number printed on the sticker."
        ).format(parts[0], parts[1]), title=_("Roll number missing"))
    if len(parts) < 3:
        return value, None
    if roll_source == QI_SOURCE:
        return parts[-1], parts[1] or None
    if len(parts) >= 4:
        frappe.throw(_(
            "This looks like an old QI sticker ({0}). Set Roll Source to "
            "'QI Report Details' on this Pick Order to scan old rolls."
        ).format(value))
    return parts[2], parts[1] or None


def _assert_not_stale_client_qi_scan(roll_no, batch_from_qr, allowed_batches):
    """Builds of the app from before the QI Roll Source change parsed
    the sticker on the phone and sent parts[2]. On a 4-part QI sticker
    (item#batch#lot#roll_no), parts[2] is the dyeing lot, not the roll, so
    the server gets e.g. "26-8222-1-WC" and fails with a misleading
    "not found". New builds send the raw sticker, so batch_from_qr is set.
    A bare value that matches the lot suffix of one of this Assignment's
    batches means the phone is still running an old cached build."""
    if batch_from_qr or not roll_no or "/" in roll_no:
        return
    if any(b.endswith("/" + roll_no) for b in (allowed_batches or ())):
        frappe.throw(_(
            "{0} is the lot number, not the roll number. The app on this "
            "phone is out of date. Fully close the app (and any browser tab "
            "with it open), reopen it, then scan again."
        ).format(roll_no))


def _save_assignment(doc):
    """Saves a Roll Pick Assignment. Scan rows' qi_report is a Link to QI
    Report Details, but collar/cuff rolls come from QI CC Report Details,
    so skip link validation when any row points at a CC report."""
    if any(
        r.get("qi_report") and frappe.db.exists("QI CC Report Details", r.qi_report)
        for r in (doc.scanned_rolls or [])
    ):
        doc.flags.ignore_links = True
    doc.save(ignore_permissions=True)


def _base_article(item_code):
    """'SKF11772/WHITE/14.5X1.5' -> 'SKF11772'."""
    return (item_code or "").split("/", 1)[0].strip()


_REPACK_FAMILY_LIMIT = 200

# A Repack consuming more source batches than this is a bulk / cutting-waste
# repack (RP/26/07043 takes 936 batches into one SCRAP batch), not a
# re-batching of particular rolls, so it never counts as batch lineage.
_MAX_LINEAGE_SOURCE_BATCHES = 20


def _repack_source_batch_count(se_name):
    """Distinct source batches consumed by Repack `se_name`, from both
    Stock Entry Detail.batch_no and v15 Serial and Batch Bundle entries.
    Stops counting once past _MAX_LINEAGE_SOURCE_BATCHES. Cached per request."""
    cache = getattr(frappe.local, "_repack_source_count_cache", None)
    if cache is None:
        cache = {}
        frappe.local._repack_source_count_cache = cache
    if se_name in cache:
        return cache[se_name]

    rows = frappe.db.sql(
        """
        SELECT d.batch_no, d.serial_and_batch_bundle
        FROM `tabStock Entry Detail` d
        WHERE d.parent = %(se)s AND IFNULL(d.s_warehouse, '') != ''
        """,
        {"se": se_name},
    )
    batches = {b for b, _sbb in rows if b}
    bundles = tuple({sbb for b, sbb in rows if not b and sbb})
    if len(batches) + len(bundles) <= _MAX_LINEAGE_SOURCE_BATCHES and bundles:
        batches.update(
            b for (b,) in frappe.db.sql(
                "SELECT DISTINCT batch_no FROM `tabSerial and Batch Entry` WHERE parent IN %(p)s",
                {"p": bundles},
            ) if b
        )
    count = max(len(batches), len(rows))
    cache[se_name] = count
    return count


def _is_bulk_repack(se_name):
    return _repack_source_batch_count(se_name) > _MAX_LINEAGE_SOURCE_BATCHES


def _repack_related_batches(batch, max_hops=6):
    """All batches linked to `batch` through submitted Repack Stock Entries
    of the same item or the same base article (colour change), in either
    direction (source <-> target), including
    `batch` itself. E.g. -WOC repacked to -WOC-1, part of which was repacked
    to -WOC-VL, gives {-WOC, -WOC-1, -WOC-VL} for any of the three.

    Repacks that produce no output of the same base article, and bulk
    repacks (more than _MAX_LINEAGE_SOURCE_BATCHES source batches, e.g. the
    cutting-waste RP/26/07043), are not lineage and are skipped — following
    them groups unrelated batches together and fans the walk out until the
    request times out.

    Reads batch numbers from both Stock Entry Detail.batch_no and the v15
    Serial and Batch Bundle entries, since either may carry them. Cached
    per request; callers only reach for it when an exact batch match fails."""
    if not batch:
        return set()
    # frappe.local is a werkzeug Local: it has no __dict__, so store the
    # per-request cache as a plain attribute instead.
    cache = getattr(frappe.local, "_repack_family_cache", None)
    if cache is None:
        cache = {}
        frappe.local._repack_family_cache = cache
    if batch in cache:
        return cache[batch]

    family = {batch}
    frontier = {batch}
    for _hop in range(max_hops):
        entries = frappe.db.sql(
            """
            SELECT d.parent, d.item_code
            FROM `tabStock Entry Detail` d
            INNER JOIN `tabStock Entry` se ON se.name = d.parent
            WHERE d.batch_no IN %(b)s AND se.docstatus = 1 AND se.purpose = 'Repack'
            UNION
            SELECT sbb.voucher_no, sbb.item_code
            FROM `tabSerial and Batch Entry` sbe
            INNER JOIN `tabSerial and Batch Bundle` sbb ON sbb.name = sbe.parent
            INNER JOIN `tabStock Entry` se ON se.name = sbb.voucher_no
            WHERE sbe.batch_no IN %(b)s AND sbb.voucher_type = 'Stock Entry'
              AND sbb.docstatus = 1 AND se.docstatus = 1 AND se.purpose = 'Repack'
            """,
            {"b": tuple(frontier)},
        )
        found = set()
        for se_name, item_code in entries:
            # A repack may change the item code as well as the batch (a
            # colour change: SKF11772/WHITE/14.5X1.5 -> SKF11772/CRICKET
            # IVORY/14.5X1.5, RP/26/07070). Link batches of the same base
            # article (the code before the first "/"), so the collar and cuff
            # repacked in the same entry (SKF11771 vs SKF11772) stay apart.
            base = _base_article(item_code)
            se_rows = frappe.db.sql(
                """SELECT d.item_code, d.batch_no, IFNULL(d.t_warehouse, '') != ''
                   FROM `tabStock Entry Detail` d WHERE d.parent = %(se)s""",
                {"se": se_name},
            )
            # When the repack has an output of exactly this item, follow only
            # that item. Only a repack with no same-item output is a colour
            # change, and only then link by base article. Otherwise a repack
            # that re-batches several colours of one article at once
            # (RP/26/06980: navy, white and yellow SKF11355) chains every
            # colour together, and the family grows into thousands of
            # unrelated batches and the request times out ("Failed to fetch").
            if any(i == item_code and is_out for i, _b, is_out in se_rows):
                items = (item_code,)
            else:
                items = tuple({i for i, _b, _o in se_rows if i == item_code or _base_article(i) == base})
            if not items:
                continue
            # No output of this article -> the batch was only consumed
            # (waste/scrap), so nothing produced here is its lineage.
            if not any(is_out and i in items for i, _b, is_out in se_rows):
                continue
            if _is_bulk_repack(se_name):
                continue
            found.update(b for i, b, _o in se_rows if b and i in items)
            # Filtering the bundle lookup by item keeps it on an index — by
            # voucher_no alone it takes several seconds per repack.
            found.update(
                b for (b,) in frappe.db.sql(
                    """
                    SELECT sbe.batch_no FROM `tabSerial and Batch Entry` sbe
                    INNER JOIN `tabSerial and Batch Bundle` sbb ON sbb.name = sbe.parent
                    WHERE sbb.voucher_type = 'Stock Entry' AND sbb.voucher_no = %(se)s
                      AND sbb.item_code IN %(items)s AND sbb.docstatus = 1
                    """,
                    {"se": se_name, "items": items},
                ) if b
            )
        frontier = found - family
        if not frontier:
            break
        family |= frontier
        if len(family) > _REPACK_FAMILY_LIMIT:
            # Safety valve: a real roll lineage is a handful of batches. A
            # family this big means bulk repacks are being chained together;
            # stop rather than let the request run until it times out.
            break

    for b_ in family:
        cache[b_] = family
    return family


def _latest_repack(roll_no, batch, item_code, allowed_batches=None, max_hops=8, chosen_batch=None):
    """(batch, item_code) a roll sits in after its LAST repack.

    From `batch`, take the most recent submitted Repack that consumed it AND
    produced the same base article (see _base_article — colour changes
    count, e.g. SKF11772/WHITE -> SKF11772/CRICKET IVORY in RP/26/07070).
    Repacks with no such output are skipped: bulk cutting-waste repacks
    (RP/26/07041) consume a little of hundreds of batches without the roll
    ever being in them. Bulk repacks (see _is_bulk_repack) are skipped even
    when their output is the same base article. Repeat from that output
    until nothing later applies.

    If the last repack has several same-article outputs, the one on the
    Pick Order wins; otherwise the worker's chosen_batch decides (one of the
    outputs, or the batch that was repacked — i.e. this roll wasn't part of
    it). With neither, BatchChoiceRequired goes back to the app with every
    candidate so the worker can pick."""
    seen = {batch}
    path = [(batch, item_code)]
    stop = False
    for _hop in range(max_hops):
        repacks = frappe.db.sql(
            """
            SELECT DISTINCT se.name, se.posting_date, se.posting_time, se.creation
            FROM `tabStock Entry` se
            INNER JOIN `tabStock Entry Detail` d ON d.parent = se.name
            WHERE se.docstatus = 1 AND se.purpose = 'Repack'
              AND IFNULL(d.s_warehouse, '') != ''
              AND (d.batch_no = %(b)s OR d.serial_and_batch_bundle IN (
                    SELECT sbe.parent FROM `tabSerial and Batch Entry` sbe
                    WHERE sbe.batch_no = %(b)s))
            ORDER BY se.posting_date DESC, se.posting_time DESC, se.creation DESC
            """,
            {"b": batch},
            as_dict=True,
        )
        base = _base_article(item_code)
        nxt = None
        for se in repacks:
            # Bulk/waste repacks (RP/26/07043: 936 batches -> one SCRAP
            # batch) can produce the same base article — for plain SKF11355
            # rolls the SCRAP output is SKF11355/... — but the roll never
            # moved into that output, so it isn't the roll's next batch.
            if _is_bulk_repack(se.name):
                continue
            outs = set()
            for r in frappe.db.sql(
                """
                SELECT d.item_code, d.batch_no, d.serial_and_batch_bundle
                FROM `tabStock Entry Detail` d
                WHERE d.parent = %(se)s AND IFNULL(d.t_warehouse, '') != ''
                """,
                {"se": se.name},
                as_dict=True,
            ):
                if _base_article(r.item_code) != base:
                    continue
                if r.batch_no:
                    outs.add((r.batch_no, r.item_code))
                elif r.serial_and_batch_bundle:
                    outs.update(
                        (b, r.item_code) for (b,) in frappe.db.sql(
                            "SELECT batch_no FROM `tabSerial and Batch Entry` WHERE parent = %s",
                            r.serial_and_batch_bundle,
                        ) if b
                    )
            outs = sorted(o for o in outs if o[0] not in seen)
            if not outs:
                continue
            # Same rule as _repack_related_batches: if the repack has outputs
            # of exactly this item, the roll is in one of those. Other colours
            # of the same article are only candidates for a colour change.
            exact = [o for o in outs if o[1] == item_code]
            if exact:
                outs = exact
            if len(outs) > 1 and chosen_batch:
                if chosen_batch == batch:
                    # Worker says the roll is still in the batch that was
                    # repacked — it wasn't part of this repack.
                    stop = True
                    break
                picked = [o for o in outs if o[0] == chosen_batch]
                if picked:
                    outs = picked
            if len(outs) > 1 and allowed_batches:
                outs = [o for o in outs if o[0] in allowed_batches] or outs
            if len(outs) > 1:
                raise BatchChoiceRequired(
                    _(
                        "Roll {0}: batch {1} was repacked by {2} into more than one batch ({3}) "
                        "— select the batch this roll is in."
                    ).format(roll_no, batch, se.name, ", ".join(b for b, _i in outs)),
                    roll_no,
                    _batch_candidates(
                        [p for p in path if allowed_batches and p[0] in allowed_batches]
                        + [(batch, item_code)] + outs,
                        allowed_batches, se.name,
                    ),
                )
            nxt = outs[0]
            break
        if stop or not nxt:
            break
        batch, item_code = nxt
        seen.add(batch)
        path.append((batch, item_code))

    # The worker's explicit choice wins over the plan.
    if chosen_batch and any(p[0] == chosen_batch for p in path):
        return path[-1]

    # If the Pick Order explicitly plans an earlier batch of this chain (not
    # the latest), honour the plan: use the latest batch that is on it.
    if allowed_batches and path[-1][0] not in allowed_batches:
        planned = [p for p in path if p[0] in allowed_batches]
        if planned:
            return planned[-1]
    return path[-1]


def _batch_candidates(pairs, allowed_batches=None, repack=None):
    """[(batch, item_code)] -> de-duplicated candidate dicts for the app's
    batch picker, Pick Order batches first."""
    allowed_batches = allowed_batches or ()
    out, seen = [], set()
    for b, item in pairs:
        if not b or b in seen:
            continue
        seen.add(b)
        out.append({
            "batch": b,
            "item_code": item or frappe.db.get_value("Batch", b, "item"),
            "on_pick_order": b in allowed_batches,
            "repack": repack,
        })
    out.sort(key=lambda c: not c["on_pick_order"])
    return out


def _get_qi_roll(roll_no, batch_from_qr, allowed_batches=None, chosen_batch=None):
    """Finds an old roll in a submitted QI Report Details' Roll Details.

    QI roll numbers are not unique across reports, so the batch printed on
    the sticker (or, failing that, the Pick Order's allowed batches) is
    used to pick the right row. Returns a dict shaped like the Roll lookup
    in scan_pick_order_roll, plus qi_report."""
    # Fabric rolls live in QI Report Details (Roll Details, weight in Kgs);
    # collar/cuff rolls live in QI CC Report Details (CC Roll Details, counted
    # in Pcs - accepted_qty, falling back to total_qty). Check both.
    rows = frappe.db.sql(
        """
        SELECT q.name AS qi_report, 'QI Report Details' AS qi_doctype,
               q.item_code, q.batch_no AS batch, q.creation,
               d.roll_weight, NULL AS pcs_qty, 0 AS all_rejected,
               IFNULL(NULLIF(d.stock_uom, ''), q.stock_uom) AS stock_uom
        FROM `tabRoll Details` d
        INNER JOIN `tabQI Report Details` q ON q.name = d.parent
        WHERE d.parenttype = 'QI Report Details'
          AND d.parentfield = 'roll_details'
          AND d.roll_no = %(roll_no)s
          AND q.docstatus = 1
        UNION ALL
        SELECT q.name, 'QI CC Report Details',
               q.item_code, q.batch_no, q.creation,
               d.roll_weight, COALESCE(NULLIF(d.accepted_qty, 0), d.total_qty),
               IFNULL(d.accepted_qty, 0) = 0 AND IFNULL(d.rejected_qty, 0) > 0,
               IFNULL(NULLIF(d.stock_uom, ''), q.stock_uom)
        FROM `tabCC Roll Details` d
        INNER JOIN `tabQI CC Report Details` q ON q.name = d.parent
        WHERE d.parenttype = 'QI CC Report Details'
          AND d.parentfield = 'cc_roll_details'
          AND d.roll_no = %(roll_no)s
          AND q.docstatus = 1
        ORDER BY creation DESC
        """,
        {"roll_no": roll_no},
        as_dict=True,
    )
    if not rows:
        frappe.throw(_(
            "Roll {0} not found in any submitted QI Report Details or QI CC Report Details"
        ).format(roll_no))

    # Batches get repacked after QI (e.g. -WOC -> -WOC-1 -> -WOC-VL), so
    # the QI report's batch, the batch printed on the sticker and the
    # batch planned on the Pick Order can all differ while still being
    # the same physical fabric. Compare through the Repack lineage, not
    # by exact name.
    if batch_from_qr:
        exact = [r for r in rows if r.batch == batch_from_qr]
        if not exact:
            qr_family = _repack_related_batches(batch_from_qr)
            exact = [r for r in rows if r.batch in qr_family]
        rows = exact
        if not rows:
            frappe.throw(_(
                "Roll {0} with batch {1} not found in any submitted QI Report Details "
                "or QI CC Report Details"
            ).format(roll_no, batch_from_qr))
    if len(rows) > 1 and allowed_batches:
        narrowed = [r for r in rows if r.batch in allowed_batches] or [
            r for r in rows if _repack_related_batches(r.batch) & set(allowed_batches)
        ]
        if narrowed:
            rows = narrowed
    if len(rows) > 1:
        frappe.throw(_(
            "Roll {0} appears in more than one QI Report ({1}) — scan the sticker "
            "QR (it carries the batch) instead of typing the roll number"
        ).format(roll_no, ", ".join(r.qi_report for r in rows)))

    row = rows[0]

    # Record the roll against the batch the stock actually sits in now —
    # the Pick Order's planned batch — when it differs from the QI batch
    # only because of repacking. The Stock Entry then moves the right batch.
    row.qi_batch = row.batch
    row.qi_item_code = row.item_code

    # Always fetch the roll's details from its LAST repack: follow the QI
    # batch forward through every later Repack that turned it into the same
    # article (colour changes included), and record that batch + item.
    qi_batch = row.batch
    latest_batch, latest_item = _latest_repack(
        roll_no, row.batch, row.item_code, allowed_batches, chosen_batch=chosen_batch
    )
    if latest_batch != row.batch:
        row.batch, row.item_code = latest_batch, latest_item

    if chosen_batch:
        # Only a batch from this roll's own repack family can be chosen.
        if row.batch != chosen_batch:
            if chosen_batch not in _repack_related_batches(qi_batch):
                frappe.throw(_(
                    "Batch {0} is not part of roll {1}'s repack chain (QI batch {2})"
                ).format(chosen_batch, roll_no, qi_batch))
            row.batch = chosen_batch
            row.item_code = frappe.db.get_value("Batch", chosen_batch, "item") or row.item_code
        row.batch_chosen = True
    # Fallback for older plans: the Pick Order names a batch from the same
    # repack family that isn't the latest one.
    elif allowed_batches and row.batch not in allowed_batches:
        family = _repack_related_batches(row.batch)
        # A lot can be repacked in parts by separate entries: 26PTIN1689/PSS/
        # 11501-C1-DR went into -C1-DR-1 (RP/26/06982) and, a day later, its
        # 96 rejected pcs into -C1-DR-FM (RP/26/06994). _latest_repack only
        # follows the last one, so every roll of the lot landed in -FM. Look
        # through the QI batch's whole family for the planned batch as well.
        # Not for a fully rejected roll (it may really be in -FM), nor when the
        # sticker itself names a batch made after QI.
        if not row.all_rejected and batch_from_qr in (None, "", qi_batch):
            family = family | _repack_related_batches(qi_batch)
        candidates = sorted(family & set(allowed_batches))
        if batch_from_qr in candidates:
            candidates = [batch_from_qr]
        if len(candidates) == 1:
            row.batch = candidates[0]
            # The repack may also have changed the item (colour change), so
            # take the item from the batch the stock now sits in — the Stock
            # Entry must move that item, not the one on the QI report.
            row.item_code = frappe.db.get_value("Batch", row.batch, "item") or row.item_code
        elif len(candidates) > 1:
            raise BatchChoiceRequired(
                _(
                    "Roll {0} (QI batch {1}) was repacked into more than one batch on this "
                    "Pick Order ({2}) — select the batch this roll is in."
                ).format(roll_no, row.batch, ", ".join(candidates)),
                roll_no,
                _batch_candidates([(c, None) for c in candidates], allowed_batches),
            )
        # no candidates: leave as-is; _record_scan reports the batch mismatch
    uom = row.stock_uom or ("Pcs" if row.qi_doctype == "QI CC Report Details" else "Kgs")
    row.project = None
    row.total_qty = None
    if uom.lower() == "pcs":
        # _record_scan takes total_qty as the qty for Pcs rolls
        if not flt(row.pcs_qty):
            frappe.throw(_(
                "Roll {0} ({1}) has no piece count recorded"
            ).format(roll_no, row.qi_report))
        uom = "Pcs"
        row.total_qty = flt(row.pcs_qty)
    elif uom.lower() not in ("kg", "kgs"):
        frappe.throw(_(
            "Roll {0} ({1}) is in {2} — only Kgs or Pcs rolls can be picked"
        ).format(roll_no, row.qi_report, uom))
    row.stock_uom = uom
    return row


@frappe.whitelist()
def get_my_pick_orders():
    """Assignments given to the current user, still open (not yet
    Completed/Cancelled). Used by the "My Pick Orders" list page — includes
    each Assignment's in-progress scan progress (picked_qty / picked_rolls),
    since a Pending/In Progress Assignment's only progress lives in its
    persisted-but-unsubmitted scanned_rolls (once submitted, status flips to
    Completed and it drops out of this list entirely)."""
    require(FLOOR)
    assignments = frappe.get_all(
        "Roll Pick Assignment",
        filters={
            "assigned_to": frappe.session.user,
            "docstatus": 1,
            "status": ["in", ["Pending", "In Progress"]],
        },
        fields=[
            "name", "posting_date", "pick_type", "work_order", "project",
            "sales_order", "manufactured_qty",
            "source_warehouse", "target_warehouse", "pick_qty", "status",
        ],
        order_by="posting_date desc, creation desc",
    )
    if not assignments:
        return assignments

    names = [a.name for a in assignments]
    scan_rows = frappe.get_all(
        "Roll Pick Assignment Scan",
        filters={"parenttype": "Roll Pick Assignment", "parent": ["in", names]},
        fields=["parent", "qty"],
    )
    progress = {}
    for row in scan_rows:
        p = progress.setdefault(row.parent, {"qty": 0.0, "rolls": 0})
        p["qty"] += float(row.qty or 0)
        p["rolls"] += 1

    for a in assignments:
        p = progress.get(a.name, {"qty": 0.0, "rolls": 0})
        a["picked_qty"] = round(p["qty"], 3)
        a["picked_rolls"] = p["rolls"]

    return assignments


@frappe.whitelist()
def get_pick_order_detail(name):
    """Full detail for one Assignment: the fabric / collar / cuff targets
    (see get_pick_qty_targets — each checked against its own allowance, not
    blended into one number), whatever's
    already been picked in prior submitted sessions, and whatever's
    currently scanned-but-not-yet-submitted (persisted, so a worker
    resuming mid-way sees exactly where they left off)."""
    require(FLOOR)
    doc = frappe.get_doc("Roll Pick Assignment", name)
    _assert_assigned_to_me(doc)

    pick_qty = float(doc.pick_qty or 0)
    already_qty, already_rolls = _already_picked_qty(name)

    # The app adds this session's rolls to each target by their kind + UOM.
    already = pick_qty_by_group(already_rolls)
    pick_qty_summary = []
    for (kind, uom), target in get_pick_qty_targets(doc).items():
        low, high = tolerance_band(kind, uom, target)
        pick_qty_summary.append({
            "kind": kind,
            "uom": uom,
            "total_qty": round(target, 3),
            "already_picked_qty": round(already.get((kind, uom), 0.0), 3),
            "tolerance_min": low,
            "tolerance_max": high,
        })

    planned_map = _planned_batch_map(
        doc,
        [r.batch_no for r in (doc.scanned_rolls or [])] + [r.batch for r in already_rolls],
    )
    for r in already_rolls:
        r["planned_batch"] = planned_map.get(r.batch)

    scanned_rolls = [
        {
            "roll_no": r.roll_no,
            "item_code": r.item_code,
            "warehouse": r.warehouse,
            "batch_no": r.batch_no,
            "qty": r.qty,
            "uom": r.uom,
            "roll_weight": r.roll_weight,
            "qi_report": r.get("qi_report"),
            "planned_batch": planned_map.get(r.batch_no),
        }
        for r in (doc.scanned_rolls or [])
    ]
    for r, kind in zip(scanned_rolls, row_kinds(scanned_rolls)):
        r["kind"] = kind

    return {
        "name": doc.name,
        "posting_date": doc.posting_date,
        "status": doc.status,
        "pick_type": doc.pick_type,
        "roll_source": _roll_source(doc),
        "allow_old_roll_scan": cint(doc.get("allow_old_roll_scan")),
        "document_name": _resolve_document_name(doc),
        "sales_order": doc.sales_order,
        "purchase_order": doc.purchase_order,
        "subcontracting_order": doc.subcontracting_order,
        "manufactured_qty": doc.manufactured_qty,
        "project": doc.project,
        "source_warehouse": doc.source_warehouse,
        "target_warehouse": doc.target_warehouse,
        "execution_source_warehouse": doc.execution_source_warehouse or doc.source_warehouse,
        "execution_target_warehouse": doc.execution_target_warehouse or doc.target_warehouse,
        # pick_qty and the tolerance_min/max below it are the OLD blended
        # grand-total-across-all-UOMs numbers — kept for display/backward
        # compat only. They are NOT what gates submission any more; that's
        # pick_qty_summary now (fabric, collar and cuff checked independently).
        "pick_qty": pick_qty,
        "pick_qty_summary": pick_qty_summary,
        "tolerance_min": tolerance_band("", "Kgs", pick_qty)[0],
        "tolerance_max": tolerance_band("", "Kgs", pick_qty)[1],
        "already_picked_qty": round(already_qty, 3),
        "already_picked_rolls": already_rolls,
        "scanned_rolls": scanned_rolls,
        "total_weight": doc.total_weight,
        "item_wise_weight": [
            {"item_code": r.item_code, "total_weight": r.total_weight}
            for r in (doc.item_wise_weight or [])
        ],
        "batch_items": _batch_items_detail(doc),
        "remarks": doc.remarks,
    }


def _batch_items_detail(doc):
    """Planned Batch Items with their item_code and UOM, so the execution
    page can show picked-vs-planned per batch + item. The child row may not
    carry item_code itself, so it falls back to the Batch master's item."""
    rows = doc.batch_items or []
    batches = list({r.batch for r in rows if r.batch})
    batch_info = {}
    if batches:
        for b in frappe.get_all("Batch", filters={"name": ["in", batches]},
                                fields=["name", "item", "stock_uom"]):
            batch_info[b.name] = b
    out = []
    for r in rows:
        info = batch_info.get(r.batch) or {}
        out.append({
            "batch": r.batch,
            "item_code": r.get("item_code") or r.get("item") or info.get("item"),
            "uom": r.get("stock_uom") or info.get("stock_uom") or "Kgs",
            "qty": r.qty,
        })
    return out


@frappe.whitelist()
def update_pick_order_execution(pick_order, source_warehouse=None, target_warehouse=None):
    """Persists the worker's current Source/Target Warehouse choice for
    this execution session, independent of scanning. Call this whenever
    either dropdown changes so a resumed session (different device, next
    shift, after a refresh) shows the same choice rather than snapping
    back to the Assignment's original warehouses.

    Changing the Source Warehouse mid-session also rewrites the
    `warehouse` field on every roll already scanned this session
    (doc.scanned_rolls) to match, for every pick type (per-batch Batch
    Items warehouses are not used — see get_batch_warehouse_overrides).
    Rolls were recorded against whichever Source Warehouse was selected at
    the moment they were scanned, so leaving them on a stale value after
    the worker corrects the warehouse would silently misstate where that
    material actually came from."""
    require(FLOOR)
    doc = frappe.get_doc("Roll Pick Assignment", pick_order)
    _assert_assigned_to_me(doc)

    warehouse_changed = source_warehouse is not None and source_warehouse != doc.execution_source_warehouse

    if warehouse_changed:
        # Child-table rows are involved, so this needs a real save (not
        # db_set, which only ever touches the parent's own column).
        doc.execution_source_warehouse = source_warehouse
        batch_warehouse_overrides = get_batch_warehouse_overrides(pick_order)
        for row in (doc.scanned_rolls or []):
            row.warehouse = batch_warehouse_overrides.get(row.batch_no) or source_warehouse
        if target_warehouse is not None:
            doc.execution_target_warehouse = target_warehouse
        _save_assignment(doc)
    else:
        # No scanned rolls to touch — keep the previous lightweight,
        # non-modified-bumping writes for a plain warehouse selection.
        if source_warehouse is not None:
            doc.db_set("execution_source_warehouse", source_warehouse, update_modified=False)
        if target_warehouse is not None:
            doc.db_set("execution_target_warehouse", target_warehouse, update_modified=False)
    frappe.db.commit()
    return {"success": True}


@frappe.whitelist()
def scan_pick_order_roll(pick_order, roll_no, source_warehouse, chosen_batch=None):
    """Validates a freely-scanned roll against this Assignment's rules —
    NOT a pre-assigned list (there isn't one): Project match against the
    target Work Order (for "To Work Order" picks) and batch match. The
    roll's own warehouse field is not checked (see module docstring) —
    the scan is simply recorded against whichever Source Warehouse the
    worker currently has selected.

    On success, the roll is written immediately to the Assignment's
    scanned_rolls child table — this is the persistence layer: nothing
    lives only in the browser anymore, so a worker who closes the app
    before submitting can reopen the same Assignment and pick up exactly
    where they left off.

    If the roll's batch was repacked into several batches and the server
    can't tell which one it's in, nothing is recorded: the response is
    {"needs_batch_choice": True, "candidates": [...]} and the app asks the
    worker to pick one, then calls again with chosen_batch."""
    require(FLOOR)
    doc = frappe.get_doc("Roll Pick Assignment", pick_order)
    _assert_assigned_to_me(doc)

    if not source_warehouse:
        frappe.throw(_("Select a Source Warehouse first"))

    # roll_no may be the raw sticker text — parse it server-side so the
    # Roll vs QI sticker formats are handled in one place.
    roll_source = _roll_source(doc)
    roll_no, batch_from_qr = _parse_scanned_value(roll_no, roll_source)
    if not roll_no:
        frappe.throw(_("Empty scan"))

    if roll_source == QI_SOURCE:
        allowed = {r.batch for r in (doc.batch_items or []) if r.batch}
        _assert_not_stale_client_qi_scan(roll_no, batch_from_qr, allowed)
        try:
            roll = _get_qi_roll(roll_no, batch_from_qr, allowed, chosen_batch=chosen_batch or None)
        except BatchChoiceRequired as e:
            return _batch_choice_response(e, source_warehouse)
        return _record_scan(doc, roll_no, roll, source_warehouse)

    roll = frappe.db.get_value(
        "Roll", roll_no,
        ["item_code", "warehouse", "batch", "project", "roll_weight", "total_qty", "stock_uom",
         "subcontracting_order", "purchase_order"],
        as_dict=True,
    )
    if not roll:
        frappe.throw(_("Roll not found: {0}").format(roll_no))

    # Packed & manufactured. The roll must show up in at least one
    # submitted Roll Packing List that itself has a Stock Entry linked —
    # that Stock Entry is normally the Manufacture entry that produced
    # this roll's material. A Roll record can exist (e.g. created early
    # on the shop floor) without ever having gone through packing against
    # a real Stock Entry — such a roll isn't actually finished/moveable
    # stock yet, so it can't be picked.
    #
    # A cut roll never has a packing-list row of its own — only the roll
    # it was cut from does — so check the scanned roll_no's whole ancestor
    # chain, walking the "<parent>-<n>" naming convention (there's no DB
    # field for this; the Cut Rolls feature never added one). "31873-1"
    # checks as ["31873-1", "31873"]; a hypothetical "31873-1-2" would
    # check as ["31873-1-2", "31873-1", "31873"].
    roll_no_chain = [roll_no]
    base = roll_no
    while True:
        match = re.match(r"^(.*)-\d+$", base)
        if not match:
            break
        base = match.group(1)
        roll_no_chain.append(base)

    packed_against_stock_entry = frappe.db.sql(
        """
        select rpl.name
        from `tabRoll Packing List Item` rpli
        inner join `tabRoll Packing List` rpl on rpl.name = rpli.parent
        where rpli.roll_no in %(roll_no_chain)s
            and rpl.docstatus = 1
            and ifnull(rpl.stock_entry, '') != ''
        limit 1
        """,
        {"roll_no_chain": roll_no_chain},
    )
    # Greige rolls knitted by a subcontractor (or bought in) never go
    # through an in-house Manufacture + Roll Packing List — their stock
    # arrives via a submitted Subcontracting Receipt / Purchase Receipt.
    # Such a roll is real, moveable stock as long as its batch was
    # actually received, so accept it on that basis instead.
    if not packed_against_stock_entry and _is_received_external_roll(roll):
        packed_against_stock_entry = True

    # "Allow Old Roll Scan" on the Assignment: also accept rolls that never
    # went through a Roll Packing List and aren't linked to a receipt, as
    # long as their batch was brought into stock by a source document —
    # old manufactured rolls (Manufacture / Repack Stock Entry), bought-in
    # or subcontracted rolls without a PO/SCO on the Roll, and opening
    # stock (Material Receipt / Stock Reconciliation).
    allow_old = cint(doc.get("allow_old_roll_scan"))
    if not packed_against_stock_entry and allow_old and _batch_received_into_stock(roll.batch):
        packed_against_stock_entry = True

    if not packed_against_stock_entry:
        if allow_old:
            frappe.throw(_(
                "Roll {0} can't be picked: it is not in any submitted Roll Packing List with a "
                "Stock Entry, and its batch {1} was never brought into stock by a submitted "
                "Manufacture / Repack / Material Receipt Stock Entry, Purchase Receipt, "
                "Subcontracting Receipt or Stock Reconciliation"
            ).format(roll_no, roll.batch or _("(no batch)")))
        frappe.throw(_(
            "Roll {0} is not included in any submitted Roll Packing List with a Stock Entry "
            "(Manufacture) linked — it hasn't actually been packed/produced yet, so it can't "
            "be picked. For old rolls, tick 'Allow Old Roll Scan' on this Pick Order"
        ).format(roll_no))

    if doc.pick_type == "To Work Order" and doc.work_order:
        wo_project = frappe.db.get_value("Work Order", doc.work_order, "project")
        if wo_project and roll.project and not _same_project(roll.project, wo_project):
            frappe.throw(_(
                "Roll {0} belongs to Project {1}, but Work Order {2} belongs to Project {3} — "
                "rolls must match the target Work Order's project"
            ).format(roll_no, roll.project, doc.work_order, wo_project))

    return _record_scan(doc, roll_no, roll, source_warehouse)


def _same_project(roll_project, wo_project):
    """A roll's project matches the Work Order's when it is the same project
    or a numbered sub-project of it: PO rolls carry the PO row's Material
    Request name, e.g. 26PTIN1731-1 / 26PTIN1731-2 for project 26PTIN1731."""
    if roll_project == wo_project:
        return True
    suffix = roll_project[len(wo_project):] if roll_project.startswith(wo_project) else ""
    return suffix.startswith("-") and suffix[1:].isdigit()


def _batch_choice_response(e, source_warehouse):
    """BatchChoiceRequired -> the payload the app's batch picker shows, with
    each candidate's current stock in the selected Source Warehouse."""
    for c in e.candidates:
        try:
            c["qty_in_warehouse"] = flt(
                _batch_qty_in_warehouse(c["batch"], source_warehouse, c.get("item_code")), 3
            )
        except Exception:
            c["qty_in_warehouse"] = None
    return {
        "needs_batch_choice": True,
        "roll_no": e.roll_no,
        "message": str(e),
        "source_warehouse": source_warehouse,
        "candidates": e.candidates,
    }


def _planned_batch_map(doc, batches):
    """{scanned batch: Pick Order batch} for batches that aren't on the Pick
    Order themselves but are a repack of exactly one batch that is (a batch
    the worker chose in the picker). Lets the app count those rolls against
    the planned batch's progress row."""
    allowed = {r.batch for r in (doc.batch_items or []) if r.batch}
    out = {}
    if not allowed:
        return out
    for b in set(batches):
        if not b or b in allowed:
            continue
        hit = sorted(_repack_related_batches(b) & allowed)
        if len(hit) == 1:
            out[b] = hit[0]
    return out


def _is_received_external_roll(roll):
    """True when the roll came from a Subcontracting / Purchase Order and
    its batch has been received against a submitted, non-cancelled
    Subcontracting Receipt or Purchase Receipt."""
    if not roll.batch or not (roll.get("subcontracting_order") or roll.get("purchase_order")):
        return False

    receipt_types = ("Subcontracting Receipt", "Purchase Receipt")

    # v15 Serial and Batch Bundle path
    if frappe.db.sql(
        """
        select 1
        from `tabSerial and Batch Entry` sbe
        inner join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
        where sbe.batch_no = %(batch)s
            and sbb.voucher_type in %(types)s
            and sbb.docstatus = 1
            and sbb.is_cancelled = 0
            and sbb.type_of_transaction = 'Inward'
        limit 1
        """,
        {"batch": roll.batch, "types": receipt_types},
    ):
        return True

    # Legacy batch_no on the ledger (pre-bundle entries)
    return bool(frappe.db.sql(
        """
        select 1 from `tabStock Ledger Entry`
        where batch_no = %(batch)s
            and voucher_type in %(types)s
            and is_cancelled = 0
            and actual_qty > 0
        limit 1
        """,
        {"batch": roll.batch, "types": receipt_types},
    ))


# Used only when the Assignment has 'Allow Old Roll Scan' ticked.
# Vouchers that bring a batch INTO stock from outside the warehouse network.
# Plain transfers are excluded: they only move stock that already exists.
SOURCE_VOUCHER_TYPES = ("Purchase Receipt", "Subcontracting Receipt", "Stock Reconciliation")
SOURCE_STOCK_ENTRY_PURPOSES = ("Manufacture", "Repack", "Material Receipt")


def _batch_received_into_stock(batch):
    """True when `batch` has a submitted, non-cancelled inward from a source
    document: Purchase Receipt, Subcontracting Receipt, Stock Reconciliation,
    or a Stock Entry of purpose Manufacture / Repack / Material Receipt.
    Checks both the v15 Serial and Batch Bundle path and the legacy
    batch_no on the Stock Ledger (pre-bundle entries)."""
    if not batch:
        return False

    params = {
        "batch": batch,
        "types": SOURCE_VOUCHER_TYPES,
        "purposes": SOURCE_STOCK_ENTRY_PURPOSES,
    }

    if frappe.db.sql(
        """
        select 1
        from `tabSerial and Batch Entry` sbe
        inner join `tabSerial and Batch Bundle` sbb on sbb.name = sbe.parent
        left join `tabStock Entry` se
            on sbb.voucher_type = 'Stock Entry' and se.name = sbb.voucher_no
        where sbe.batch_no = %(batch)s
            and sbb.docstatus = 1
            and sbb.is_cancelled = 0
            and sbb.type_of_transaction = 'Inward'
            and (sbb.voucher_type in %(types)s or se.purpose in %(purposes)s)
        limit 1
        """,
        params,
    ):
        return True

    return bool(frappe.db.sql(
        """
        select 1
        from `tabStock Ledger Entry` sle
        left join `tabStock Entry` se
            on sle.voucher_type = 'Stock Entry' and se.name = sle.voucher_no
        where sle.batch_no = %(batch)s
            and sle.is_cancelled = 0
            and sle.actual_qty > 0
            and (sle.voucher_type in %(types)s or se.purpose in %(purposes)s)
        limit 1
        """,
        params,
    ))


def _record_scan(doc, roll_no, roll, source_warehouse):
    """Checks shared by both roll sources (batch match, de-duplication),
    then persists the scan to scanned_rolls. `roll` is a Roll lookup or a
    QI Report Details lookup (_get_qi_roll, which adds qi_report)."""
    pick_order = doc.name
    qi_report = roll.get("qi_report")

    # Batch match. If this Assignment has explicit batch_items rows —
    # "From Batch" / "To Sales Order" picks always have these (and have no
    # work_order), and a "To Work Order" pick may optionally be restricted
    # to specific batches this way too — the roll's batch must be one of
    # those named batches. This is checked first and independently of
    # work_order, since batch_items is the tighter, explicitly-supervisor-
    # set constraint whenever it's present.
    #
    # Only when there are no batch_items at all and this is a Work Order
    # pick do we fall back to the broader check: the roll's batch must be
    # one this Work Order actually produced, per its submitted Stock Entry
    # (Manufacture) finished-item rows — not just any batch of the same
    # item code sitting in the warehouse.
    if doc.batch_items:
        allowed_batches = {r.batch for r in doc.batch_items if r.batch}
        # Check the cheap exact match first: the repack-family walk is only
        # needed when the worker picked a batch that isn't on the Pick Order.
        chosen_repack_ok = (
            roll.get("batch_chosen") and roll.batch
            and roll.batch not in allowed_batches
            and (_repack_related_batches(roll.batch) & allowed_batches)
        )
        if not chosen_repack_ok and (not roll.batch or roll.batch not in allowed_batches):
            frappe.throw(_(
                "Roll {0}'s batch {1} is not one of the batches specified for this "
                "Pick Order ({2})"
            ).format(roll_no, roll.batch or _("(no batch)"), ", ".join(sorted(allowed_batches))))
    elif doc.work_order:
        valid_batches = _valid_batches_for_work_order(doc.work_order)
        if not valid_batches:
            frappe.throw(_(
                "No submitted Stock Entry (Manufacture) finished-goods batches found for "
                "Work Order {0} — cannot verify roll batches against it"
            ).format(doc.work_order))
        if not roll.batch or roll.batch not in valid_batches:
            frappe.throw(_(
                "Roll {0}'s batch {1} does not belong to Work Order {2}'s manufactured "
                "finished goods"
            ).format(roll_no, roll.batch or _("(no batch)"), doc.work_order))

    # Dedupe against rolls already submitted for this Assignment in a
    # prior completed session...
    linked_pick_lists = frappe.get_all(
        "Roll Wise Pick List",
        filters={"roll_pick_assignment": pick_order, "docstatus": 1},
        pluck="name",
    )
    prior_filters = {
        "roll_no": roll_no, "parenttype": "Roll Wise Pick List", "parent": ["in", linked_pick_lists],
    }
    if qi_report:
        # QI roll numbers repeat across reports — the same number from a
        # different report is a different physical roll.
        prior_filters["qi_report"] = qi_report
    if linked_pick_lists and frappe.db.exists("Roll Wise Pick Item", prior_filters):
        frappe.throw(_("Roll {0} has already been picked for this Order").format(roll_no))

    # ...and against rolls already scanned (persisted) THIS in-progress
    # session, whether from this device or an earlier one.
    if any(
        r.roll_no == roll_no and (r.get("qi_report") or None) == (qi_report or None)
        for r in (doc.scanned_rolls or [])
    ):
        frappe.throw(_("Roll {0} has already been scanned for this Order").format(roll_no))

    # Roll.warehouse is NOT a reliable "where is this roll right now" signal —
    # it's only ever pushed forward by roll_wise_pick_list_events.py, scoped
    # strictly to Stock Entries created via the (separate) Roll Wise Pick
    # List app, so it commonly reflects some unrelated past movement rather
    # than this pick session. The warehouse recorded against this scan
    # should be the Assignment's own per-batch override (Batch Items'
    # warehouse column — see get_batch_warehouse_overrides) when this
    # batch has one set, since that's the specific place the supervisor
    # identified for it; otherwise fall back to whichever blanket Source
    # Warehouse the worker currently has selected on the execution page —
    # that's what they physically walked to and scanned from. This mirrors
    # create_roll_picking_entry in knit.py, which resolves the same way
    # when it builds the final Stock Entry, so a roll's recorded warehouse
    # doesn't change between scan time and submission.
    batch_warehouse_overrides = get_batch_warehouse_overrides(pick_order)
    roll_warehouse = batch_warehouse_overrides.get(roll.batch) or source_warehouse

    qty = roll.total_qty if (roll.stock_uom or "").lower() == "pcs" else roll.roll_weight
    result = {
        "roll_no": roll_no,
        "item_code": roll.item_code,
        "warehouse": roll_warehouse,
        "batch_no": roll.batch,
        "qty": qty,
        "uom": roll.stock_uom or "Kgs",
        "roll_weight": roll.roll_weight,
        "qi_report": qi_report,
        "planned_batch": _planned_batch_map(doc, [roll.batch]).get(roll.batch),
    }
    result["kind"] = row_kinds([result])[0]

    doc.append("scanned_rolls", {
        "roll_no": result["roll_no"],
        "item_code": result["item_code"],
        "warehouse": result["warehouse"],
        "batch_no": result["batch_no"],
        "qty": result["qty"],
        "uom": result["uom"],
        "roll_weight": result["roll_weight"],
        "qi_report": result["qi_report"],
        "scanned_by": frappe.session.user,
        "scanned_at": now_datetime(),
    })
    doc.execution_source_warehouse = source_warehouse
    _save_assignment(doc)
    frappe.db.commit()

    return result


@frappe.whitelist()
def remove_scanned_roll(pick_order, roll_no, qi_report=None):
    """Removes a persisted (not-yet-submitted) roll from this Assignment's
    scan session — the server-side counterpart to the execution page's
    per-row remove button."""
    require(FLOOR)
    doc = frappe.get_doc("Roll Pick Assignment", pick_order)
    _assert_assigned_to_me(doc)

    before = len(doc.scanned_rolls or [])
    def _matches(r):
        if r.roll_no != roll_no:
            return False
        return not qi_report or r.get("qi_report") == qi_report

    doc.set("scanned_rolls", [r for r in (doc.scanned_rolls or []) if not _matches(r)])
    if len(doc.scanned_rolls) == before:
        frappe.throw(_("Roll {0} was not found in this session").format(roll_no))

    _save_assignment(doc)
    frappe.db.commit()
    return {"success": True}


@frappe.whitelist()
def update_scanned_roll_qty(pick_order, roll_no, qty, qi_report=None):
    """Lets the worker correct the qty of a persisted (not-yet-submitted)
    scanned roll — only for Pick Orders whose Roll Source is
    'QI Report Details'. Old QI rolls carry whatever weight was keyed into
    the QI report, which is often off from the roll's actual weight on the
    scale today, so the picker overrides it here.

    Only scanned_rolls.qty changes. roll_weight is left as the original QI
    weight (kept for reference / audit), and submit_pick_order builds the
    Roll Wise Pick List and Stock Entry from qty, so the edited figure is
    what actually moves. The tolerance is still enforced on submit
    against the edited totals."""
    require(FLOOR)
    doc = frappe.get_doc("Roll Pick Assignment", pick_order)
    _assert_assigned_to_me(doc)

    if _roll_source(doc) != QI_SOURCE:
        frappe.throw(_("Roll qty can only be edited when Roll Source is 'QI Report Details'"))

    qty = flt(qty, 3)
    if qty <= 0:
        frappe.throw(_("Qty must be greater than zero"))

    matches = [
        r for r in (doc.scanned_rolls or [])
        if r.roll_no == roll_no and (not qi_report or r.get("qi_report") == qi_report)
    ]
    if not matches:
        frappe.throw(_("Roll {0} was not found in this session").format(roll_no))
    if len(matches) > 1:
        frappe.throw(_("Roll {0} matches more than one scanned row — refresh and try again").format(roll_no))

    row = matches[0]
    row.qty = qty
    _save_assignment(doc)
    frappe.db.commit()

    return {
        "roll_no": row.roll_no,
        "item_code": row.item_code,
        "warehouse": row.warehouse,
        "batch_no": row.batch_no,
        "qty": row.qty,
        "uom": row.uom,
        "roll_weight": row.roll_weight,
        "qi_report": row.get("qi_report"),
    }


@frappe.whitelist()
def submit_pick_order(pick_order, posting_date, submit_stock_entry=1):
    """Final submission for a Pick Order Execution session. Builds the
    picked-rolls list from what's persisted server-side (scanned_rolls) —
    NOT from anything the client passes in — so the source of truth for
    what actually gets moved is always the Assignment's own saved scan
    history, not a client-supplied payload. Delegates the actual Roll
    Wise Pick List + Stock Entry creation (and the authoritative
    tolerance check) to knit.create_roll_picking_entry, then clears
    scanned_rolls now that they've become a real, submitted pick list —
    this is the one and only pick entry this Assignment will ever
    produce.

    submit_stock_entry controls only the Stock Entry's docstatus — the
    Roll Wise Pick List is ALWAYS created and submitted either way, since
    that's the record of what was picked. Pass 0 ("Create Pick Entry -
    Draft") to leave the Stock Entry as a draft for someone to review and
    submit manually later (e.g. a supervisor sign-off before material
    actually moves); pass 1 (default, "Create Pick Entry - Submit") for
    the normal immediate-submit flow."""
    require(FLOOR)
    doc = frappe.get_doc("Roll Pick Assignment", pick_order)
    _assert_assigned_to_me(doc)

    if not doc.scanned_rolls:
        frappe.throw(_("Scan at least one roll before submitting"))

    source_warehouse = doc.execution_source_warehouse or doc.source_warehouse
    target_warehouse = doc.execution_target_warehouse or doc.target_warehouse

    rolls = [
        {
            "roll_no": r.roll_no,
            "item_code": r.item_code,
            "batch_no": r.batch_no,
            "qty": r.qty,
            "uom": r.uom,
            "roll_weight": r.roll_weight,
            "qi_report": r.get("qi_report"),
        }
        for r in doc.scanned_rolls
    ]

    result = create_roll_picking_entry(
        pick_type=doc.pick_type,
        document_name=_resolve_document_name(doc),
        source_warehouse=source_warehouse,
        target_warehouse=target_warehouse,
        posting_date=posting_date,
        project=doc.project,
        rolls=rolls,
        roll_pick_assignment=pick_order,
        submit_stock_entry=cint(submit_stock_entry),
    )

    # Now that these rolls are a real submitted pick list, clear the
    # in-progress scan session.
    doc.reload()
    doc.set("scanned_rolls", [])
    _save_assignment(doc)
    frappe.db.commit()

    return result


# ── Creating an Assignment (supervisor side) ────────────────────────────────
# Deliberately plain whitelisted Python, not a Server Script — see the note
# in knit.py's create_roll_picking_entry docstring on why: Server Scripts
# in this app have a history of existing only on production and never
# being fixture-exported, breaking on any fresh bench.

BUILDING_BYPASS_ROLES = {"System Manager"}


def _user_building(user=None):
    """The user's Assigned Building (User.assigned_building), or None when
    they see every building — no Assigned Building, or a System Manager."""
    user = user or frappe.session.user
    if BUILDING_BYPASS_ROLES & set(frappe.get_roles(user)):
        return None
    return frappe.db.get_value("User", user, "assigned_building") or None


def _warehouse_batch_rows(batch_no, building=None, txt="", start=0, page_len=0):
    """[(warehouse, batch qty)] for leaf, enabled warehouses — of `building`
    when given — warehouses holding the batch first (most stock first), then
    the rest alphabetically. page_len 0 = no limit."""
    limit = "limit %(page_len)s offset %(start)s" if cint(page_len) else ""
    return frappe.db.sql(
        f"""
        select w.name, ifnull(b.qty, 0) as qty
        from `tabWarehouse` w
        left join (
            select warehouse, sum(qty) as qty
            from (
                select sle.warehouse as warehouse, sle.actual_qty as qty
                from `tabStock Ledger Entry` sle
                where sle.is_cancelled = 0
                    and sle.docstatus = 1
                    and sle.batch_no = %(batch_no)s
                union all
                select sbe.warehouse as warehouse, sbe.qty as qty
                from `tabSerial and Batch Entry` sbe
                inner join `tabStock Ledger Entry` sle on sle.serial_and_batch_bundle = sbe.parent
                where sle.is_cancelled = 0
                    and sle.docstatus = 1
                    and sbe.batch_no = %(batch_no)s
            ) combined
            group by warehouse
        ) b on b.warehouse = w.name
        where w.is_group = 0
            and w.disabled = 0
            and (%(building)s = '' or w.building = %(building)s)
            and w.name like %(txt)s
        order by (ifnull(b.qty, 0) > 0) desc, ifnull(b.qty, 0) desc, w.name
        {limit}
        """,
        {
            "batch_no": batch_no or "",
            "building": building or "",
            "txt": f"%{txt}%" if txt else "%",
            "start": cint(start),
            "page_len": cint(page_len),
        },
    )


@frappe.whitelist()
def get_batch_pick_info(batch):
    """Create Pick Order → one Batch Items row: the batch's item and
    stock UOM (Roll Pick Batch Item fetches the same on save), plus the
    user's building warehouses with this batch's qty, stock-holding first."""
    require(FLOOR)
    info = frappe.db.get_value("Batch", batch, ["item", "stock_uom"], as_dict=True)
    if not info:
        frappe.throw(frappe._("Batch {0} not found").format(batch))
    building = _user_building()
    return {
        "batch": batch,
        "item": info.item,
        "stock_uom": info.stock_uom,
        "building": building,
        "warehouses": [
            {"warehouse": name, "qty": flt(qty, 3)}
            for name, qty in _warehouse_batch_rows(batch, building)
        ],
    }


@frappe.whitelist()
def get_pick_order_warehouses():
    """Create Pick Order warehouse lists: `source` = leaf, enabled
    warehouses of the user's building (Warehouse.building); `target` = every
    leaf, enabled warehouse (a pick can land in another building, e.g. a
    subcontractor's job-work warehouse)."""
    require(FLOOR)
    building = _user_building()
    all_wh = frappe.get_all(
        "Warehouse",
        filters={"is_group": 0, "disabled": 0},
        fields=["name", "building"],
        order_by="name asc",
        limit_page_length=0,
    )
    source = [w.name for w in all_wh if not building or w.building == building]
    return {"building": building, "source": source, "target": [w.name for w in all_wh]}


@frappe.whitelist()
def search_work_orders(txt=None):
    require(FLOOR)
    filters = {}
    if txt:
        filters["name"] = ["like", f"%{txt}%"]
    return frappe.get_all(
        "Work Order",
        filters=filters,
        fields=["name", "production_item", "status", "project"],
        limit=50,
        order_by="modified desc",
    )


@frappe.whitelist()
def search_sales_orders(txt=None):
    require(FLOOR)
    filters = {"docstatus": 1}
    if txt:
        filters["name"] = ["like", f"%{txt}%"]
    return frappe.get_all(
        "Sales Order",
        filters=filters,
        fields=["name", "customer", "status"],
        limit=50,
        order_by="modified desc",
    )


@frappe.whitelist()
def search_batches(txt=None):
    require(FLOOR)
    filters = {}
    if txt:
        filters["name"] = ["like", f"%{txt}%"]
    return frappe.get_all(
        "Batch",
        filters=filters,
        fields=["name", "item", "batch_qty"],
        limit=50,
        order_by="modified desc",
    )


@frappe.whitelist()
def search_assignable_users(txt=None):
    require(FLOOR)
    filters = {"enabled": 1}
    if txt:
        filters["full_name"] = ["like", f"%{txt}%"]
    return frappe.get_all(
        "User",
        filters=filters,
        fields=["name", "full_name"],
        limit=30,
        order_by="full_name asc",
    )


@frappe.whitelist()
def create_pick_order(pick_type, source_warehouse, target_warehouse, assigned_to, pick_qty=None,
                       document_name=None, project=None, remarks=None, sales_order=None,
                       batch_items=None, purchase_order=None, subcontracting_order=None,
                       roll_source=None, outward_request=None):
    """Creates + submits a Roll Pick Assignment.

    outward_request: optional — links the Assignment to an Outward
    Request so that request's Status moves to "Roll Pick Assigned" (and
    on through Picked / Completed, see outward_request_events.py).

    For "From Work Order" / "Manual Roll Pick", pick_qty is the
    supervisor-entered target weight, as before.

    For "From Batch" / "To Sales Order", pick_qty is NOT taken from the
    caller — it's derived from the batch_items rows (sum of qty), mirroring
    Roll Pick Assignment.set_pick_qty_from_batch_items() which recomputes
    the same total server-side on save. "To Sales Order" additionally
    requires a Sales Order to link.

    "To Work Order" is a middle case: batch_items is OPTIONAL. Leave it
    empty and this behaves exactly like "From Work Order" — supervisor
    sets a free-scan target weight, worker can scan any roll belonging to
    the Work Order's own manufactured finished goods. Add one or more
    Batch/Qty rows and the pick gets restricted to exactly those
    batches — pick_qty is then derived from their sum (same as "From
    Batch"), and scan_pick_order_roll() enforces the roll's batch is one
    of the named ones instead of just "any batch this Work Order
    produced". One row covers the single-batch case; multiple rows cover
    the multi-batch case — same child table either way.
    """
    require(FLOOR)
    if not assigned_to:
        frappe.throw(_("Assigned To is required"))

    batch_items = frappe.parse_json(batch_items) if isinstance(batch_items, str) else (batch_items or [])
    mandatory_batch_items_types = ("From Batch", "To Sales Order")
    # "To Subcontracting Order": optional too — an Outward Request against
    # a subcontracting PO passes its batch rows here, which gives the pick
    # per-UOM targets (Kgs fabric + Pcs collars/cuffs) and restricts scans
    # to exactly those batches.
    optional_batch_items_types = ("To Work Order", "To Subcontracting Order")
    uses_batch_items = pick_type in mandatory_batch_items_types or (
        pick_type in optional_batch_items_types and bool(batch_items)
    )

    if uses_batch_items:
        if pick_type in mandatory_batch_items_types and not batch_items:
            frappe.throw(_("Add at least one Batch / Qty row"))
        for row in batch_items:
            if not row.get("batch") or float(row.get("qty") or 0) <= 0:
                frappe.throw(_("Each row needs a Batch and a Qty greater than zero"))
        pick_qty = sum(float(row.get("qty") or 0) for row in batch_items)
    else:
        pick_qty = float(pick_qty or 0)
        if pick_qty <= 0:
            frappe.throw(_("Pick Qty must be greater than zero"))

    if pick_type == "To Sales Order" and not sales_order:
        frappe.throw(_("Sales Order is required for a 'To Sales Order' pick"))
    if pick_type == "To Subcontracting Order" and not subcontracting_order:
        frappe.throw(_("Subcontracting Order is required for a 'To Subcontracting Order' pick"))

    company = frappe.db.get_value("Warehouse", source_warehouse, "company")
    if not company:
        frappe.throw(_("Could not determine Company from Source Warehouse"))

    doc = frappe.new_doc("Roll Pick Assignment")
    doc.company = company
    doc.status = "Pending"
    doc.pick_type = pick_type
    doc.source_warehouse = source_warehouse
    doc.target_warehouse = target_warehouse
    doc.assigned_to = assigned_to
    doc.pick_qty = pick_qty
    if roll_source:
        if roll_source not in ("Roll", QI_SOURCE):
            frappe.throw(_("Roll Source must be 'Roll' or '{0}'").format(QI_SOURCE))
        doc.roll_source = roll_source

    if pick_type in ("From Work Order", "To Work Order") and document_name:
        doc.work_order = document_name
        if not project:
            project = frappe.db.get_value("Work Order", document_name, "project")
    if pick_type == "To Sales Order" and sales_order:
        doc.sales_order = sales_order
    if pick_type == "To Subcontracting Order" and subcontracting_order:
        doc.subcontracting_order = subcontracting_order
        if purchase_order:
            doc.purchase_order = purchase_order
    if uses_batch_items:
        for row in batch_items:
            doc.append("batch_items", {
                "batch": row.get("batch"),
                "qty": row.get("qty"),
                # Planning hint: where this batch's qty sits (one batch can
                # be split over several rows/warehouses). Item and Stock UOM
                # are fetched from the Batch on save.
                "warehouse": row.get("warehouse") or None,
            })
    if project:
        doc.project = project
    if remarks:
        doc.remarks = remarks
    if outward_request:
        if frappe.db.get_value("Outward Request", outward_request, "request_status") == "Completed":
            frappe.throw(_("Outward Request {0} is already Completed").format(outward_request))
        active = frappe.get_all(
            "Roll Pick Assignment",
            filters={"outward_request": outward_request, "docstatus": 1,
                     "status": ["!=", "Cancelled"]},
            pluck="name", limit=1,
        )
        if active:
            frappe.throw(_("Outward Request {0} already has Roll Pick Assignment {1}")
                         .format(outward_request, active[0]))
        doc.outward_request = outward_request

    doc.insert()
    doc.submit()
    frappe.db.commit()
    return {"success": True, "name": doc.name}
