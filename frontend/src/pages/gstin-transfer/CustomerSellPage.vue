<template>
  <div class="gt-page">
    <AppHeader title="Sell to Customer" active="customer-sell" :username="auth.username" :designation="auth.designation" :show-back="true" />
    <div class="gt-content">
      <div v-if="loadError" class="gt-msg gt-msg--error">{{ loadError }}</div>

      <div v-if="result" class="card">
        <h2 class="gt-h">Draft invoice {{ result.name }} created</h2>
        <p class="gt-sub">{{ result.rolls }} rolls are linked to it, {{ money(result.grand_total) }} with GST. Check it in ERPNext, then submit it there and make the e-invoice and e-way bill.</p>
        <div v-if="result.no_rate.length" class="gt-msg gt-msg--warn" style="margin-top:10px">No price for: {{ result.no_rate.join(', ') }}. Enter the rate before submitting.</div>
        <div v-else-if="result.no_tax" class="gt-msg gt-msg--warn" style="margin-top:10px">No GST was calculated. Check the item tax templates before submitting.</div>
        <div class="gt-btns" style="margin-top:14px">
          <a class="btn btn-primary" :href="deskUrl('sales-invoice', result.name)" target="_blank" rel="noopener">Open in ERPNext</a>
          <button class="btn btn-outline" @click="again">Sell more</button>
        </div>
      </div>

      <template v-else-if="sellers.length">
        <div class="card">
          <div class="gt-row gt-stack">
            <div v-if="sellers.length > 1">
              <label class="form-label" for="cs-from">Sell from</label>
              <select id="cs-from" class="form-input" v-model="gstin" :disabled="!!rolls.length" @change="pickSeller">
                <option v-for="s in sellers" :key="s.gstin" :value="s.gstin">{{ s.state }}</option>
              </select>
            </div>
            <div>
              <label class="form-label" for="cs-wh">{{ sellers.length > 1 ? 'Warehouse' : seller.state + ' warehouse' }}</label>
              <select id="cs-wh" class="form-input" v-model="warehouse" :disabled="!!rolls.length" @change="loadRolls">
                <option value="">Select…</option>
                <option v-for="w in seller.warehouses" :key="w.name" :value="w.name">{{ w.name }}</option>
              </select>
            </div>
            <div>
              <label class="form-label">Customer</label>
              <RemoteSelect v-model="customer" :fetcher="fetchCustomers" :disabled="saving" placeholder="Search customer…" @change="o => loadCustomer(o?.value)" @enter="loadCustomer" />
            </div>
          </div>
          <div v-if="customerError" class="gt-msg gt-msg--error" style="margin-top:10px">{{ customerError }}</div>
          <template v-if="party">
            <div style="margin-top:12px">
              <label class="form-label" for="cs-order">Sales order</label>
              <select id="cs-order" class="form-input" v-model="orderName" @change="useOrder">
                <option value="">No order (walk-in sale)</option>
                <option v-for="o in orders" :key="o.name" :value="o.name">{{ o.name }} · {{ day(o.transaction_date) }} · {{ qtyText(o.lines, 'pending') }} pending</option>
              </select>
              <div v-if="ordersError" class="gt-msg gt-msg--warn" style="margin-top:8px">Could not load this customer's orders: {{ ordersError }}</div>
            </div>
            <div class="gt-row gt-stack" style="margin-top:12px">
              <div>
                <label class="form-label" for="cs-bill">Billing address</label>
                <select id="cs-bill" class="form-input" v-model="billing">
                  <option v-for="a in party.addresses" :key="a.name" :value="a.name">{{ addressText(a) }}</option>
                </select>
              </div>
              <div>
                <label class="form-label" for="cs-ship">Ship to</label>
                <select id="cs-ship" class="form-input" v-model="shipping">
                  <option v-for="a in party.addresses" :key="a.name" :value="a.name">{{ addressText(a) }}</option>
                </select>
              </div>
            </div>
            <div class="gt-row" style="margin-top:12px">
              <div v-if="salesTypes.length">
                <label class="form-label" for="cs-type">Sales type</label>
                <select id="cs-type" class="form-input" v-model="salesType"><option v-for="t in salesTypes" :key="t">{{ t }}</option></select>
              </div>
              <div><label class="form-label" for="cs-by">Purchase by</label><input id="cs-by" class="form-input" v-model="purchaseBy" /></div>
              <div><label class="form-label" for="cs-mob">Mobile no</label><input id="cs-mob" class="form-input" v-model="mobile" inputmode="tel" /></div>
            </div>
          </template>
        </div>

        <div v-if="order" class="card">
          <h2 class="gt-h">Order {{ order.name }}</h2>
          <div v-for="l in progress" :key="l.item_code" class="cs-line">
            <div class="cs-line__item"><b>{{ l.item_code }}</b><span v-if="l.over > 0" class="gt-over">{{ num(l.over) }} {{ l.uom }} more than pending</span></div>
            <div class="cs-line__qty"><b>{{ num(l.added) }}</b> of {{ num(l.pending) }} {{ l.uom }}</div>
          </div>
          <div v-if="notOnOrder.length" class="gt-msg gt-msg--error" style="margin-top:10px">Not on this order: {{ notOnOrder.join(', ') }}. Remove those rolls, or sell them without an order.</div>
        </div>

        <div v-if="warehouse" class="card">
          <h2 class="gt-h">Rolls to sell</h2>
          <RollScanBox :flash="flash" :disabled="saving" @scan="onScan">{{ rolls.length }} rolls</RollScanBox>
          <div v-if="hasUnlisted" class="gt-msg gt-msg--warn" style="margin-top:10px">Rolls marked "no receipt list" were received before the app recorded rolls. Make sure they weren't sold earlier.</div>
          <div v-for="g in groups" :key="g.key" class="gt-batch">
            <div class="gt-batch__hd"><div><b>{{ g.item_code }}</b><div class="gt-dim gt-mono">{{ g.batch }}</div></div>
              <div class="r">{{ g.rolls.length }} rolls<div class="gt-dim">{{ qtyText(g.rolls) }}</div></div></div>
            <div class="gt-rolls">
              <button v-for="r in g.rolls" :key="r.key" type="button" class="gt-roll gt-roll--on" :aria-label="'Remove roll ' + r.roll" @click="remove(r)">
                <b>{{ r.roll }}</b><span>{{ num(r.qty) }} {{ r.uom }}<template v-if="r.unlisted"> · no receipt list</template></span>
              </button>
            </div>
            <div class="cs-rate">
              <label :for="'rate-' + g.key">Rate per {{ g.uom }}, before GST</label>
              <input :id="'rate-' + g.key" class="form-input" type="number" min="0" step="0.01" inputmode="decimal" :placeholder="orderRate(g.item_code) || 'Price list'" v-model="rates[g.key]" />
            </div>
          </div>
        </div>

        <div v-if="warehouse" class="card">
          <h2 class="gt-h">Received rolls in this warehouse</h2>
          <div v-if="loadingRolls" class="gt-empty">Loading…</div>
          <div v-else-if="!openGroups.length" class="gt-sub">{{ order && received.length ? 'No other rolls of this order\'s items are recorded here. Scan the sticker if you have one.' : received.length ? 'All of them are added.' : 'No received rolls are recorded here yet. For fabric received before the app recorded rolls, scan the sticker.' }}</div>
          <div v-for="g in openGroups" :key="g.key" class="gt-batch">
            <div class="gt-batch__hd"><div><b>{{ g.item_code }}</b><div class="gt-dim gt-mono">{{ g.batch }}</div></div>
              <div class="r"><button type="button" class="gt-link" @click="rolls = [...rolls, ...g.rolls]">Add all {{ g.rolls.length }}</button><div class="gt-dim">{{ qtyText(g.rolls) }}</div></div></div>
            <div class="gt-rolls">
              <button v-for="r in g.rolls" :key="r.key" type="button" class="gt-roll" :aria-label="'Add roll ' + r.roll" @click="rolls = [...rolls, r]">
                <b>{{ r.roll }}</b><span>{{ num(r.qty) }} {{ r.uom }}</span>
              </button>
            </div>
          </div>
        </div>

        <div v-if="error" class="gt-msg gt-msg--error" role="alert">{{ error }}</div>
        <div v-if="!canCreate" class="gt-msg gt-msg--warn">You don't have the right to make sales invoices.</div>
        <button v-else class="btn btn-primary btn-full" :disabled="saving || !!missing" @click="create">
          {{ saving ? 'Creating…' : rolls.length ? `Create draft invoice: ${rolls.length} rolls, ${qtyText(rolls)}` : 'Create draft invoice' }}
        </button>
        <div v-if="missing" class="gt-sub" style="text-align:center">{{ missing }}</div>
      </template>
      <div v-else-if="!loadError" class="card gt-empty">{{ loaded ? 'No GSTIN is set up for customer sales.' : 'Loading…' }}</div>
    </div>
  </div>
