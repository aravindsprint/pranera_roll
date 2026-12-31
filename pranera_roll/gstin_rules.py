"""
pranera_roll/gstin_rules.py

Plain rules behind the GSTIN Transfer pages (api/gstin_transfer.py). No
database access here, so they run without a site: tests/test_gstin_rules.py.

A GSTIN transfer is a sale from one of the company's own GSTINs to another:
same PAN (characters 3-12 of the GSTIN), different GSTIN. The sending side
makes a Sales Invoice; the receiving side makes a Purchase Receipt whose
`sales_invoice` field names that invoice.
"""
import re

QTY_EPSILON = 0.01
# Pick-list roll weights and the billed qty of a batch differ slightly (e.g.
# 354.8 picked, 355.0 billed). Within this, all rolls = the full billed qty.
FULL_BATCH_PCT = 0.02
# Rolls packed against a batch may not exceed the billed qty by more than this.
OVER_PACK_PCT = 0.05

PENDING, DRAFT, PARTIAL, RECEIVED = "Pending", "Draft Receipt", "Partly Received", "Received"

# GST state code -> (state, short name in the tax template names, letter in the receipt series)
STATES = {
    "33": ("Tamil Nadu", "TN", "T"),
    "27": ("Maharashtra", "MH", "M"),
    "24": ("Gujarat", "GJ", "S"),
    "23": ("Madhya Pradesh", "MP", ""),
}
# Sales Invoice series per (from state, to state), as used on erp.pranera.in
SALES_SERIES = {("33", "27"): "PTMH", ("33", "24"): "PTST", ("24", "33"): "STPT", ("27", "33"): "MHPT"}

# Invoice series for sales to customers, per state we sell from
CUSTOMER_SERIES = {"27": "MHGB"}


