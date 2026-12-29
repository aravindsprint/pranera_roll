<template>
  <div class="gt-page">
    <AppHeader title="GSTIN Transfer" :subtitle="invoice || ''" active="gstin-transfer"
      :username="auth.username" :designation="auth.designation" :show-back="!!invoice" />
    <div class="gt-content">
      <TransferDetail v-if="invoice" :key="invoice" :name="invoice" />

      <template v-else>
        <div class="card">
          <div class="gt-row">
            <div>
              <label class="form-label" for="gt-from">Sold from</label>
              <select id="gt-from" class="form-input" v-model="filters.fromGstin" @change="load">
                <option v-for="g in gstins" :key="g.gstin" :value="g.gstin">{{ g.state }} ({{ g.gstin.slice(0, 2) }})</option>
              </select>
            </div>
            <div>
              <label class="form-label" for="gt-to">Received in</label>
              <select id="gt-to" class="form-input" v-model="filters.toGstin" @change="load">
                <option v-for="g in gstins" :key="g.gstin" :value="g.gstin" :disabled="g.gstin === filters.fromGstin">{{ g.state }} ({{ g.gstin.slice(0, 2) }})</option>
              </select>
            </div>
            <div>
              <label class="form-label" for="gt-date">Invoices since</label>
              <input id="gt-date" type="date" class="form-input" v-model="filters.fromDate" @change="load" />
            </div>
            <div>
              <label class="form-label" for="gt-txt">Invoice no</label>
              <input id="gt-txt" class="form-input" v-model="filters.txt" placeholder="PTMH26/…" @keydown.enter="load" @change="load" />
            </div>
          </div>
        </div>

        <div class="gt-tiles">
          <button v-for="t in tiles" :key="t.key" type="button" class="gt-tile"
            :class="[{ 'gt-tile--on': tab === t.key }, 'gt-tile--' + t.cls]" :aria-pressed="tab === t.key" @click="tab = t.key">
            <span class="gt-tile__n">{{ t.count }}</span>
            <span class="gt-tile__l">{{ t.label }}</span>
            <span class="gt-tile__v">{{ money(t.value) }}</span>
          </button>
        </div>

        <div v-if="error" class="gt-msg gt-msg--error">{{ error }}</div>
        <div v-if="wrong.length" class="gt-msg gt-msg--warn">
          <b>{{ wrong.length }} invoice{{ wrong.length > 1 ? 's have' : ' has' }} a receipt that needs correcting.</b>&nbsp;
          <button class="gt-link" @click="tab = 'wrong'">Show</button>
        </div>
        <div v-if="capped" class="gt-msg gt-msg--info">Showing the latest 500 invoices. Pick a later date to narrow down.</div>

        <div class="card">
          <div class="gt-listhd">
            <h2 class="gt-h" style="margin:0">{{ tabLabel }}</h2>
            <button v-if="can('gstin_send')" class="btn btn-primary" @click="$router.push({ path: '/roll-app/gstin-sell', query: { from: filters.fromGstin, to: filters.toGstin } })">
              + Sell goods
            </button>
          </div>
          <div v-if="loading" class="gt-empty">Loading…</div>
          <div v-else-if="!shown.length" class="gt-empty">
            {{ rows.length ? 'No invoices here.' : 'No invoices on this route since ' + day(filters.fromDate) + '.' }}
          </div>
          <div v-else class="gt-list">
            <button v-for="r in shown" :key="r.name" type="button" class="gt-item" @click="$router.push({ query: { invoice: r.name } })">
              <div class="gt-item__a">
                <b>{{ r.name }}</b>
                <span class="gt-dim">{{ day(r.posting_date) }}<template v-if="r.status !== 'Received'"> · {{ waiting(r.days) }}</template></span>
              </div>
              <div class="gt-item__b">
                <span>{{ units(r) }}</span>
                <span class="gt-dim">{{ r.batches }} item{{ r.batches === 1 ? '' : 's' }} · {{ rollText(r) }}</span>
              </div>
              <div class="gt-item__c">
                <span v-if="r.receipts.length">{{ r.receipts.map(p => p.name + (p.docstatus ? '' : ' (draft)')).join(', ') }}</span>
                <span v-else>No purchase receipt</span>
                <span class="gt-dim">{{ r.ship_to }}</span>
              </div>
              <div class="gt-item__d">
                <span class="gt-badge" :class="'gt-badge--' + STATUS_CLASS[r.status]">{{ r.status }}</span>
                <span class="gt-dim">{{ money(r.net_total) }}</span>
              </div>
              <div v-for="(w, i) in r.warnings" :key="i" class="gt-item__w gt-msg" :class="'gt-msg--' + w.level">{{ w.text }}</div>
            </button>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import TransferDetail from './TransferDetail.vue'
import { listGstinTransfers } from '@/api/frappe'
import { can } from '@/utils/access'
import { STATUSES, STATUS_CLASS, num, money, day } from '@/utils/gstinTransfer'