</template>

<script setup>
// Invoice from Maharashtra to a customer (server: api/customer_sale.py). The
// server checks every roll again when the invoice is made.
import { ref, reactive, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import './gstin.css'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import RemoteSelect from '@/components/RemoteSelect.vue'
import RollScanBox from '@/components/RollScanBox.vue'
import {
  getCustomerSaleOptions, searchSaleCustomers, getSaleCustomer, getCustomerSaleRolls, resolveCustomerSaleRoll,
  createCustomerInvoice, getOpenOrders,
} from '@/api/frappe'
import { num, money, day, deskUrl, qtyText, groupByBatch } from '@/utils/gstinTransfer'

const auth = useAuthStore()
const route = useRoute()   // ?customer=…&order=… from Customer Orders

const sellers = ref([])
const salesTypes = ref([])
const canCreate = ref(true)
const loaded = ref(false)
const loadError = ref('')
const gstin = ref('')
const warehouse = ref('')
const customer = ref('')
const party = ref(null)
const customerError = ref('')
const billing = ref('')
const shipping = ref('')
const salesType = ref('')
const purchaseBy = ref('')
const mobile = ref('')
const orders = ref([])
const ordersError = ref('')
const orderName = ref('')
const received = ref([])
const loadingRolls = ref(false)
const rolls = ref([])
const rates = reactive({})
const flash = ref(null)
const error = ref('')
const saving = ref(false)
const result = ref(null)
let rollSeq = 0
let customerSeq = 0

const seller = computed(() => sellers.value.find(s => s.gstin === gstin.value) || { warehouses: [] })
const groups = computed(() => groupByBatch(rolls.value))
const openGroups = computed(() => {
  const on = new Set(rolls.value.map(r => r.key))
  return groupByBatch(received.value.filter(r => !on.has(r.key) && (!order.value || onOrder(r.item_code))))
})

// The order the rolls are for; none for a walk-in customer
const order = computed(() => orders.value.find(o => o.name === orderName.value) || null)
const onOrder = item => !!order.value?.lines.some(l => l.item_code === item)
const orderRate = item => order.value?.lines.find(l => l.item_code === item)?.rate || ''
const progress = computed(() => {
  const out = {}
  for (const l of order.value?.lines || []) {
    const p = out[l.item_code] ||= { item_code: l.item_code, uom: l.uom, pending: 0, added: 0 }
    p.pending += l.pending
  }
  for (const r of rolls.value) if (out[r.item_code]) out[r.item_code].added += r.qty
  // rolls never weigh exactly what was ordered: 2% is not worth a warning
  return Object.values(out).map(p => ({ ...p, over: p.added > p.pending * 1.02 ? p.added - p.pending : 0 }))
})
const notOnOrder = computed(() => order.value ? [...new Set(rolls.value.map(r => r.item_code))].filter(i => !onOrder(i)) : [])
const hasUnlisted = computed(() => rolls.value.some(r => r.unlisted))
const missing = computed(() => {
  if (!warehouse.value) return 'Select the warehouse.'
  if (!party.value) return 'Select the customer.'
  if (!billing.value) return 'Select the billing address.'
  if (!purchaseBy.value.trim() || !mobile.value.trim()) return 'Enter who it is purchased by and their mobile no.'
  if (!rolls.value.length) return 'Scan or tap the rolls to sell.'
  if (notOnOrder.value.length) return 'Some rolls are not on the order.'
  return ''
})
const addressText = a => [a.name, a.city, a.gstin || 'no GSTIN'].filter(Boolean).join(' · ')
const remove = r => { rolls.value = rolls.value.filter(x => x.key !== r.key) }

function pickSeller() {
  warehouse.value = seller.value.warehouses.length === 1 ? seller.value.warehouses[0].name : ''
  party.value = null
  customer.value = ''
  loadRolls()
}
async function loadRolls() {
  const mine = ++rollSeq
  received.value = []
  flash.value = null
  error.value = ''
  if (!warehouse.value) return
  loadingRolls.value = true
  try {
    const d = await getCustomerSaleRolls(gstin.value, warehouse.value)
    if (mine === rollSeq) received.value = d.rolls
  } catch (e) {
    if (mine === rollSeq) error.value = e.message
  } finally { if (mine === rollSeq) loadingRolls.value = false }
}

const fetchCustomers = async txt => (await searchSaleCustomers(txt)).map(c => ({
  value: c.name, label: c.customer_name, sub: [c.name !== c.customer_name && c.name, c.gstin].filter(Boolean).join(' · '),
}))
async function loadCustomer(name) {
  const mine = ++customerSeq
  customer.value = name || ''
  party.value = null
  customerError.value = ''
  orders.value = []
  orderName.value = ''
  ordersError.value = ''
  if (!name) return
  try {
    const p = await getSaleCustomer(name, gstin.value)
    if (mine !== customerSeq) return
    if (!p.addresses.length) { customerError.value = `${p.customer_name} has no address to bill. For our own GSTINs use Sell to Own GSTIN.`; return }
    if (p.no_sales_person) { customerError.value = `${p.customer_name} has no sales person. Add one to its Sales Team in ERPNext first.`; return }
    const has = n => p.addresses.some(a => a.name === n)
    billing.value = has(p.last.customer_address) ? p.last.customer_address : (p.addresses.find(a => a.type === 'Billing') || p.addresses[0]).name
    shipping.value = has(p.last.shipping_address_name) ? p.last.shipping_address_name : billing.value
    salesType.value = salesTypes.value.includes(p.last.sales_type) ? p.last.sales_type : salesTypes.value[0] || ''
    purchaseBy.value = p.last.purchase_by.trim()
    mobile.value = p.last.purchaser_mobile_no.trim()
    party.value = p
    // a walk-in sale must still work when the orders can't be read
    try {
      const open = await getOpenOrders(name, gstin.value)
      if (mine === customerSeq) orders.value = open
    } catch (e) { if (mine === customerSeq) ordersError.value = e.message }
  } catch (e) { if (mine === customerSeq) customerError.value = e.message }
}
function useOrder() {
  const has = n => party.value.addresses.some(a => a.name === n)
  if (!order.value) return
  if (has(order.value.customer_address)) billing.value = order.value.customer_address
  if (has(order.value.shipping_address_name)) shipping.value = order.value.shipping_address_name
}

async function onScan(value) {
  try {
    const r = await resolveCustomerSaleRoll(value, gstin.value, warehouse.value)
    if (rolls.value.some(x => x.key === r.key)) { flash.value = { kind: 'warn', msg: `Roll ${r.roll} is already added` }; return }
    if (order.value && !onOrder(r.item_code)) { flash.value = { kind: 'err', msg: `Roll ${r.roll} is ${r.item_code}, which is not on ${order.value.name}` }; return }
    rolls.value = [...rolls.value, r]
    flash.value = { kind: r.unlisted ? 'warn' : 'ok', msg: `Roll ${r.roll} added  ${num(r.qty)} ${r.uom}${r.unlisted ? ' (no receipt list)' : ''}` }
  } catch (e) { flash.value = { kind: 'err', msg: e.message } }
}

async function create() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    result.value = await createCustomerInvoice({
      gstin: gstin.value, warehouse: warehouse.value, customer: customer.value, customer_address: billing.value,
      shipping_address: shipping.value, sales_type: salesType.value, purchase_by: purchaseBy.value.trim(),
      purchaser_mobile_no: mobile.value.trim(), rolls: rolls.value, sales_order: orderName.value || undefined,
      rates: Object.fromEntries(groups.value.filter(g => Number(rates[g.key]) > 0).map(g => [g.key, Number(rates[g.key])])),
    })
    window.scrollTo({ top: 0 })
  } catch (e) { error.value = e.message } finally { saving.value = false }
}
function again() {
  result.value = null
  rolls.value = []
  for (const k of Object.keys(rates)) delete rates[k]
  loadCustomer('')
  loadRolls()
}

