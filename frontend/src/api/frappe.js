import { serverErrorText } from '@/utils/serverError.mjs'
// src/api/frappe.js — Pranera Roll App
// Trimmed copy of pranera_knit's API layer: only what My Pick Orders,
// Pick Order Execution, Create Rolls and Rolls actually use.
//
// Shared site-level Server Scripts still called from here (they live on
// erp.pranera.in, not in either app): knit_get_csrf, knit_cut_roll,
// knit_create_po_so_roll, knit_get_po_items, knit_get_so_items — and, from
// RollsPage, knit_create_roll / knit_save_roll_data / knit_delete_roll.

// ── Connectivity signal ───────────────────────────────────────────────────
// Any HTTP answer from the server (other than a gateway error) proves the
// network path works. useSync listens for this and flips the app back online
// even if its own probe failed/timed out — so a real request can never be
// blocked by a stale "offline" flag.
function signalServerReachable(res) {
  const s = res && res.status
  if (s && s !== 502 && s !== 503 && s !== 504) {
    try { window.dispatchEvent(new Event('roll:api-ok')) } catch { /* ignore */ }
  }
}

// ── CSRF ──────────────────────────────────────────────────────────────────
let _csrf = ''

function getCookieValue(name) {
  return document.cookie
    .split('; ')
    .find(r => r.startsWith(name + '='))
    ?.split('=')[1] || ''
}

export async function ensureCSRF() {
  // 1. Already cached
  if (_csrf) return _csrf
  // 2. Injected by Jinja (production). Ignore an unrendered "{{ csrf_token }}"
  //    placeholder — sending it makes every POST fail with "Invalid Request".
  if (window.csrf_token && !String(window.csrf_token).includes('{{')) { _csrf = window.csrf_token; return _csrf }
  // 3. Cookie fallback
  const cookie = getCookieValue('csrftoken') || getCookieValue('X-Frappe-CSRF-Token')
  if (cookie) { _csrf = cookie; return _csrf }
  // 4. Fetch from Server Script (dev proxy)
  try {
    const r = await fetch('/api/method/knit_get_csrf', { credentials: 'include' })
    if (r.ok) {
      const d = await r.json()
      if (d?.message) { _csrf = d.message; window.csrf_token = d.message }
      else console.warn('ensureCSRF: knit_get_csrf returned no token (no session/sid cookie?)')
    } else {
      console.warn('ensureCSRF: knit_get_csrf HTTP', r.status)
    }
  } catch(e) {
    console.warn('ensureCSRF: knit_get_csrf failed', e)
  }
  return _csrf
}

// Forget the cached CSRF token so the next ensureCSRF() call re-fetches it.
// Required after login/logout, since both actions issue a brand new session
// (and therefore a brand new token) — reusing the old one causes silent
// CSRFTokenError 403s on the very next authenticated request.
export function resetCSRF() {
  _csrf = ''
  window.csrf_token = ''
}

export async function initCSRF() {
  window.__FRAPPE_SESSION__ = {
    user: decodeURIComponent(getCookieValue('user_id') || '') || 'Guest',
    base_url: ''
  }
  // Pre-warm the token so first API call doesn't need to fetch it
  await ensureCSRF()
  // Keep csrf_token on the session object too — logout()/other callers read
  // it from here, and previously this field was silently dropped because
  // this function replaces window.__FRAPPE_SESSION__ wholesale.
  window.__FRAPPE_SESSION__.csrf_token = _csrf
  console.log('Session user:', window.__FRAPPE_SESSION__.user, '| CSRF:', _csrf ? '✓' : '✗')
}

// True once we've established the browser holds a real (non-Guest) Frappe
// session. Call initCSRF() first so window.__FRAPPE_SESSION__ is current.
export function isLoggedIn() {
  const user = window.__FRAPPE_SESSION__?.user
  return !!user && user !== 'Guest'
}

