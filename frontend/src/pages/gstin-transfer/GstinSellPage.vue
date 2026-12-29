<template>
  <div class="gt-page">
    <AppHeader title="Sell to Own GSTIN" active="gstin-sell" :username="auth.username" :designation="auth.designation" :show-back="true" />
    <div class="gt-content">
      <div v-if="loadError" class="gt-msg gt-msg--error">{{ loadError }}</div>

      <div v-if="result" class="card">
        <h2 class="gt-h">Draft invoice {{ result.name }} created</h2>
        <p class="gt-sub">{{ result.rolls }} rolls are linked to it. Check the rates in ERPNext, then submit it there and make the e-invoice and e-way bill.</p>
        <div v-if="result.no_rate.length" class="gt-msg gt-msg--warn" style="margin-top:10px">No price found for: {{ result.no_rate.join(', ') }}. Enter the rate before submitting.</div>
        <div v-if="result.no_tax" class="gt-msg gt-msg--warn" style="margin-top:10px">No GST was calculated. Check the item tax templates before submitting.</div>
        <div class="gt-btns" style="margin-top:14px">
          <a class="btn btn-primary" :href="deskUrl('sales-invoice', result.name)" target="_blank" rel="noopener">Open in ERPNext</a>
          <button class="btn btn-outline" @click="$router.push({ path: '/roll-app/gstin-transfer', query: { invoice: result.name } })">See rolls</button>
        </div>
      </div>

      <template v-else-if="gstins.length">
        <div class="card">
          <div class="gt-row">
            <div>
              <label class="form-label" for="gs-from">Sell from</label>
              <select id="gs-from" class="form-input" v-model="from" :disabled="!!rolls.length" @change="loadOptions">
                <option v-for="g in gstins" :key="g.gstin" :value="g.gstin">{{ g.state }}</option>
              </select>
            </div>
            <div>
              <label class="form-label" for="gs-to">To</label>
              <select id="gs-to" class="form-input" v-model="to" @change="loadOptions">
                <option v-for="g in gstins" :key="g.gstin" :value="g.gstin" :disabled="g.gstin === from">{{ g.state }}</option>
              </select>
            </div>
            <div>
              <label class="form-label" for="gs-cust">Customer</label>
              <select id="gs-cust" class="form-input" v-model="customer" @change="fillCustomer">
                <option value="">Select…</option>
                <option v-for="c in customers" :key="c.name" :value="c.name">{{ c.customer_name }}</option>
              </select>
            </div>
          </div>
          <div class="gt-row gt-stack" style="margin-top:12px" v-if="current">
            <div>
              <label class="form-label" for="gs-bill">Billing address</label>
              <select id="gs-bill" class="form-input" v-model="billing">
                <option v-for="a in current.addresses" :key="a.name" :value="a.name">{{ a.name }}</option>
              </select>
            </div>
            <div>
              <label class="form-label" for="gs-ship">Ship to</label>
              <select id="gs-ship" class="form-input" v-model="shipping">
                <option v-for="a in current.addresses" :key="a.name" :value="a.name">{{ a.name }}</option>
              </select>
            </div>
          </div>
          <div class="gt-row" style="margin-top:12px">
            <div><label class="form-label" for="gs-by">Purchase by</label><input id="gs-by" class="form-input" v-model="purchaseBy" /></div>
            <div><label class="form-label" for="gs-mob">Mobile no</label><input id="gs-mob" class="form-input" v-model="mobile" inputmode="tel" /></div>
          </div>
        </div>

        <div class="card">
          <h2 class="gt-h">Rolls</h2>
          <label class="form-label">Pick list transfer to the billing warehouse</label>
          <RemoteSelect v-model="transfer" :fetcher="fetchTransfers" :disabled="!!saving" placeholder="Search PICK/… or BM/26/…" @change="o => loadTransfer(o?.value)" @enter="loadTransfer" />
          <div v-if="transferMsg" class="gt-msg" :class="'gt-msg--' + transferMsg.kind" style="margin-top:10px">{{ transferMsg.msg }}</div>
          <template v-if="warehouse">
            <div class="gt-sub" style="margin:12px 0">Goods leave from <b>{{ warehouse }}</b>. Scan a roll to add it, tap one to take it off.</div>
            <RollScanBox :flash="flash" :disabled="!!saving" @scan="onScan">{{ rolls.length }} rolls</RollScanBox>
          </template>
          <div v-for="g in groups" :key="g.key" class="gt-batch">
            <div class="gt-batch__hd"><div><b>{{ g.item_code }}</b><div class="gt-dim gt-mono">{{ g.batch }}</div></div>
              <div class="r">{{ g.rolls.length }} rolls<div class="gt-dim">{{ qtyText(g.rolls) }}</div></div></div>
            <div class="gt-rolls">
              <button v-for="r in g.rolls" :key="r.key" type="button" class="gt-roll gt-roll--on" :aria-label="'Remove roll ' + r.roll" @click="rolls = rolls.filter(x => x.key !== r.key)">
                <b>{{ r.roll }}</b><span>{{ num(r.qty) }} {{ r.uom }}</span>
              </button>
            </div>
          </div>
        </div>

        <div v-if="error" class="gt-msg gt-msg--error">{{ error }}</div>
        <div v-if="!canCreate" class="gt-msg gt-msg--warn">You don't have the right to make sales invoices.</div>
        <button v-else class="btn btn-primary btn-full" :disabled="!ready" @click="create">
          {{ saving ? 'Creating…' : rolls.length ? `Create draft invoice: ${rolls.length} rolls, ${qtyText(rolls)}` : 'Create draft invoice' }}
        </button>
        <div v-if="missing" class="gt-sub" style="text-align:center">{{ missing }}</div>
      </template>
      <div v-else-if="!loadError" class="card gt-empty">Loading…</div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import './gstin.css'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import RemoteSelect from '@/components/RemoteSelect.vue'
