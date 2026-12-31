# Pranera Roll

Roll picking & roll management floor app for ERPNext — a trimmed duplicate of
`pranera_knit` containing only:

| Side menu        | Route                                   | What it does |
|------------------|-----------------------------------------|--------------|
| My Pick Orders   | `/roll-app/my-pick-orders`              | Roll Pick Assignments assigned to the logged-in user → opens **Pick Order Execution** (`/roll-app/roll-wise-pick-order-execution`): QR scan rolls, allowance fabric ±30 Kgs / collar ±150 Pcs / cuff ±300 Pcs (or 10% if less) each checked separately, change source/target warehouse, submit as Draft/Submitted Stock Entry |
| Create Pick Order | `/roll-app/create-pick-order`           | Supervisor creates + submits a Roll Pick Assignment (pick type, roll source, Work/Sales Order, warehouses, batch items or pick qty, assigned worker) |
| Outward Request  | `/roll-app/outward-request`             | Request to send material From one building To another against a Work Order (one request per WO) or subcontracted PO. Batch dropdown lists batch + warehouse pairs in the From building with stock, qty reserved by other open requests, and free qty |
| GSTIN Transfer   | `/roll-app/gstin-transfer`              | Invoices between our own GSTINs (opens on Tamil Nadu → Maharashtra) with their purchase receipt status: no receipt / draft / partly / received, and receipts booked into the wrong state or without GST. `?invoice=…` opens one invoice: receive it roll by roll (creates the Purchase Receipt), or add its packing lists |
| Sell to Own GSTIN | `/roll-app/gstin-sell`                 | Load a pick-list transfer, add / remove rolls by scanning → **draft** Sales Invoice with Roll Packing Lists linked |
| Stock            | `/roll-app/stock`                       | Two tabs. **Warehouse-wise**: batch stock in one warehouse (Stock Ledger balance) with roll numbers; scan a warehouse label, roll sticker or batch to jump/filter. **Batch-wise** (`?view=batch&batch=…`): search or scan a batch / roll sticker to see every warehouse holding it with live qty (auto-refreshes every 15s, changes highlighted), rolls and last movement; tap a warehouse or batch to jump between the tabs |
| Create Rolls     | `/roll-app/create-rolls`                | Cut Rolls / Purchase Order / Subcontract Order tabs, QR label printing |
| Rolls            | `/roll-app/rolls`                       | Search, view, edit, create, delete rolls; Roll Packing List; QR |

## Layout

```
pranera_roll/
├── frontend/                     Vue 3 + Vite PWA source  (npm run build → pranera_roll/public/roll_app)
└── pranera_roll/
    ├── hooks.py                  /roll-app route, doc_events (guarded), Roll Picker role fixture
    ├── utils.py                  knit_app_owns_hooks() guard
    ├── api/pick_order.py         worker-side pick-order endpoints + Create Pick Order
    ├── api/stock.py              Stock page: get_warehouse_stock, get_batch_stock, search_batches, resolve_scan
    ├── api/outward_request.py    Outward Request page: items, batch stock + reservations, save, pick assignment
    ├── api/gstin_transfer.py     GSTIN Transfer pages: tracking, draft Sales Invoice, packing lists, Purchase Receipt
    ├── gstin_rules.py            its rules without database access (tests/test_gstin_rules.py)
    ├── gstin_transfer_events.py  packing lists are cancelled with their invoice / receipt
    ├── outward_request_events.py one-request-per-WO / From / warehouse rules; status-tracking fallback
    ├── api/roll_pick.py          create_roll_picking_entry + helpers (from knit.py)
    ├── pick_qty_summary.py       Roll Pick Assignment.validate
    ├── roll_wise_pick_list_events.py   Stock Entry submit/cancel + Roll Wise Pick List.validate
    ├── patches/                  idempotent schema patches (copied from pranera_knit)
    ├── www/roll-app.{html,py}    SPA shell
    └── public/roll_app/          built PWA (committed)
```

## Running side-by-side with pranera_knit

Both apps can live on the same site (erp.pranera.in):

* Separate URL (`/roll-app` vs `/knit-app`), service-worker scope, IndexedDB
  (`PraneraRollDB`) and localStorage keys (`ROLL_*`), so the two PWAs never
  share or clobber cache.
* The doc_event handlers return immediately while `pranera_knit` is
  installed (it already runs the identical logic) and take over automatically
  if it's ever uninstalled.
* Patches are idempotent — no-ops where pranera_knit already applied them.

Still depends on the shared site Server Scripts: `knit_get_csrf`,
`knit_cut_roll`, `knit_create_po_so_roll`, `knit_get_po_items`,
`knit_get_so_items`, `knit_create_roll`, `knit_save_roll_data`,
`knit_delete_roll`.

## GSTIN Transfer

* ERPNext desk dashboard: `/app/gstin-transfer` (Page in Roll Module), same data as the Roll App page.
* The two sides are linked by `Purchase Receipt.sales_invoice`; rolls by `Roll Packing List.document_type /
  document_name` (one list per batch).