// ── Core fetch helpers ────────────────────────────────────────────────────
// ── Session expiry ────────────────────────────────────────────────────────
// The knit endpoints no longer allow Guest access. When a session expires
// (or is logged out elsewhere) the server answers 401/403 — previously those
// calls silently succeeded as "Guest", which is how 210 rolls ended up owned
// by Guest. Callers (notably the offline sync queue) must be able to tell
// "your session is gone, log in again" apart from a real server/validation
// error, so they can keep the work instead of marking it failed.
export class SessionExpiredError extends Error {
  constructor(message = 'Your session has expired. Please log in again.') {
    super(message)
    this.name = 'SessionExpiredError'
  }
}

export function isSessionExpiredError(err) {
  return !!err && (err instanceof SessionExpiredError || err.name === 'SessionExpiredError')
}

let _expiryAnnounced = false

function markSessionExpired() {
  if (window.__FRAPPE_SESSION__) window.__FRAPPE_SESSION__.user = 'Guest'
  resetCSRF()
  if (!_expiryAnnounced) {
    _expiryAnnounced = true
    try { window.dispatchEvent(new Event('knit:session-expired')) } catch { /* ignore */ }
  }
}

// Ask the server who we are. Only a definite "Guest"/unauthenticated answer
// counts as expired — a network failure here is NOT treated as a logout.
async function sessionIsGone() {
  try {
    const r = await fetch('/api/method/frappe.auth.get_logged_user', {
      credentials: 'include', cache: 'no-store'
    })
    if (r.status === 401 || r.status === 403) return true
    if (!r.ok) return false
    const d = await r.json().catch(() => ({}))
    return !d?.message || d.message === 'Guest'
  } catch {
    return false
  }
}

// Throws SessionExpiredError when a failed response is due to a missing
// session. A 403 can also mean "logged in but not permitted", so confirm
// with the server before deciding.
async function throwIfSessionExpired(res, data) {
  if (res.ok) return
  const authish = res.status === 401 || res.status === 403 ||
    /AuthenticationError|SessionExpired|CSRFTokenError/.test(String(data?.exc_type || data?.exc || ''))
  if (!authish) return
  if (await sessionIsGone()) {
    markSessionExpired()
    throw new SessionExpiredError()
  }
}

// Called after a successful login so a later expiry is announced again.
export function clearSessionExpiredFlag() { _expiryAnnounced = false }