import RollScanBox from '@/components/RollScanBox.vue'
import {
  listGstinTransfers, getSellOptions, searchPickTransfers, getPickTransfer, resolveSaleRoll, createGstinSalesInvoice,
} from '@/api/frappe'
import { num, day, deskUrl, qtyText, groupByBatch } from '@/utils/gstinTransfer'

const auth = useAuthStore()
const route = useRoute()

const gstins = ref([])
const from = ref('')
const to = ref('')
const customers = ref([])
const canCreate = ref(true)
const customer = ref('')
const billing = ref('')
const shipping = ref('')
const purchaseBy = ref('')
const mobile = ref('')
const transfer = ref('')
const transferMsg = ref(null)
const warehouse = ref('')
const rolls = ref([])
const flash = ref(null)
const error = ref('')
const loadError = ref('')
const saving = ref(false)
const result = ref(null)

const current = computed(() => customers.value.find(c => c.name === customer.value))
const groups = computed(() => groupByBatch(rolls.value))
const missing = computed(() => {
  if (!customer.value) return 'Select the customer.'
  if (!rolls.value.length) return 'Load a pick list transfer.'
  if (!purchaseBy.value.trim() || !mobile.value.trim()) return 'Enter who it is purchased by and their mobile no.'
  return ''
})
const ready = computed(() => !saving.value && !missing.value && !!billing.value)

async function loadOptions() {
  loadError.value = ''
  if (from.value === to.value) to.value = gstins.value.find(g => g.gstin !== from.value)?.gstin || ''
  try {
    const o = await getSellOptions(from.value, to.value)
    customers.value = o.customers
    canCreate.value = o.can_create
    customer.value = o.customers[0]?.last ? o.customers[0].name : ''
    fillCustomer()
  } catch (e) { loadError.value = e.message }
}
function fillCustomer() {
  const c = current.value
  const has = n => c?.addresses.some(a => a.name === n)
  const first = c?.addresses.find(a => a.type === 'Billing') || c?.addresses[0]
  billing.value = has(c?.last?.customer_address) ? c.last.customer_address : first?.name || ''
  shipping.value = has(c?.last?.shipping_address_name) ? c.last.shipping_address_name : billing.value
  purchaseBy.value = c?.last?.purchase_by || ''
  mobile.value = c?.last?.purchaser_mobile_no || ''
}

const fetchTransfers = async txt => (await searchPickTransfers(txt)).map(r => ({
  value: r.name, label: `${r.pick_list} · ${r.name}`, sub: `${day(r.posting_date)}${r.to_warehouse ? ' · ' + r.to_warehouse : ''}`,
}))

async function loadTransfer(name) {
  transferMsg.value = null
  rolls.value = []
  warehouse.value = ''
  flash.value = null
  transfer.value = name || ''
  if (!name) return
  try {
    const d = await getPickTransfer(name, from.value)
    if (d.invoice) { transferMsg.value = { kind: 'error', msg: `${name} is already billed on ${d.invoice}.` }; return }
    rolls.value = d.rolls
    warehouse.value = d.warehouse
    const sold = Object.entries(d.already_sold)
    if (sold.length) transferMsg.value = { kind: 'warn', msg: `Left out, already sold: ${sold.map(([k, v]) => `${k.split('|').pop()} (${v})`).join(', ')}` }
  } catch (e) { transferMsg.value = { kind: 'error', msg: e.message } }
}

async function onScan(value) {
  try {
    const r = await resolveSaleRoll(value, { fromGstin: from.value })
    if (rolls.value.some(x => x.key === r.key)) { flash.value = { kind: 'warn', msg: `Roll ${r.roll} is already added` }; return }
    rolls.value = [...rolls.value, r]
    flash.value = { kind: 'ok', msg: `Roll ${r.roll} added  ${num(r.qty)} ${r.uom}` }
  } catch (e) { flash.value = { kind: 'err', msg: e.message } }
}

async function create() {
  saving.value = true
  error.value = ''
  try {
    result.value = await createGstinSalesInvoice({
      from_gstin: from.value, to_gstin: to.value, customer: customer.value, customer_address: billing.value,
      shipping_address: shipping.value, warehouse: warehouse.value, stock_entry: transfer.value,
      rolls: rolls.value, purchase_by: purchaseBy.value.trim(), purchaser_mobile_no: mobile.value.trim(),
    })
    window.scrollTo({ top: 0 })
  } catch (e) { error.value = e.message } finally { saving.value = false }
}

onMounted(async () => {
  try {
    const d = await listGstinTransfers({ txt: '~none~' })
    gstins.value = d.gstins
    from.value = String(route.query.from || d.from_gstin || '')
    to.value = String(route.query.to || d.to_gstin || '')
    await loadOptions()
  } catch (e) { loadError.value = e.message }
})
</script>