def flt(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def is_own_transfer(from_gstin, to_gstin):
    a, b = (from_gstin or "").strip(), (to_gstin or "").strip()
    return len(a) == 15 and len(b) == 15 and a != b and a[2:12] == b[2:12]


def state_name(gstin):
    code = (gstin or "")[:2]
    return STATES[code][0] if code in STATES else code


def state_short(gstin):
    code = (gstin or "")[:2]
    return STATES[code][1] if code in STATES else code


def receipt_series_prefix(from_gstin, to_gstin):
    """IRECTM for Tamil Nadu -> Maharashtra."""
    letters = [STATES.get((g or "")[:2], ("", "", ""))[2] for g in (from_gstin, to_gstin)]
    return "IREC" + "".join(letters) if all(letters) else None


def sales_series_prefix(from_gstin, to_gstin):
    return SALES_SERIES.get(((from_gstin or "")[:2], (to_gstin or "")[:2]))


def choose_series(options, prefix, year, month):
    """The option for `prefix` in the financial year of the date (Apr-Mar):
    IRECTM + Dec 2026 -> "IRECTM26/.#". None when it isn't in the list."""
    if not prefix:
        return None
    fy = (year if month >= 4 else year - 1) % 100
    for opt in options or []:
        if re.match(rf"^{re.escape(prefix)}{fy:02d}/", (opt or "").strip()):
            return opt.strip()
    return None


# ── Lines: invoiced vs received ───────────────────────────────────────────

def build_lines(invoice_rows, return_rows=()):
    """One line per (item, batch) from the invoice rows, less credit notes."""
    lines = {}
    for r in invoice_rows:
        key = (r["item_code"], r.get("batch_no") or "")
        line = lines.setdefault(key, {
            "item_code": key[0], "batch": key[1], "uom": r.get("stock_uom") or "",
            "item_name": r.get("item_name") or "", "qty": 0.0, "received": 0.0, "in_draft": 0.0,
        })
        line["qty"] += flt(r.get("stock_qty"))
    for r in return_rows:
        line = lines.get((r["item_code"], r.get("batch_no") or ""))
        if line:
            line["qty"] = max(0.0, line["qty"] - abs(flt(r.get("stock_qty"))))
    return list(lines.values())


def apply_receipts(lines, receipt_rows):
    """Adds receipt qty to the lines. A receipt row with the same item + batch
    goes to that line; one whose batch is missing or different fills whatever
    is still open on that item. Anything left over is returned as `extra`."""
    by_key = {(l["item_code"], l["batch"]): l for l in lines}
    loose, extra = [], []

    def add(line, qty, docstatus):
        line["received" if docstatus == 1 else "in_draft"] += qty

    for r in receipt_rows:
        line = by_key.get((r["item_code"], r.get("batch_no") or ""))
        if line:
            add(line, flt(r["stock_qty"]), r["docstatus"])
        else:
            loose.append(r)
    for r in loose:
        left = flt(r["stock_qty"])
        for line in lines:
            if left <= QTY_EPSILON:
                break
            if line["item_code"] != r["item_code"]:
                continue
            open_qty = line["qty"] - line["received"] - line["in_draft"]
            if open_qty > QTY_EPSILON:
                take = min(open_qty, left)
                add(line, take, r["docstatus"])
                left -= take
        if left > QTY_EPSILON:
            extra.append({"item_code": r["item_code"], "batch": r.get("batch_no") or "", "qty": round(left, 3)})
    for line in lines:
        for f in ("qty", "received", "in_draft"):
            line[f] = round(line[f], 3)
        line["balance"] = round(max(0.0, line["qty"] - line["received"] - line["in_draft"]), 3)
    return extra


def transfer_status(lines, receipts):
    """receipts: [{docstatus}] of the invoice, cancelled ones left out."""
    if not [r for r in receipts if r["docstatus"] < 2]:
        return PENDING
    if all(l["qty"] - l["received"] <= QTY_EPSILON for l in lines):
        return RECEIVED
    if any(r["docstatus"] == 0 for r in receipts):
        return DRAFT
    return PARTIAL


# ── Rolls ─────────────────────────────────────────────────────────────────

def roll_key(batch, roll):
    """Roll numbers repeat across QI reports, so a roll is always batch + number."""
    return f"{batch or ''}|{str(roll or '').strip()}"


def parse_sticker(value):
    """(roll_no, batch or None, item or None) of a scanned sticker.
        item#batch#lot#roll   QI finish-roll sticker
        item#batch#roll  /  item#work order#roll   Roll stickers
        roll                  typed number"""
    parts = [p.strip() for p in (value or "").strip().split("#")]
    if len(parts) < 3:
        return ("", parts[1] or None, parts[0] or None) if len(parts) == 2 else (parts[0], None, None)
    return parts[-1], parts[1] or None, parts[0] or None


def receipt_qty(balance, open_rolls_qty, received_qty, all_received):
    """Qty to receive on a batch from the rolls that were ticked.

    Every open roll arrived and their total is within 2% of the open qty:
    the full open qty, so weighing differences don't leave 0.2 kg pending.
    Otherwise the rolls' own total, never more than what is still open."""
    balance, received_qty = flt(balance), flt(received_qty)
    if all_received and abs(flt(open_rolls_qty) - balance) <= balance * FULL_BATCH_PCT:
        return round(balance, 3)
    return round(min(received_qty, balance), 3)


def over_packed(invoiced, packed):
    return flt(packed) > flt(invoiced) * (1 + OVER_PACK_PCT) + QTY_EPSILON


# ── Sale to a customer ────────────────────────────────────────────────────

def customer_series_prefix(from_gstin):
    return CUSTOMER_SERIES.get((from_gstin or "")[:2])


def supply_state(billing, shipping, by_shipping):
    """GST state code of the place of supply, "" if the addresses don't tell.
    Same rule as India Compliance (get_place_of_supply), which refuses an invoice
    whose taxes don't match it. by_shipping: Accounts Settings decides tax by
    the shipping address."""
    if billing.get("gst_category") == "Overseas":
        return shipping.get("gst_state_number") or "96"
    gstin = (by_shipping and shipping.get("gstin")) or billing.get("gstin")
    return gstin[:2] if gstin else ((shipping if by_shipping else billing).get("gst_state_number") or "")


def tax_kind(from_gstin, place_state, gst_category=""):
    """"IN" (CGST + SGST) or "OUT" (IGST). place_state: see supply_state.
    SEZ is always inter-state."""
    if gst_category == "SEZ":
        return "OUT"
    return "IN" if (from_gstin or "")[:2] == str(place_state or "").strip().zfill(2) else "OUT"


# ── Sales Orders of customers ─────────────────────────────────────────────

# The Sales Order form (its client script) ties these series to a company address
ORDER_SERIES_STATE = {**dict.fromkeys(
    ("PILAYA", "PDJO", "SOHO", "SOJV", "PTSI", "PHSO", "PISE", "PTMTO", "PFMTO", "UNISO"), "33"), "SURATSO": "24"}


def order_series_state(series):
    """State code a Sales Order series is tied to, "" when it is free."""
    m = re.match(r"[A-Z]+", series or "")
    return ORDER_SERIES_STATE.get(m.group(), "") if m else ""


def _fy(year, month):
    return f"{(year if month >= 4 else year - 1) % 100:02d}"


def series_of_year(series, options, year, month):
    """The saved series, moved on to the financial year of the date:
    PTSOL/26/.# -> PTSOL/27/.# from April 2027. None when it isn't on the list."""
    now = re.sub(r"\d\d(?=/\.)", _fy(year, month), series or "")
    return now if now and now in options else None


def new_series_problem(series, year, month):
    """Why a series typed on the page can't be added, "" if it can."""
    fy = _fy(year, month)
    if not re.fullmatch(rf"[A-Z][A-Z0-9/-]*{fy}/\.#+", series or ""):
        return f"Write the series like SOMH/{fy}/.#: capital letters, the year {fy}, then /.#"
    return ""


def order_pending(ordered, delivered, in_draft):
    return max(round(flt(ordered) - flt(delivered) - flt(in_draft), 3), 0.0)


def allot_to_order(lines, order_lines):
    """Links invoice rows to the lines of an order (sets so_detail and, when the
    row has none, its rate). A row goes to a line of its item with enough left,
    else one with something left, else the last. Rolls never weigh exactly what was
    ordered, so going over isn't stopped here. Returns the items not on the order."""
    left = {o["name"]: flt(o["pending"]) for o in order_lines}
    missing = []
    for line in lines:
        mine = [o for o in order_lines if o["item_code"] == line["item_code"]]
        if not mine:
            missing.append(line["item_code"])
            continue
        o = (next((x for x in mine if left[x["name"]] >= line["qty"] - QTY_EPSILON), None)
             or next((x for x in mine if left[x["name"]] > QTY_EPSILON), None) or mine[-1])
        line["so_detail"] = o["name"]
        line.setdefault("rate", flt(o["rate"]))
        left[o["name"]] -= line["qty"]
    return missing


def roll_positions(rows):
    """{roll key: last row} from one GSTIN's packing-list rows, oldest first.
    The last list a roll is on says where it stands."""
    out = {}
    for r in rows:
        out[r["key"]] = r
    return out


def roll_state(row):
    """"sold", "draft" (its receipt isn't submitted yet) or "in hand"."""
    if row["document_type"] == "Sales Invoice":
        return "sold"
    if row["document_type"] == "Warehouse":   # roll count
        return "in hand"
    return "in hand" if row["receipt_docstatus"] == 1 else "draft"


def pick_roll(hits, batch, item, related=()):
    """Which of `hits` (rows with the scanned number) the sticker means.
    -> (row or None, ambiguous). Roll numbers repeat across QI reports, so a
    sticker's batch must match, or be linked to it by a repack (`related`).
    A Roll record's sticker can carry a work order instead of the batch; its
    number is unique, so the item is enough."""
    if not hits:
        return None, False
    if not batch:
        return (hits[0], False) if len(hits) == 1 else (None, True)
    for test in (lambda r: r["batch"] == batch,
                 lambda r: r["batch"] in related,
                 lambda r: r["source"] == "Roll" and item and r["item_code"] == item):
        found = [r for r in hits if test(r)]
        if found:
            return (found[0], False) if len(found) == 1 else (None, True)
    return None, False


# ── Roll-wise stock ───────────────────────────────────────────────────────

def place_rolls(rolls, stock):
    """Puts rolls in hand under the stock they belong to.
    rolls: rows with batch + location (warehouse of their receipt / count);
    stock: {batch: {warehouse: qty}}. -> ({(warehouse, batch): [rolls]}, [rolls
    whose batch has no stock at all]). Moves between warehouses aren't recorded
    by roll, so a roll whose location has no stock left of the batch goes to the
    warehouse holding most of it."""
    placed, gone = {}, []
    for r in rolls:
        here = stock.get(r["batch"]) or {}
        if not here:
            gone.append(r)
            continue
        wh = r.get("location")
        if wh not in here:
            wh = max(sorted(here), key=lambda w: here[w])
        placed.setdefault((wh, r["batch"]), []).append(r)
    return placed, gone