export async function call(method, args = {}) {
  const token = await ensureCSRF()
  const body = new URLSearchParams()
  for (const [k, v] of Object.entries(args)) {
    // Skip omitted/absent params entirely rather than letting
    // URLSearchParams.append coerce `undefined`/`null` into the literal
    // string "undefined"/"null" — that string then reaches the Python
    // method as a real (invalid) value instead of the missing arg its
    // `=None` default expects, which for a Link field trips validation
    // with a confusing "Could not find <Field>: undefined" error.
    if (v === undefined || v === null) continue
    body.append(k, typeof v === 'object' ? JSON.stringify(v) : v)
  }
  let res
  try {
    res = await fetch(`/api/method/${method}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
        'X-Frappe-CSRF-Token': token
      },
      body: body.toString(),
      credentials: 'include'
    })
  } catch (e) {
    // The browser's bare "Failed to fetch" / "NetworkError…" / "Load failed":
    // no response came back at all (network drop, or the server took too
    // long and the connection was cut). The request may still have been
    // processed, so say that instead of the raw browser text.
    if (e instanceof TypeError) {
      const err = new Error(
        'No response from the server (the connection dropped or the request timed out). ' +
        'It may still have been saved — reopen the Pick Order to check if it was saved before trying again.'
      )
      err.name = 'NoResponseError'
      err.cause = e
      throw err
    }
    throw e
  }
  signalServerReachable(res)
  const data = await res.json().catch(() => ({}))
  await throwIfSessionExpired(res, data)
  if (!res.ok || data.exc) throw new Error(serverErrorText(data, res.status))
  return data
}

export async function getList(doctype, { filters = [], orFilters = [], fields = ['name'], limit = 200, start = 0, orderBy } = {}) {
  const params = new URLSearchParams({
    filters: JSON.stringify(filters),
    fields: JSON.stringify(fields),
    limit_page_length: limit,
    limit_start: start,
    ...(orFilters && orFilters.length ? { or_filters: JSON.stringify(orFilters) } : {}),
    ...(orderBy ? { order_by: orderBy } : {})
  })
  const res = await fetch(`/api/resource/${encodeURIComponent(doctype)}?${params}`, {
    credentials: 'include'
  })
  signalServerReachable(res)
  const data = await res.json().catch(() => ({}))
  await throwIfSessionExpired(res, data)
  if (!res.ok) throw new Error(serverErrorText(data, res.status))
  return data.data || []
}

// Paginated variant of getList — fetches EVERY matching row, not just the
// first page. Frappe's REST list endpoint silently truncates at whatever
// limit_page_length you pass, and with no explicit order_by it sorts by
// "modified desc" across the WHOLE doctype (not just this app's records) —
// so a plain single-request limit can drop rows in an unpredictable way
// (e.g. an entire warehouse building missing from the dropdown because its
// records happen to be older than 500 other, unrelated warehouses site-wide).
// Pages through with limit_start until a page comes back short.
export async function getAllList(doctype, { filters = [], orFilters = [], fields = ['name'], pageSize = 500, orderBy = 'name asc', maxPages = 40 } = {}) {
  const all = []
  let start = 0
  for (let page = 0; page < maxPages; page++) {
    const params = new URLSearchParams({
      filters: JSON.stringify(filters),
      fields: JSON.stringify(fields),
      limit_page_length: pageSize,
      limit_start: start,
      order_by: orderBy,
      ...(orFilters && orFilters.length ? { or_filters: JSON.stringify(orFilters) } : {})
    })
    const res = await fetch(`/api/resource/${encodeURIComponent(doctype)}?${params}`, {
      credentials: 'include'
    })
    signalServerReachable(res)
    const data = await res.json().catch(() => ({}))
    await throwIfSessionExpired(res, data)
    if (!res.ok) throw new Error(serverErrorText(data, res.status))
    const rows = data.data || []
    all.push(...rows)
    if (rows.length < pageSize) break // last page reached
    start += pageSize
  }
  return all
}

export async function getDoc(doctype, name) {
  const res = await fetch(
    `/api/resource/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`,
    { credentials: 'include' }
  )
  const data = await res.json().catch(() => ({}))
  await throwIfSessionExpired(res, data)
  if (!res.ok) throw new Error(serverErrorText(data, res.status))
  return data.data
}

export async function createDoc(doctype, doc) {
  const token = await ensureCSRF()
  const res = await fetch(`/api/resource/${encodeURIComponent(doctype)}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': token },
    body: JSON.stringify(doc),
    credentials: 'include'
  })
  const data = await res.json().catch(() => ({}))
  await throwIfSessionExpired(res, data)
  if (!res.ok) throw new Error(serverErrorText(data, res.status))
  return data.data
}

export async function updateDoc(doctype, name, doc) {
  const token = await ensureCSRF()
  const res = await fetch(
    `/api/resource/${encodeURIComponent(doctype)}/${encodeURIComponent(name)}`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'X-Frappe-CSRF-Token': token },
      body: JSON.stringify(doc),
      credentials: 'include'
    }
  )
  const data = await res.json().catch(() => ({}))
  await throwIfSessionExpired(res, data)
  if (!res.ok) throw new Error(serverErrorText(data, res.status))
  return data.data
}

// ── Domain helpers ────────────────────────────────────────────────────────
export const getEmployeeDetails = (username) =>
  getList('Employee', {
    filters: [['Employee', 'user_id', '=', username]],
    fields: ['*'],
    limit: 1
  })

// ── Lookup syncs (cached in IndexedDB by useSync / used by Create Rolls) ──
export const syncWarehouses = () => getAllList('Warehouse', { fields: ['name', 'warehouse_name', 'modified'],      pageSize: 500, orderBy: 'name asc' })

// Purchase Orders / Subcontracting Orders — used by the Roll-wise Pick List's
// "From Purchase Order" / "To|From Subcontracting Order" pick types. These were
// missing entirely before, so those pick types always showed "No matches".
export const syncPurchaseOrders = () =>
  getAllList('Purchase Order', {
    filters: [['Purchase Order', 'docstatus', '!=', 2]],
    fields: ['name', 'supplier', 'status', 'transaction_date', 'modified'],
    pageSize: 500,
    orderBy: 'modified desc'
  })

