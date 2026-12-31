<template>
  <div class="gt-page">
    <AppHeader title="Customer Orders" active="customer-orders" :username="auth.username" :designation="auth.designation" :show-back="true" />
    <div class="gt-content">
      <div v-if="loadError" class="gt-msg gt-msg--error" role="alert">{{ loadError }} <button class="gt-link" @click="start">Try again</button></div>

      <template v-if="seller">
        <div v-if="done" class="gt-msg gt-msg--ok" role="status">{{ done }}</div>
        <div v-if="seller.series_error" class="gt-msg gt-msg--warn">{{ seller.series_error }}. {{ isAdmin ? 'Choose it below.' : 'Ask a System Manager to choose it on this page.' }}</div>

        <div class="card">
          <div class="gt-row gt-stack">
            <div v-if="sellers.length > 1">
              <label class="form-label" for="co-state">State</label>
              <select id="co-state" class="form-input" v-model="gstin" @change="load"><option v-for="s in sellers" :key="s.gstin" :value="s.gstin">{{ s.state }}</option></select>
            </div>
            <div>
              <label class="form-label" for="co-txt">Find</label>
              <input id="co-txt" class="form-input" v-model="txt" placeholder="Order no, customer or item" autocomplete="off" />
            </div>
            <div class="gt-fit"><button class="btn btn-primary" :disabled="!canCreate || !!seller.series_error" @click="$router.push('/roll-app/customer-order-new')">New order</button></div>
          </div>
          <div v-if="!canCreate" class="gt-sub" style="margin-top:10px">You don't have the right to make sales orders in ERPNext.</div>
        </div>

        <div v-if="error" class="gt-msg gt-msg--error" role="alert">{{ error }}</div>
        <div v-if="loading" class="card gt-empty">Loading…</div>
        <div v-else-if="!shown.length" class="card gt-empty">{{ orders.length ? 'Nothing matches.' : `No open orders for ${seller.state}.` }}</div>

        <div v-for="o in shown" :key="o.name" class="card">
          <div class="co-hd">
            <div><b>{{ o.customer_name || o.customer }}</b><div class="gt-dim">{{ o.name }} · {{ day(o.transaction_date) }} · deliver by {{ day(o.delivery_date) }}</div></div>
            <span class="gt-badge" :class="o.docstatus ? (pending(o).length ? 'gt-badge--partial' : 'gt-badge--received') : 'gt-badge--draft'">{{ badge(o) }}</span>
          </div>
          <div v-for="l in o.lines" :key="l.name" class="co-line">
            <span class="gt-mono">{{ l.item_code }}</span>
            <span class="co-line__qty">{{ num(l.qty) }} {{ l.uom }} at ₹{{ num(l.rate, 2) }}<span v-if="o.docstatus" class="gt-dim">{{ num(l.pending) }} pending{{ l.in_draft ? `, ${num(l.in_draft)} on a draft invoice` : '' }}</span></span>
          </div>
          <div v-if="asking === o.name" class="gt-msg gt-msg--warn" style="margin-top:12px">
            Submit {{ o.name }}? It can't be edited after this, and ERPNext sends its usual order emails.
            <div class="gt-btns" style="margin-top:10px">
              <button class="btn btn-primary" :disabled="!!busy" @click="submit(o)">{{ busy === o.name ? 'Submitting…' : 'Yes, submit' }}</button>
              <button class="btn btn-outline" :disabled="!!busy" @click="asking = ''">Not yet</button>
            </div>
          </div>
          <div v-else class="gt-btns" style="margin-top:12px">
            <button v-if="!o.docstatus" class="btn btn-primary" @click="asking = o.name">Submit order</button>
            <button v-else-if="pending(o).length && o.status !== 'On Hold'" class="btn btn-primary" @click="sell(o)">Sell rolls</button>
            <a class="btn btn-outline" :href="deskUrl('sales-order', o.name)" target="_blank" rel="noopener">Open in ERPNext</a>
          </div>
        </div>

        <div class="card">
          <h2 class="gt-h">Order number series for {{ seller.state }}</h2>
          <template v-if="isAdmin">
            <div class="gt-row">
              <div>
                <label class="form-label" for="co-series">Series</label>
                <select id="co-series" class="form-input" v-model="series">
                  <option value="" disabled>Select…</option>
                  <option v-for="s in seller.choices" :key="s" :value="s">{{ s }}</option>
                  <option :value="NEW">Add a new series…</option>
                </select>
              </div>
              <div v-if="series === NEW">
                <label class="form-label" for="co-new">New series</label>
                <input id="co-new" class="form-input" v-model.trim="newSeries" :placeholder="'SOMH/' + fy + '/.#'" autocapitalize="characters" autocomplete="off" />
              </div>
              <div class="gt-fit"><button class="btn btn-primary" :disabled="savingSeries || !changed" @click="saveSeries">{{ savingSeries ? 'Saving…' : 'Save' }}</button></div>
            </div>
            <div class="gt-sub" style="margin-top:10px">{{ series === NEW ? 'It is also added to the Sales Order series list in ERPNext.' : 'Series that belong to Tamil Nadu or Gujarat orders are not listed.' }} Orders already made keep their number.</div>
            <div v-if="seriesError" class="gt-msg gt-msg--error" style="margin-top:10px" role="alert">{{ seriesError }}</div>
          </template>
          <div v-else class="gt-sub">{{ seller.series || 'Not set' }}. A System Manager can change it here.</div>
        </div>
      </template>
      <div v-else-if="!loadError" class="card gt-empty">{{ loaded ? 'No GSTIN is set up for customer sales.' : 'Loading…' }}</div>
    </div>
  </div>
