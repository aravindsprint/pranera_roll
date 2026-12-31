<template>
  <div class="gt-page">
    <AppHeader :title="(state || 'State') + ' Roll Stock'" active="roll-stock" :username="auth.username" :designation="auth.designation" :show-back="true" />
    <div class="gt-content">
      <div class="card">
        <div class="gt-row gt-stack">
          <div v-if="sellers.length > 1">
            <label class="form-label" for="rs-state">State</label>
            <select id="rs-state" class="form-input" v-model="gstin" @change="load"><option v-for="s in sellers" :key="s.gstin" :value="s.gstin">{{ s.state }}</option></select>
          </div>
          <div>
            <label class="form-label" for="rs-wh">Warehouse</label>
            <select id="rs-wh" class="form-input" v-model="warehouse">
              <option value="">All warehouses</option>
              <option v-for="w in warehouses" :key="w" :value="w">{{ w }}</option>
            </select>
          </div>
          <div>
            <label class="form-label" for="rs-txt">Find</label>
            <input id="rs-txt" class="form-input" v-model="txt" placeholder="Item, batch or roll no" autocomplete="off" />
          </div>
        </div>
        <label class="rs-check"><input type="checkbox" v-model="onlyOpen" /> Only batches not fully matched to rolls</label>
      </div>

      <div v-if="error" class="gt-msg gt-msg--error" role="alert">{{ error }} <button class="gt-link" @click="load">Try again</button></div>
      <div v-if="loading" class="card gt-empty">Loading…</div>

      <template v-else-if="loaded">
        <div class="rs-tiles">
          <div class="rs-tile"><span>In stock</span><b>{{ qtyText(shown) }}</b><small>{{ batchCount }} batch{{ batchCount === 1 ? '' : 'es' }}</small></div>
          <div class="rs-tile"><span>With roll numbers</span><b>{{ qtyText(shown, 'roll_qty') }}</b><small>{{ rollCount }} rolls</small></div>
          <div class="rs-tile" :class="{ 'rs-tile--warn': openRows.length }"><span>Not matched</span><b>{{ openRows.length ? qtyText(openRows, 'unmatched') : '0' }}</b><small>{{ openRows.length }} to check</small></div>
        </div>
        <button v-if="canCount" class="btn btn-outline btn-full" @click="$router.push({ path: '/roll-app/roll-count', query: warehouse ? { warehouse } : {} })">Count rolls</button>

        <div v-if="gone.length" class="gt-msg gt-msg--warn">
          <b>{{ gone.length }} rolls are recorded here, but ERPNext has no stock left of their batch.</b> They were probably sold or moved in ERPNext without a roll list:
          {{ gone.slice(0, 12).map(r => r.roll + ' (' + r.batch + ')').join(', ') }}{{ gone.length > 12 ? '…' : '' }}
        </div>

        <div class="card">
          <h2 class="gt-h">Batches</h2>
          <div v-if="!shown.length" class="gt-empty">{{ rows.length ? 'Nothing matches.' : 'No fabric in stock.' }}</div>
          <div v-for="r in shown" :key="keyOf(r)" class="gt-batch">
            <button type="button" class="rs-hd" :aria-expanded="isOpen(r)" @click="toggle(r)">
              <span class="rs-hd__l"><b>{{ r.item_code }}</b><span class="gt-dim gt-mono">{{ r.batch }}</span><span class="gt-dim">{{ r.warehouse }}</span></span>
              <span class="rs-hd__r"><b>{{ num(r.qty) }} {{ r.uom }}</b><span class="gt-dim">{{ r.rolls.length }} roll{{ r.rolls.length === 1 ? '' : 's' }} {{ isOpen(r) ? '▴' : '▾' }}</span></span>
            </button>
            <div v-if="gap(r)" class="rs-gap">{{ gap(r) }}</div>
            <div v-if="isOpen(r)" class="gt-rolls" style="margin-top:10px">
              <div v-for="x in r.rolls" :key="x.key" class="gt-roll rs-roll" :class="{ 'gt-roll--hit': hit(x) }">
                <b>{{ x.roll }}</b><span>{{ num(x.qty) }} {{ x.uom }} · {{ x.counted ? 'counted' : x.document }}</span>
              </div>
              <div v-if="!r.rolls.length" class="gt-sub">No roll numbers recorded yet.</div>
            </div>
          </div>
        </div>

        <details v-if="looseShown.length" class="card">
          <summary class="rs-sum">Items without a batch ({{ looseShown.length }})</summary>
          <div v-for="r in looseShown" :key="r.warehouse + r.item_code" class="rs-loose"><span class="gt-mono">{{ r.item_code }}<span class="gt-dim" style="display:block">{{ r.item_name }} · {{ r.warehouse }}</span></span><b>{{ num(r.qty) }} {{ r.uom }}</b></div>
        </details>
      </template>
    </div>
  </div>