export const syncSubcontractingOrders = () =>
  getAllList('Subcontracting Order', {
    filters: [['Subcontracting Order', 'docstatus', '!=', 2]],
    fields: ['name', 'supplier', 'status', 'transaction_date', 'modified', 'purchase_order'],
    pageSize: 500,
    orderBy: 'modified desc'
  })

// ── Pick Order (supervisor-assigned pick tasks) ──────────────────────────────
export const getMyPickOrders = () =>
  call('pranera_roll.api.pick_order.get_my_pick_orders').then(r => r.message || [])

export const getPickOrderDetail = (name) =>
  call('pranera_roll.api.pick_order.get_pick_order_detail', { name }).then(r => r.message)

// chosenBatch: the batch the worker picked after the server answered
// { needs_batch_choice: true, candidates } (roll's batch was repacked into
// several batches). Omit on a normal scan.
export const scanPickOrderRoll = (pickOrder, rollNo, sourceWarehouse, chosenBatch = null) =>
  call('pranera_roll.api.pick_order.scan_pick_order_roll', {
    pick_order: pickOrder, roll_no: rollNo, source_warehouse: sourceWarehouse,
    ...(chosenBatch ? { chosen_batch: chosenBatch } : {})
  }).then(r => r.message)

export const removeScannedRoll = (pickOrder, rollNo, qiReport = null) =>
  call('pranera_roll.api.pick_order.remove_scanned_roll', {
    pick_order: pickOrder, roll_no: rollNo, qi_report: qiReport
  }).then(r => r.message)

// QI Report Details orders only — corrects a scanned roll's qty (the QI
// report weight is often off from the actual roll on the scale).
export const updateScannedRollQty = (pickOrder, rollNo, qty, qiReport = null) =>
  call('pranera_roll.api.pick_order.update_scanned_roll_qty', {
    pick_order: pickOrder, roll_no: rollNo, qty, qi_report: qiReport
  }).then(r => r.message)

// Persists the worker's Source/Target Warehouse choice for this execution
// session, independent of scanning — so a resumed session (refresh, next
// shift, different device) shows the same choice instead of snapping back
// to the Assignment's original warehouses. Pass only the one(s) that changed.
export const updatePickOrderExecution = (pickOrder, { sourceWarehouse, targetWarehouse } = {}) =>
  call('pranera_roll.api.pick_order.update_pick_order_execution', {
    pick_order: pickOrder,
    source_warehouse: sourceWarehouse,
    target_warehouse: targetWarehouse,
  }).then(r => r.message)

// submitStockEntry: true (default) submits the Stock Entry immediately —
// "Create Pick Entry - Submit". false leaves it as a draft for later
// review — "Create Pick Entry - Draft". The Roll Wise Pick List is always
// submitted either way; this only affects the Stock Entry's docstatus.
export const submitPickOrder = (pickOrder, postingDate, submitStockEntry = true) =>
  call('pranera_roll.api.pick_order.submit_pick_order', {
    pick_order: pickOrder, posting_date: postingDate,
    submit_stock_entry: submitStockEntry ? 1 : 0,
  }).then(r => r.message)

// ── Create Rolls page (Cut Rolls / Purchase Order / Subcontract Order) ──────
// Backed by Server Scripts already live on erp.pranera.in:
// knit_cut_roll, knit_create_po_so_roll, knit_get_po_items, knit_get_so_items.
// All three roll-creation paths share the same "next numeric roll_no, not a
// KCC-prefixed one" sequence (MAX(CAST(name AS UNSIGNED)) WHERE name REGEXP
// '^[0-9]+$'), enforced server-side — nothing to duplicate here.

export const getPOItems = (purchaseOrder) =>
  call('pranera_roll.api.order_items.get_po_items', { purchase_order: purchaseOrder }).then(r => r.message || [])

export const getSOItems = (subcontractingOrder) =>
  call('knit_get_so_items', { subcontracting_order: subcontractingOrder }).then(r => r.message || [])

export const createPOSORoll = (payload) =>
  call('knit_create_po_so_roll', payload).then(r => r.message)