const auth = useAuthStore()
const route = useRoute()
const invoice = computed(() => String(route.query.invoice || ''))

const gstins = ref([])
const rows = ref([])
const capped = ref(false)
const loading = ref(false)
const error = ref('')
const tab = ref('open')
const filters = reactive({ fromGstin: '', toGstin: '', fromDate: '', txt: '' })
let seq = 0

async function load() {
  const mine = ++seq
  loading.value = true
  error.value = ''
  try {
    if (filters.fromGstin && filters.fromGstin === filters.toGstin) {
      filters.toGstin = gstins.value.find(g => g.gstin !== filters.fromGstin)?.gstin || ''
    }
    const d = await listGstinTransfers(filters)
    if (mine !== seq) return
    gstins.value = d.gstins
    rows.value = d.rows
    capped.value = d.capped
    filters.fromGstin = d.from_gstin || ''
    filters.toGstin = d.to_gstin || ''
    filters.fromDate = String(d.from_date).slice(0, 10)
  } catch (e) {
    if (mine === seq) { error.value = e.message || 'Could not load the invoices'; rows.value = [] }
  } finally {
    if (mine === seq) loading.value = false
  }
}

const wrong = computed(() => rows.value.filter(r => r.warnings.length))
const pick = key => key === 'open' ? rows.value.filter(r => r.status !== 'Received')
  : key === 'wrong' ? wrong.value : rows.value.filter(r => r.status === key)
const shown = computed(() => pick(tab.value))
const LABELS = { open: 'Not fully received', wrong: 'Receipts to correct', Pending: 'No receipt yet' }
const tabLabel = computed(() => LABELS[tab.value] || tab.value)
const tiles = computed(() => ['open', ...STATUSES].map(k => {
  const list = pick(k)
  return { key: k, label: LABELS[k] || k, cls: STATUS_CLASS[k] || 'open', count: list.length,
           value: list.reduce((s, r) => s + (Number(r.net_total) || 0), 0) }
}))

const waiting = d => d <= 0 ? 'today' : d === 1 ? '1 day' : `${d} days`
const units = r => r.units.map(u => u.received && u.received < u.qty
  ? `${num(u.received)} of ${num(u.qty)} ${u.uom}` : `${num(u.qty)} ${u.uom}`).join(' + ')
const rollText = r => r.rolls_sent
  ? `${r.rolls_received}/${r.rolls_sent} rolls received`
  : r.rolls_received ? `${r.rolls_received} rolls received` : 'no packing list'

onMounted(() => { if (!invoice.value) load() })
// Back from an invoice: its status may have changed
watch(invoice, v => { if (!v) load() })
</script>

<style src="./gstin.css"></style>
<style scoped>
.gt-tiles { display:grid; grid-template-columns:repeat(5,1fr); gap:10px; }
.gt-tile { background:#fff; border:2px solid transparent; border-radius:12px; padding:12px 14px; text-align:left; font:inherit; cursor:pointer; box-shadow:0 1px 3px rgba(0,0,0,.06); }
.gt-tile--on { border-color:var(--app-primary,#1e3a5f); }
.gt-tile span { display:block; }
.gt-tile__n { font-size:26px; font-weight:800; color:#0f172a; line-height:1.1; }
.gt-tile__l { font-size:13px; font-weight:600; color:#334155; margin-top:4px; }
.gt-tile__v { font-size:12px; color:#64748b; margin-top:2px; }
.gt-tile--pending .gt-tile__n { color:#b91c1c; }
.gt-tile--draft .gt-tile__n { color:#92400e; }
.gt-tile--partial .gt-tile__n { color:#1e40af; }
.gt-tile--received .gt-tile__n { color:#166534; }
@media (max-width:760px) { .gt-tiles { grid-template-columns:repeat(2,1fr); } .gt-tile--open { grid-column:1/-1; } }
.gt-listhd { display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:12px; }
.gt-list { display:flex; flex-direction:column; }
.gt-item { display:grid; grid-template-columns:1.1fr 1.3fr 1.6fr 130px; gap:4px 14px; padding:12px 6px; border:none; border-top:1px solid #e2e8f0; background:none; text-align:left; font:inherit; font-size:13px; color:#0f172a; cursor:pointer; }
.gt-item:hover { background:#f8fafc; }
.gt-item > div:not(.gt-item__w) { display:flex; flex-direction:column; gap:2px; min-width:0; overflow-wrap:anywhere; }
.gt-item__d { align-items:flex-end; }
.gt-item__w { grid-column:1/-1; }
@media (max-width:760px) {
  .gt-item { grid-template-columns:1fr auto; }
  .gt-item__a { order:1; } .gt-item__d { order:2; } .gt-item__b { order:3; } .gt-item__c { order:4; } .gt-item__w { order:5; }
  .gt-item__b, .gt-item__c { grid-column:1/-1; }
}
</style>