* **QI roll numbers are not Roll records.** Finished rolls are numbered by the QI reports and the numbers overlap
  with the Roll doctype, so they go into `Roll Packing List Item.qi_roll_no`; `roll_no` stays empty. Anything that
  reads packing lists of sales / receipts must look at both fields. pranera_roll_ledger only reads `roll_no`, so
  teach it `qi_roll_no` before turning the Roll Ledger on for Sales Invoice / Purchase Receipt.
* A warehouse can receive for a GSTIN when its Address has that GSTIN, its Building has that state, or its building
  already received for that GSTIN. Buildings another of our GSTINs sells from are never offered.
* Supplier, billing address and "received at" follow the last submitted receipt of the route; tax templates are
  `OUT STATE <state> - PSS`; series are `PTMH` (sale) and `IRECTM` (receipt). Each April add the new year's series.
* Deploying needs `bench --site erp.pranera.in migrate` (patch v1_5 adds the two packing-list fields).

## Sell to Customer

Draft invoice from Maharashtra to a customer, one row and one Roll Packing List per batch (`api/customer_sale.py`).

* A roll can be sold when the last packing list it is on belongs to a **submitted** receipt of that GSTIN.
* Batches received before receipts had roll lists: their rolls are taken from the QI report / Roll record and marked
  "no receipt list". Earlier sales of them were not recorded by roll, so only the batch's stock limits these.
* `IN STATE MH` or `OUT STATE MH` tax template by the place of supply (`gstin_rules.supply_state`).
* Optional sales order: the rows are linked to its lines, and rate, sales team and payment terms come from it. Only
  items on the order can be on that invoice. Without one it is a walk-in sale.
  Series `MHGB` (`gstin_rules.CUSTOMER_SERIES`; add a state there to sell from it).
* Cancelling the invoice cancels its lists; amending it links the same rolls again. Changing quantities or batches on
  the draft in ERPNext does **not** change its lists.
* A credit note does not put rolls back in hand.
* Deploying needs `migrate` (it creates the role).

## Customer Orders

Sales Orders of a state's customers (`api/customer_order.py`): draft, submit (through the Sales Order workflow, so its
roles apply), then "Sell rolls". Changing, closing and cancelling an order stay in ERPNext.

* **Number series**: a System Manager picks it on the page, or adds a new one to ERPNext's list. Kept as site default
  `pranera_roll_order_series_<state code>`. In April the app moves on to the new year's series (`PTSOL/27/.#`), which
  must be on ERPNext's list by then.
* The Sales Order form's browser rules are repeated on the server: CRM Deal, rates above 0, transporter with packing,
  series tied to another state (`gstin_rules.ORDER_SERIES_STATE`). Change them here when the form's script changes.
* Pending = ordered - delivered - on draft invoices. Selling more than pending is only warned about; ERPNext's own
  over-delivery limit applies on submit.
* Only orders of the selling GSTIN are offered: Tamil Nadu orders can't be sold from Maharashtra.

## Maharashtra Roll Stock and Roll Count

`api/roll_stock.py`. Stock is open (read only) to anyone with a GSTIN Transfer or Customer Sales role.

* Quantities are the Stock Ledger's. Rolls under them are the ones in hand by their packing lists; "not matched" is the
  difference: fabric not counted yet, or sold / moved in ERPNext without a roll list.
* **Roll Count** records rolls received before receipts had roll lists: one submitted Roll Packing List per batch,
  `Inward`, linked to the Warehouse. It never changes stock quantities. A batch's rolls can't exceed its stock there by
  more than 5%.
* Once a batch is counted, its rolls that were not counted can't be sold.
* A saved batch can be undone until one of its rolls is sold.
* Moves between Solapur warehouses are not recorded by roll. A roll is shown in the warehouse of its receipt or count,
  or, if that has none of the batch left, in the one holding most of it.

## Roles

| Role | Opens |
|---|---|
| Roll App User | All floor pages (pick orders, rolls, QI rolls, stock, verify, outward request) |
| GSTIN Transfer Sender | GSTIN Transfer, Sell to Own GSTIN, packing lists |
| GSTIN Transfer Receiver | GSTIN Transfer: receive only; Roll Count |
| Roll App Customer Sales | Sell to Customer, Customer Orders |
| System Manager | Everything |

* Rules: `pranera_roll/access.py`; menu and routes: `frontend/src/utils/access.js`, `meta.needs` in the router.
  **Every new whitelisted method should call `require(...)` first.**
* The roles add to ERPNext's permissions and never replace them.
* Patch v1_6 gives Roll App User to everyone who uses the app today. New users need the role added on their User.
* `/app/gstin-transfer` (desk) needs only the right to read Sales Invoices.
* Verify Rolls and roll creation call other apps' methods (`textiles_and_garments`, `knit_*` Server Scripts): the
  pages are hidden without the role, but those methods keep their own permission rules.