export const cutRoll = (payload) =>
  call('knit_cut_roll', payload).then(r => r.message)

// Search rolls by roll no / item code / commercial name for the Cut Rolls
// picker on the Create Rolls page. Excludes cancelled rolls.
export const searchRollsForCut = (txt) =>
  getList('Roll', {
    filters: [['Roll', 'docstatus', '!=', 2]],
    orFilters: [
      ['Roll', 'name', 'like', `%${txt}%`],
      ['Roll', 'item_code', 'like', `%${txt}%`],
      ['Roll', 'commercial_name', 'like', `%${txt}%`]
    ],
    fields: [
      'name', 'item_code', 'item_name', 'commercial_name', 'color', 'width',
      'stock_uom', 'batch', 'roll_weight', 'total_qty', 'project',
      'work_order', 'purchase_order', 'subcontracting_order', 'job_card',
      'warehouse', 'knit_operator', 'knit_operator_name'
    ],
    limit: 25,
    orderBy: 'creation desc'
  })

// Batches for a given item — used by the Purchase Order / Subcontract Order
// tabs on the Create Rolls page (batch is optional there).
export const getBatchesForItemCode = (itemCode) =>
  getList('Batch', {
    filters: [['Batch', 'item', '=', itemCode]],
    fields: ['name', 'batch_id', 'item'],
    limit: 200,
    orderBy: 'creation desc'
  })

// ── Verify Rolls page ───────────────────────────────────────────────────────
// Backed by textiles_and_garments/api/verify_rolls.py (Textiles And Garments
// app). The put-away Stock Entry, its duplicate guard and the Roll.warehouse
// sync all live there.
const VR = 'textiles_and_garments.api.verify_rolls'

export const searchMaterialTransfers = (txt) =>
  call(`${VR}.search_material_transfers`, { txt }).then(r => r.message || [])

// scanned may be the raw 2D-barcode text (name, desk URL, print URL…) —
// the server works out the Stock Entry name.
export const getTransferForVerification = (scanned) =>
  call(`${VR}.get_transfer_for_verification`, { stock_entry: scanned }).then(r => r.message)

export const searchBins = (txt, nearWarehouse, company) =>
  call(`${VR}.search_bins`, { txt, near_warehouse: nearWarehouse, company }).then(r => r.message || [])

// rolls: [{ roll_no, bin }] — must cover every roll on the transfer.
export const createVerifiedTransfer = (stockEntry, rolls, postingDate, submit = true) =>
  call(`${VR}.create_verified_transfer`, {
    stock_entry: stockEntry, rolls, posting_date: postingDate, submit: submit ? 1 : 0,
  }).then(r => r.message)

// ── Create Pick Order (supervisor side) ─────────────────────────────────────
// pranera_roll/api/pick_order.py — ported from pranera_knit.
export const searchWorkOrdersForPickOrder = (txt) =>
  call('pranera_roll.api.pick_order.search_work_orders', { txt }).then(r => r.message || [])

export const searchSalesOrdersForPickOrder = (txt) =>
  call('pranera_roll.api.pick_order.search_sales_orders', { txt }).then(r => r.message || [])

export const searchBatchesForPickOrder = (txt) =>
  call('pranera_roll.api.pick_order.search_batches', { txt }).then(r => r.message || [])

export const searchAssignableUsers = (txt) =>
  call('pranera_roll.api.pick_order.search_assignable_users', { txt }).then(r => r.message || [])

// { building, source: [...], target: [...] } — source limited to the user's
// Assigned Building (all for System Managers / users without one).
export const getPickOrderWarehouses = () =>
  call('pranera_roll.api.pick_order.get_pick_order_warehouses').then(r => r.message)

// Batch Items row on Create Pick Order: { item, stock_uom, building,
// warehouses: [{ warehouse, qty }] } — the user's building, stock first.
export const getBatchPickInfo = (batch) =>
  call('pranera_roll.api.pick_order.get_batch_pick_info', { batch }).then(r => r.message)

export const createPickOrder = (payload) =>
  call('pranera_roll.api.pick_order.create_pick_order', payload).then(r => r.message)