</template>

<script setup>
// Open sales orders of a state's customers (server: api/customer_order.py), and
// the number series new ones get.
import { ref, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import '../gstin-transfer/gstin.css'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import { getOrderOptions, listCustomerOrders, setOrderSeries, submitCustomerOrder } from '@/api/frappe'
import { num, day, deskUrl } from '@/utils/gstinTransfer'

const NEW = '+new'
const auth = useAuthStore()
const router = useRouter()
const sellers = ref([])
const gstin = ref('')
const isAdmin = ref(false)
const canCreate = ref(true)
const orders = ref([])
const txt = ref(String(useRoute().query.find || ''))
const loaded = ref(false)
const loading = ref(false)
const loadError = ref('')
const error = ref('')
const done = ref('')
const asking = ref('')
const busy = ref('')
const series = ref('')
const newSeries = ref('')
const seriesError = ref('')
const savingSeries = ref(false)
let seq = 0

const now = new Date()
const fy = String((now.getMonth() >= 3 ? now.getFullYear() : now.getFullYear() - 1) % 100).padStart(2, '0')
const seller = computed(() => sellers.value.find(s => s.gstin === gstin.value))
const changed = computed(() => series.value === NEW ? !!newSeries.value : !!series.value && series.value !== seller.value.series)
const shown = computed(() => {
  const n = txt.value.trim().toLowerCase()
  const has = v => String(v || '').toLowerCase().includes(n)
  return !n ? orders.value : orders.value.filter(o => has(o.name) || has(o.customer) || has(o.customer_name) || o.lines.some(l => has(l.item_code)))
})
const pending = o => o.lines.filter(l => l.pending > 0)
const badge = o => !o.docstatus ? (o.workflow_state || 'Draft') : o.status === 'On Hold' ? 'On hold' : pending(o).length ? 'Open' : 'Nothing pending'

async function load() {
  const mine = ++seq
  loading.value = true
  error.value = ''
  asking.value = ''
  series.value = seller.value?.series || ''
  seriesError.value = ''
  try {
    const rows = await listCustomerOrders(gstin.value)
    if (mine === seq) orders.value = rows
  } catch (e) { if (mine === seq) { orders.value = []; error.value = e.message } } finally { if (mine === seq) loading.value = false }
}
async function submit(o) {
  busy.value = o.name
  error.value = done.value = ''
  try {
    await submitCustomerOrder(o.name)
    await load()
    done.value = `${o.name} is submitted. You can sell rolls against it now.`
  } catch (e) { error.value = e.message; asking.value = '' } finally { busy.value = ''; window.scrollTo({ top: 0 }) }
}
const sell = o => router.push({ path: '/roll-app/customer-sell', query: { customer: o.customer, order: o.name } })

async function saveSeries() {
  savingSeries.value = true
  seriesError.value = done.value = ''
  try {
    const add = series.value === NEW
    const r = await setOrderSeries(gstin.value, add ? newSeries.value : series.value, add)
    const s = seller.value
    if (!s.choices.includes(r.series)) s.choices.push(r.series)
    Object.assign(s, r)
    series.value = r.series
    newSeries.value = ''
    done.value = `New ${s.state} orders will use ${r.series}`
    window.scrollTo({ top: 0 })
  } catch (e) { seriesError.value = e.message } finally { savingSeries.value = false }
}
async function start() {
  loadError.value = ''
  try {
    const o = await getOrderOptions()
    sellers.value = o.sellers
    isAdmin.value = o.is_admin
    canCreate.value = o.can_create
    gstin.value = o.sellers[0]?.gstin || ''
    if (gstin.value) await load()
  } catch (e) { loadError.value = e.message } finally { loaded.value = true }
}
onMounted(start)
</script>

<style scoped>
.co-hd { display:flex; justify-content:space-between; align-items:flex-start; gap:12px; font-size:14px; color:#0f172a; margin-bottom:8px; }
.co-line { display:flex; justify-content:space-between; gap:12px; padding:9px 0; border-top:1px solid #f1f5f9; font-size:13px; color:#0f172a; }
.co-line__qty { flex-shrink:0; max-width:55%; text-align:right; font-variant-numeric:tabular-nums; }
.co-line__qty .gt-dim { display:block; }
</style>