</template>

<script setup>
// Roll-wise stock of a state (server: api/roll_stock.py). Read only.
import { ref, computed, onMounted } from 'vue'
import '../gstin-transfer/gstin.css'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import { getRollStock } from '@/api/frappe'
import { num, qtyText, isPcs } from '@/utils/gstinTransfer'

const auth = useAuthStore()
const sellers = ref([])
const gstin = ref('')
const warehouses = ref([])
const rows = ref([])
const loose = ref([])
const gone = ref([])
const canCount = ref(false)
const warehouse = ref('')
const txt = ref('')
const onlyOpen = ref(false)
const opened = ref(new Set())
const loading = ref(true)
const loaded = ref(false)
const error = ref('')

const state = computed(() => sellers.value.find(s => s.gstin === gstin.value)?.state || '')
const keyOf = r => `${r.warehouse}|${r.item_code}|${r.batch}`
const needle = computed(() => txt.value.trim().toLowerCase())
const hit = x => !!needle.value && String(x.roll).toLowerCase() === needle.value
// Weighing differences: 2% of the batch, or half a piece
const isOff = r => Math.abs(r.unmatched) > (isPcs(r.uom) ? 0.5 : Math.max(0.5, r.qty * 0.02))
const inWarehouse = r => !warehouse.value || r.warehouse === warehouse.value
const has = (...v) => v.some(x => String(x || '').toLowerCase().includes(needle.value))
const shown = computed(() => rows.value.filter(r => inWarehouse(r) && (!onlyOpen.value || isOff(r))
  && (!needle.value || has(r.item_code, r.item_name, r.batch) || r.rolls.some(hit))))
const looseShown = computed(() => loose.value.filter(r => inWarehouse(r) && (!needle.value || has(r.item_code, r.item_name))))
const openRows = computed(() => shown.value.filter(isOff))
const rollCount = computed(() => shown.value.reduce((n, r) => n + r.rolls.length, 0))
const batchCount = computed(() => new Set(shown.value.map(r => r.batch)).size)
const isOpen = r => opened.value.has(keyOf(r)) || r.rolls.some(hit)
function toggle(r) {
  const s = new Set(opened.value)
  s.has(keyOf(r)) ? s.delete(keyOf(r)) : s.add(keyOf(r))
  opened.value = s
}
function gap(r) {
  if (!isOff(r)) return ''
  return r.unmatched > 0
    ? `${num(r.unmatched)} ${r.uom} not matched to rolls`
    : `Rolls add up to ${num(-r.unmatched)} ${r.uom} more than the stock. Some were probably sold or moved without a roll list.`
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const d = await getRollStock(gstin.value)
    sellers.value = d.sellers
    gstin.value = d.gstin
    warehouses.value = d.warehouses
    rows.value = d.rows
    loose.value = d.loose
    gone.value = d.gone
    canCount.value = d.can_count
    if (!d.warehouses.includes(warehouse.value)) warehouse.value = ''
    loaded.value = true
  } catch (e) { error.value = e.message || 'Could not load the stock' } finally { loading.value = false }
}
onMounted(load)
</script>

<style scoped>
.rs-check { display:flex; align-items:center; gap:8px; margin-top:12px; font-size:13px; color:#334155; min-height:32px; }
.rs-check input { width:18px; height:18px; }
.rs-tiles { display:grid; grid-template-columns:repeat(3,1fr); gap:10px; }
.rs-tile { background:#fff; border-radius:12px; padding:12px 14px; box-shadow:0 1px 3px rgba(0,0,0,.06); min-width:0; }
.rs-tile span, .rs-tile small { display:block; font-size:12px; color:#64748b; }
.rs-tile b { display:block; font-size:17px; color:#0f172a; margin:3px 0; overflow-wrap:anywhere; }
.rs-tile--warn b { color:#b45309; }
@media (max-width:640px) { .rs-tiles { grid-template-columns:1fr 1fr; } .rs-tile:first-child { grid-column:1/-1; } }
.rs-hd { display:flex; justify-content:space-between; gap:12px; width:100%; background:none; border:none; padding:0; text-align:left; font:inherit; font-size:13px; color:#0f172a; cursor:pointer; }
.rs-hd span { display:block; }
.rs-hd__l { min-width:0; overflow-wrap:anywhere; }
.rs-hd__r { flex-shrink:0; text-align:right; }
.rs-gap { margin-top:8px; font-size:12.5px; font-weight:600; color:#92400e; }
.rs-roll { cursor:default; }
.rs-sum { cursor:pointer; font-weight:700; font-size:14px; }
.rs-loose { display:flex; justify-content:space-between; gap:12px; padding:9px 0; border-top:1px solid #f1f5f9; font-size:13px; }
.rs-loose:first-of-type { margin-top:10px; }
.rs-loose b { flex-shrink:0; }
</style>