// ── Stock page ───────────────────────────────────────────────────────────────
// pranera_roll/api/stock.py — ledger balances per warehouse, split into rolls.
export const getWarehouseStock = (warehouse) =>
  call('pranera_roll.api.stock.get_warehouse_stock', { warehouse }).then(r => r.message)

export const getBatchStock = (batch) =>
  call('pranera_roll.api.stock.get_batch_stock', { batch }).then(r => r.message)

export const searchBatches = (txt) =>
  call('pranera_roll.api.stock.search_batches', { txt }).then(r => r.message || [])

export const resolveStockScan = (value) =>
  call('pranera_roll.api.stock.resolve_scan', { value }).then(r => r.message)

// ── Outward Request ──────────────────────────────────────────────────────────
// pranera_roll/api/outward_request.py (rules: pranera_roll/outward_request_events.py).
// Status (Roll Pick Assigned → Picked → Completed) is maintained server-side
// from the linked pick chain, so the page only reads it.
const OR_API = 'pranera_roll.api.outward_request'

// { source, receipts, items, existing_request } — existing_request is set
// (and items empty) when the Work Order already has an Outward Request.
export const getOutwardRequestItems = ({ workOrder, purchaseOrder, fromBuilding, name }) =>
  call(`${OR_API}.get_outward_request_items`, {
    work_order: workOrder || undefined, purchase_order: purchaseOrder || undefined,
    from_building: fromBuilding || undefined, name: name || undefined,
  }).then(r => r.message)

export const saveOutwardRequest = (payload) =>
  call(`${OR_API}.save_outward_request`, payload).then(r => r.message)

export const getOutwardRequest = (name) =>
  call(`${OR_API}.get_outward_request`, { name }).then(r => r.message)

export const listOutwardRequests = ({ requestStatus, txt, sameDayApproval } = {}) =>
  call(`${OR_API}.list_outward_requests`, {
    request_status: requestStatus || undefined, txt: txt || undefined,
    same_day_approval: sameDayApproval || undefined,
  }).then(r => r.message || [])

export const getOutwardRequestConfig = () =>
  call(`${OR_API}.get_outward_request_config`).then(r => r.message)

export const approveOutwardSameDay = (name, remarks) =>
  call(`${OR_API}.approve_same_day`, { name, remarks: remarks || undefined }).then(r => r.message)

export const rejectOutwardSameDay = (name, remarks) =>
  call(`${OR_API}.reject_same_day`, { name, remarks }).then(r => r.message)

export const getBuildings = () =>
  call(`${OR_API}.get_buildings`).then(r => r.message || [])

export const searchWorkOrdersForOutward = (txt) =>
  call(`${OR_API}.search_work_orders`, { txt }).then(r => r.message || [])

export const searchPurchaseOrdersForOutward = (txt) =>
  call(`${OR_API}.search_purchase_orders`, { txt }).then(r => r.message || [])

// One option per (batch, warehouse) with stock_qty / reserved_qty /
// available_qty / unallocated_qty and the reservations behind them.
export const searchBatchStock = (itemCode, txt, { workOrder, purchaseOrder, fromBuilding, excludeRequest } = {}) =>
  call(`${OR_API}.search_batch_stock`, {
    item_code: itemCode, txt: txt || undefined,
    work_order: workOrder || undefined, purchase_order: purchaseOrder || undefined,
    from_building: fromBuilding || undefined, exclude_request: excludeRequest || undefined,
  }).then(r => r.message || [])

export const getOutwardPickDefaults = (name) =>
  call(`${OR_API}.get_pick_assignment_defaults`, { name }).then(r => r.message)

export const createOutwardRollPickAssignment = (payload) =>
  call(`${OR_API}.create_roll_pick_assignment`, payload).then(r => r.message)

// ── GSTIN Transfer (Tamil Nadu invoice → Maharashtra receipt) ────────────────
// pranera_roll/api/gstin_transfer.py (rules: pranera_roll/gstin_rules.py).
const GT_API = 'pranera_roll.api.gstin_transfer'
const gt = (method, args) => call(`${GT_API}.${method}`, args).then(r => r.message)