onMounted(async () => {
  try {
    const o = await getCustomerSaleOptions()
    sellers.value = o.sellers
    salesTypes.value = o.sales_types
    canCreate.value = o.can_create
    gstin.value = o.sellers[0]?.gstin || ''
    pickSeller()
    const { customer: c, order: asked } = route.query
    if (c) {
      await loadCustomer(String(c))
      if (asked && orders.value.some(x => x.name === asked)) {
        orderName.value = String(asked)
        useOrder()
        const wh = order.value.set_warehouse
        if (seller.value.warehouses.some(w => w.name === wh)) { warehouse.value = wh; loadRolls() }
      } else if (asked) customerError.value = `${asked} has nothing left to sell, or is not submitted.`
    }
  } catch (e) { loadError.value = e.message } finally { loaded.value = true }
})
</script>

<style scoped>
.cs-line { display:flex; justify-content:space-between; align-items:baseline; gap:12px; padding:9px 0; border-top:1px solid #f1f5f9; font-size:13px; color:#0f172a; }
.cs-line__item { min-width:0; overflow-wrap:anywhere; }
.cs-line__item .gt-over { display:block; font-size:12px; }
.cs-line__qty { flex-shrink:0; text-align:right; font-variant-numeric:tabular-nums; }
.cs-rate { display:flex; align-items:center; justify-content:space-between; gap:10px; margin-top:12px; font-size:13px; color:#475569; }
.cs-rate .form-input { width:140px; flex-shrink:0; text-align:right; }
</style>
