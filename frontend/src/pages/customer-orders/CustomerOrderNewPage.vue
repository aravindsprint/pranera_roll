<template>
  <div class="gt-page">
    <AppHeader title="New Customer Order" active="customer-orders" :username="auth.username" :designation="auth.designation" :show-back="true" />
    <div class="gt-content">
      <div v-if="loadError" class="gt-msg gt-msg--error" role="alert">{{ loadError }}</div>

      <div v-if="result" class="card">
        <h2 class="gt-h">{{ submitted ? `Order ${result.name} is submitted` : `Draft order ${result.name} saved` }}</h2>
        <p class="gt-sub">{{ money(result.grand_total) }} with GST. {{ submitted ? 'You can sell rolls against it now.' : "Submit it before selling rolls against it. It can't be edited after that, and ERPNext sends its usual order emails." }}</p>
        <div v-if="result.no_tax" class="gt-msg gt-msg--warn" style="margin-top:10px">No GST was calculated. Check the item tax templates in ERPNext before submitting.</div>
        <div v-if="error" class="gt-msg gt-msg--error" style="margin-top:10px" role="alert">{{ error }}</div>
        <div class="gt-btns" style="margin-top:14px">
          <button v-if="submitted" class="btn btn-primary" @click="$router.push({ path: '/roll-app/customer-sell', query: { customer, order: result.name } })">Sell rolls</button>
          <button v-else class="btn btn-primary" :disabled="saving" @click="submit">{{ saving ? 'Submitting…' : 'Submit order' }}</button>
          <a class="btn btn-outline" :href="deskUrl('sales-order', result.name)" target="_blank" rel="noopener">Open in ERPNext</a>
          <button class="btn btn-outline" @click="$router.replace('/roll-app/customer-orders')">All orders</button>
        </div>
      </div>

      <template v-else-if="seller">
        <div v-if="seller.series_error" class="gt-msg gt-msg--warn">{{ seller.series_error }}. A System Manager chooses it on the Customer Orders page.</div>
        <div class="card">
          <div class="gt-row gt-stack">
            <div v-if="sellers.length > 1">
              <label class="form-label" for="on-state">Sell from</label>
              <select id="on-state" class="form-input" v-model="gstin" :disabled="!!items.length" @change="pickSeller"><option v-for="s in sellers" :key="s.gstin" :value="s.gstin">{{ s.state }}</option></select>
            </div>
            <div>
              <label class="form-label" for="on-wh">{{ seller.state }} warehouse</label>
              <select id="on-wh" class="form-input" v-model="warehouse">
                <option value="">Select…</option>
                <option v-for="w in seller.warehouses" :key="w.name" :value="w.name">{{ w.name }}</option>
              </select>
            </div>
            <div>
              <label class="form-label">Customer</label>
              <RemoteSelect v-model="customer" :fetcher="fetchCustomers" :disabled="saving || !!items.length" placeholder="Search customer…" @change="o => loadCustomer(o?.value)" @enter="loadCustomer" />
            </div>
          </div>
          <div v-if="customerError" class="gt-msg gt-msg--error" style="margin-top:10px">{{ customerError }}</div>
          <template v-if="party">
            <div class="gt-row gt-stack" style="margin-top:12px">
              <div>
                <label class="form-label" for="on-bill">Billing address</label>
                <select id="on-bill" class="form-input" v-model="billing"><option v-for="a in party.addresses" :key="a.name" :value="a.name">{{ addressText(a) }}</option></select>
              </div>
              <div>
                <label class="form-label" for="on-ship">Ship to</label>
                <select id="on-ship" class="form-input" v-model="shipping"><option v-for="a in party.addresses" :key="a.name" :value="a.name">{{ addressText(a) }}</option></select>
              </div>
            </div>
            <div class="gt-row gt-stack" style="margin-top:12px">
              <div v-if="needsDeal">
                <label class="form-label">CRM Deal</label>
                <RemoteSelect :key="party.name" v-model="deal" :fetcher="fetchDeals" :disabled="saving" placeholder="Pick this customer's deal, or search…" />
              </div>
              <div>
                <label class="form-label" for="on-date">Delivery date</label>
                <input id="on-date" class="form-input" type="date" v-model="deliveryDate" :min="today" />
              </div>
              <div>
                <label class="form-label" for="on-po">Customer PO no (optional)</label>
                <input id="on-po" class="form-input" v-model.trim="poNo" autocomplete="off" />
              </div>
            </div>
          </template>
        </div>

        <div v-if="party && warehouse" class="card">
          <h2 class="gt-h">Items</h2>
          <RemoteSelect :key="pickKey" :fetcher="fetchItems" :disabled="saving" placeholder="Add an item: tap for what's in stock, or search…" @change="addItem" />
          <div v-if="itemError" class="gt-msg gt-msg--error" style="margin-top:10px">{{ itemError }}</div>
          <div v-for="i in items" :key="i.item_code" class="gt-batch">
            <div class="gt-batch__hd">
              <div><b>{{ i.item_code }}</b><div class="gt-dim">{{ i.stock ? `${num(i.stock)} ${i.uom} in stock` : 'None in this warehouse' }}</div></div>
              <button type="button" class="gt-link" :aria-label="'Remove ' + i.item_code" @click="items = items.filter(x => x !== i)">Remove</button>
            </div>
            <div class="on-nums">
              <div><label class="form-label" :for="'q-' + i.item_code">Quantity, {{ i.uom }}</label><input :id="'q-' + i.item_code" class="form-input" type="number" min="0" step="any" inputmode="decimal" v-model="i.qty" /></div>
              <div><label class="form-label" :for="'r-' + i.item_code">Rate, before GST</label><input :id="'r-' + i.item_code" class="form-input" type="number" min="0" step="0.01" inputmode="decimal" v-model="i.rate" /></div>
            </div>
            <div v-if="i.invoice" class="gt-dim" style="margin-top:6px">Last sold to them at ₹{{ num(i.last, 2) }} on {{ i.invoice }}</div>
          </div>
          <div v-if="total" class="on-total"><span>Total before GST</span><b>{{ money(total) }}</b></div>
        </div>

        <div v-if="party" class="card">
          <h2 class="gt-h">Terms</h2>
          <div class="gt-row">
            <div v-if="'payment_terms' in terms"><label class="form-label" for="on-pay">Payment terms</label><input id="on-pay" class="form-input" v-model="terms.payment_terms" /></div>
            <div v-if="deliveryTerms.length"><label class="form-label" for="on-dt">Delivery terms</label><select id="on-dt" class="form-input" v-model="terms.delivery_terms"><option v-for="t in deliveryTerms" :key="t">{{ t }}</option></select></div>
            <div v-if="'delivery_to' in terms"><label class="form-label" for="on-to">Delivery to</label><input id="on-to" class="form-input" v-model="terms.delivery_to" /></div>
          </div>
          <div v-if="packingTypes.length" class="gt-row" style="margin-top:12px">
            <div><label class="form-label" for="on-pack">Packing</label><select id="on-pack" class="form-input" v-model="terms.packing_type"><option v-for="t in packingTypes" :key="t">{{ t }}</option></select></div>
            <div v-if="terms.packing_type === 'With Packing'"><label class="form-label" for="on-tr">Transporter</label><input id="on-tr" class="form-input" v-model="terms.transporter_name" /></div>
          </div>
        </div>

        <div v-if="error" class="gt-msg gt-msg--error" role="alert">{{ error }}</div>
        <button class="btn btn-primary btn-full" :disabled="saving || !!missing" @click="save">{{ saving ? 'Saving…' : 'Save draft order' }}</button>
        <div v-if="missing" class="gt-sub" style="text-align:center">{{ missing }}</div>
      </template>
      <div v-else-if="!loadError" class="card gt-empty">{{ loaded ? 'No GSTIN is set up for customer sales.' : 'Loading…' }}</div>
    </div>
  </div>