// { gstins, from_gstin, to_gstin, rows } — no route given: Tamil Nadu → Maharashtra
export const listGstinTransfers = ({ fromGstin, toGstin, fromDate, toDate, txt } = {}) =>
  gt('list_transfers', {
    from_gstin: fromGstin || undefined, to_gstin: toGstin || undefined,
    from_date: fromDate || undefined, to_date: toDate || undefined, txt: txt || undefined,
  })
export const getGstinTransfer = (name) => gt('get_transfer', { name })
export const getSuggestedRolls = (name) => gt('get_suggested_rolls', { name })
export const addPackingLists = (name, rolls) => gt('add_packing_lists', { name, rolls })
export const cancelPackingList = (packingList) => gt('cancel_packing_list', { packing_list: packingList })
export const getReceiptDefaults = (name) => gt('get_receipt_defaults', { name })
export const createGstinReceipt = (payload) => gt('create_receipt', payload)
export const getSellOptions = (fromGstin, toGstin) =>
  gt('get_sell_options', { from_gstin: fromGstin, to_gstin: toGstin })
export const searchPickTransfers = (txt) => gt('search_pick_transfers', { txt }).then(r => r || [])
export const getPickTransfer = (stockEntry, fromGstin) =>
  gt('get_pick_transfer', { stock_entry: stockEntry, from_gstin: fromGstin })
export const resolveSaleRoll = (value, { batches, fromGstin, invoice } = {}) =>
  gt('resolve_roll', { value, batches: batches || undefined, from_gstin: fromGstin, invoice })
export const createGstinSalesInvoice = (payload) => gt('create_sales_invoice', payload)

// ── Sell to Customer: pranera_roll/api/customer_sale.py ──────────────────────
const cs = (method, args) => call(`pranera_roll.api.customer_sale.${method}`, args).then(r => r.message)
export const getCustomerSaleOptions = () => cs('get_options')
export const searchSaleCustomers = (txt) => cs('search_customers', { txt }).then(r => r || [])
export const getSaleCustomer = (customer, gstin) => cs('get_customer', { customer, gstin })
export const getCustomerSaleRolls = (gstin, warehouse) => cs('get_rolls', { gstin, warehouse })
export const resolveCustomerSaleRoll = (value, gstin, warehouse) => cs('resolve_roll', { value, gstin, warehouse })
export const createCustomerInvoice = (payload) => cs('create_invoice', payload)

export const getOpenOrders = (customer, gstin) => cs('get_open_orders', { customer, gstin }).then(r => r || [])

// ── Customer Orders: pranera_roll/api/customer_order.py ──────────────────────
const co = (method, args) => call(`pranera_roll.api.customer_order.${method}`, args).then(r => r.message)
export const getOrderOptions = () => co('get_options')
export const listCustomerOrders = (gstin) => co('list_orders', { gstin }).then(r => r || [])
export const setOrderSeries = (gstin, series, add) => co('set_series', { gstin, series, add: add ? 1 : 0 })
export const getOrderCustomer = (customer, gstin) => co('get_customer', { customer, gstin })
export const searchDeals = (customer, txt) => co('search_deals', { customer, txt }).then(r => r || [])
export const searchOrderItems = (gstin, warehouse, txt) => co('search_items', { gstin, warehouse, txt }).then(r => r || [])
export const getLastRate = (itemCode, customer, gstin) => co('get_last_rate', { item_code: itemCode, customer, gstin })
export const createCustomerOrder = (payload) => co('create_order', payload)
export const submitCustomerOrder = (name) => co('submit_order', { name })

// ── Roll Stock / Roll Count: pranera_roll/api/roll_stock.py ──────────────────
const rs = (method, args) => call(`pranera_roll.api.roll_stock.${method}`, args).then(r => r.message)
export const getRollStock = (gstin) => rs('get_stock', { gstin: gstin || undefined })
export const getCountOptions = (gstin) => rs('get_count_options', { gstin: gstin || undefined })
export const checkCountRoll = (value, gstin, warehouse) => rs('check_roll', { value, gstin, warehouse })
export const saveRollCount = (payload) => rs('save_count', payload)
export const undoRollCount = (packingList, gstin) => rs('undo_count', { packing_list: packingList, gstin })