</template>

<script setup>
// Sales Order for a state's customer (server: api/customer_order.py).
import { ref, computed, onMounted } from 'vue'
import '../gstin-transfer/gstin.css'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import RemoteSelect from '@/components/RemoteSelect.vue'
import {
  getOrderOptions, searchSaleCustomers, getOrderCustomer, searchDeals, searchOrderItems, getLastRate,
  createCustomerOrder, submitCustomerOrder,
} from '@/api/frappe'
import { num, money, day, deskUrl } from '@/utils/gstinTransfer'

const auth = useAuthStore()
const sellers = ref([])
const gstin = ref('')
const warehouse = ref('')
const needsDeal = ref(false)
const deliveryTerms = ref([])
const packingTypes = ref([])
const loaded = ref(false)
const loadError = ref('')
const customer = ref('')
const customerError = ref('')
const party = ref(null)
const billing = ref('')
const shipping = ref('')
const deal = ref('')
const poNo = ref('')
const items = ref([])
const itemError = ref('')
const pickKey = ref(0)
const terms = ref({})
const error = ref('')
const saving = ref(false)
const result = ref(null)
const submitted = ref(false)
let customerSeq = 0

const d = new Date()
const today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const deliveryDate = ref(today)

const seller = computed(() => sellers.value.find(s => s.gstin === gstin.value))
const total = computed(() => items.value.reduce((n, i) => n + (Number(i.qty) || 0) * (Number(i.rate) || 0), 0))
const missing = computed(() => {
  const t = terms.value
  if (seller.value.series_error) return 'The number series is not set yet.'
  if (!warehouse.value) return 'Select the warehouse.'
  if (!party.value) return 'Select the customer.'
  if (needsDeal.value && !deal.value) return 'Pick the CRM Deal.'
  if (!deliveryDate.value || deliveryDate.value < today) return 'Enter a delivery date from today on.'
  if (!items.value.length) return 'Add an item.'
  if (items.value.some(i => !(Number(i.qty) > 0) || !(Number(i.rate) > 0))) return 'Enter the quantity and rate of every item.'
  if (['payment_terms', 'delivery_terms', 'delivery_to'].some(f => f in t && !String(t[f]).trim())) return 'Fill in the terms.'
  if (t.packing_type === 'With Packing' && !String(t.transporter_name || '').trim()) return 'Enter the transporter.'
  return ''
})
const addressText = a => [a.name, a.city, a.gstin || 'no GSTIN'].filter(Boolean).join(' · ')

function pickSeller() {
  warehouse.value = seller.value?.warehouses.length === 1 ? seller.value.warehouses[0].name : ''
  loadCustomer('')
}
const fetchCustomers = async txt => (await searchSaleCustomers(txt)).map(c => ({
  value: c.name, label: c.customer_name, sub: [c.name !== c.customer_name && c.name, c.gstin].filter(Boolean).join(' · '),
}))
const fetchDeals = async txt => (await searchDeals(customer.value, txt)).map(x => ({
  value: x.name, label: x.name, sub: [x.organization, x.status, day(x.creation)].filter(Boolean).join(' · '),
}))
const fetchItems = async txt => (await searchOrderItems(gstin.value, warehouse.value, txt)).map(x => ({
  value: x.item_code, label: x.item_code, sub: x.stock ? `${num(x.stock)} ${x.uom} in stock` : `${x.item_name} · none in stock`, item: x,
}))

async function loadCustomer(name) {
  const mine = ++customerSeq
  customer.value = name || ''
  party.value = null
  customerError.value = ''
  deal.value = ''
  if (!name) return
  try {
    const p = await getOrderCustomer(name, gstin.value)
    if (mine !== customerSeq) return
    if (!p.addresses.length) { customerError.value = `${p.customer_name} has no address to bill.`; return }
    if (p.no_sales_person) { customerError.value = `${p.customer_name} has no sales person. Add one to its Sales Team in ERPNext first.`; return }
    const has = n => p.addresses.some(a => a.name === n)
    billing.value = has(p.last.customer_address) ? p.last.customer_address : (p.addresses.find(a => a.type === 'Billing') || p.addresses[0]).name
    shipping.value = has(p.last.shipping_address_name) ? p.last.shipping_address_name : billing.value
    const t = { ...p.terms }
    if ('payment_terms' in t) t.payment_terms ||= 'Standard'
    if ('delivery_to' in t) t.delivery_to ||= p.customer_name
    if (!deliveryTerms.value.includes(t.delivery_terms)) t.delivery_terms = deliveryTerms.value.includes('Ex MILL') ? 'Ex MILL' : deliveryTerms.value[0] || ''
    if (!packingTypes.value.includes(t.packing_type)) t.packing_type = packingTypes.value.includes('Without Packing') ? 'Without Packing' : packingTypes.value[0] || ''
    terms.value = t
    party.value = p
  } catch (e) { if (mine === customerSeq) customerError.value = e.message }
}

async function addItem(opt) {
  if (!opt) return
  pickKey.value++   // empties the search box
  itemError.value = ''
  if (items.value.some(i => i.item_code === opt.item.item_code)) { itemError.value = `${opt.item.item_code} is already on the order. Change its quantity.`; return }
  items.value.push({ ...opt.item, qty: '', rate: '', last: 0, invoice: '' })
  const row = items.value[items.value.length - 1]
  try {
    const r = await getLastRate(row.item_code, customer.value, gstin.value)
    row.last = r.rate
    row.invoice = r.invoice
    if (r.rate && !row.rate) row.rate = r.rate
  } catch { /* only a suggestion */ }
}

async function save() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    const t = terms.value
    result.value = await createCustomerOrder({
      gstin: gstin.value, warehouse: warehouse.value, customer: customer.value, customer_address: billing.value,
      shipping_address: shipping.value, crm_deal: deal.value || undefined, delivery_date: deliveryDate.value, po_no: poNo.value || undefined,
      items: items.value.map(i => ({ item_code: i.item_code, qty: Number(i.qty), rate: Number(i.rate) })),
      payment_terms: t.payment_terms, delivery_terms: t.delivery_terms, delivery_to: t.delivery_to, packing_type: t.packing_type,
      transporter_name: t.packing_type === 'With Packing' ? t.transporter_name : undefined,
    })
    window.scrollTo({ top: 0 })
  } catch (e) { error.value = e.message } finally { saving.value = false }
}
async function submit() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    await submitCustomerOrder(result.value.name)
    submitted.value = true
  } catch (e) { error.value = e.message } finally { saving.value = false }
}

onMounted(async () => {
  try {
    const o = await getOrderOptions()
    sellers.value = o.sellers
    needsDeal.value = o.needs_deal
    deliveryTerms.value = o.delivery_terms
    packingTypes.value = o.packing_types
    gstin.value = o.sellers[0]?.gstin || ''
    pickSeller()
  } catch (e) { loadError.value = e.message } finally { loaded.value = true }
})
</script>

<style scoped>
.on-nums { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
.on-total { display:flex; justify-content:space-between; margin-top:14px; font-size:14px; color:#0f172a; }
</style>
