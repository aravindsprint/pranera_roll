<template>
  <div class="gt-page">
    <AppHeader title="Roll Count" active="roll-stock" :username="auth.username" :designation="auth.designation" :show-back="true" />
    <div class="gt-content">
      <div v-if="loadError" class="gt-msg gt-msg--error">{{ loadError }}</div>
      <div v-if="saved" class="gt-msg gt-msg--ok" role="status">{{ saved }}</div>
      <template v-if="warehouses.length">
        <div class="card">
          <p class="gt-sub" style="margin:0 0 12px">Scan every roll that stands in the warehouse. This records which rolls are there. It doesn't change the stock in ERPNext.</p>
          <label class="form-label" for="rc-wh">Warehouse</label>
          <select id="rc-wh" class="form-input" v-model="warehouse" :disabled="saving || busy > 0" @change="restore">
            <option value="">Select…</option>
            <option v-for="w in warehouses" :key="w" :value="w">{{ w }}</option>
          </select>
        </div>

        <div v-if="warehouse" class="card">
          <h2 class="gt-h">Scanned, not saved yet</h2>
          <RollScanBox :flash="flash" :disabled="saving" @scan="onScan">{{ rolls.length }} rolls</RollScanBox>
          <div v-if="!rolls.length" class="gt-sub" style="margin-top:12px">Finish one batch, save it, then start the next. Once a batch is saved, its rolls that weren't scanned can't be sold.</div>
          <div v-for="g in groups" :key="g.key" class="gt-batch">
            <div class="gt-batch__hd"><div><b>{{ g.item_code }}</b><div class="gt-dim gt-mono">{{ g.batch }}</div></div>
              <div class="r">{{ g.rolls.length }} roll{{ g.rolls.length === 1 ? '' : 's' }}<div class="gt-dim">{{ qtyText(g.rolls) }}</div></div></div>
            <div class="gt-rolls">
              <button v-for="r in g.rolls" :key="r.key" type="button" class="gt-roll gt-roll--on" :aria-label="'Remove roll ' + r.roll" @click="remove(r)">
                <b>{{ r.roll }}</b><span>{{ num(r.qty) }} {{ r.uom }}</span>
              </button>
            </div>
          </div>
          <div v-if="error" class="gt-msg gt-msg--error" role="alert" style="margin-top:12px">{{ error }}</div>
          <button v-if="rolls.length" class="btn btn-primary btn-full" style="margin-top:14px" :disabled="saving || busy > 0" @click="save">{{ saving ? 'Saving…' : `Save ${rolls.length} rolls, ${qtyText(rolls)}` }}</button>
        </div>

        <div v-if="warehouse" class="card">
          <h2 class="gt-h">Saved counts</h2>
          <div v-if="!mine.length" class="gt-sub">Nothing saved for this warehouse yet.</div>
          <div v-for="l in mine" :key="l.name" class="gt-batch rc-saved">
            <div><b>{{ l.item_code }}</b><div class="gt-dim gt-mono">{{ l.batch }}</div><div class="gt-dim">{{ l.name }} · {{ day(l.creation) }}</div></div>
            <div class="r">{{ l.rolls }} rolls<div class="gt-dim">{{ l.total_roll_weight ? num(l.total_roll_weight) + ' Kgs' : num(l.total_pcs_qty) + ' Pcs' }}</div>
              <template v-if="asking === l.name"><button type="button" class="gt-link rc-no" :disabled="saving" @click="undo(l)">Yes, undo</button> <button type="button" class="gt-link" @click="asking = ''">Keep</button></template>
              <button v-else type="button" class="gt-link" @click="asking = l.name">Undo</button>
            </div>
          </div>
        </div>
      </template>
      <div v-else-if="!loadError" class="card gt-empty">{{ loaded ? 'No warehouses to count.' : 'Loading…' }}</div>
    </div>
  </div>
</template>

<script setup>
// One-time count of rolls received without a roll list (server:
// api/roll_stock.py). Scans are kept on this device until they are saved.
import { ref, computed, watch, onMounted } from 'vue'
import { useRoute } from 'vue-router'
import '../gstin-transfer/gstin.css'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import RollScanBox from '@/components/RollScanBox.vue'
import { getCountOptions, checkCountRoll, saveRollCount, undoRollCount } from '@/api/frappe'
import { num, day, qtyText, groupByBatch, parseSticker } from '@/utils/gstinTransfer'

const auth = useAuthStore()
const route = useRoute()
const gstin = ref('')
const warehouses = ref([])
const lists = ref([])
const warehouse = ref('')
const rolls = ref([])
const flash = ref(null)
const error = ref('')
const loadError = ref('')
const loaded = ref(false)
const saved = ref('')
const saving = ref(false)
const busy = ref(0)
const asking = ref('')

const groups = computed(() => groupByBatch(rolls.value))
const mine = computed(() => lists.value.filter(l => l.warehouse === warehouse.value))
const remove = r => { rolls.value = rolls.value.filter(x => x.key !== r.key) }

const draftKey = () => `ROLL_COUNT|${window.__FRAPPE_SESSION__?.user || ''}|${warehouse.value}`
function restore() {
  flash.value = null
  error.value = ''
  saved.value = ''
  let kept = []
  try { kept = JSON.parse(localStorage.getItem(draftKey()) || '[]') } catch { /* start empty */ }
  rolls.value = Array.isArray(kept) ? kept : []
}
watch(rolls, v => {
  if (!warehouse.value) return
  try { v.length ? localStorage.setItem(draftKey(), JSON.stringify(v)) : localStorage.removeItem(draftKey()) } catch { /* private mode */ }
})

async function onScan(value) {
  saved.value = ''
  const s = parseSticker(value)
  if (rolls.value.some(r => r.roll === s.roll && r.batch === s.batch)) { flash.value = { kind: 'warn', msg: `Roll ${s.roll} is already scanned` }; return }
  busy.value++
  try {
    const r = await checkCountRoll(value, gstin.value, warehouse.value)
    if (rolls.value.some(x => x.key === r.key)) { flash.value = { kind: 'warn', msg: `Roll ${r.roll} is already scanned` }; return }
    rolls.value = [...rolls.value, r]
    flash.value = { kind: 'ok', msg: `Roll ${r.roll} added  ${num(r.qty)} ${r.uom}` }
  } catch (e) { flash.value = { kind: 'err', msg: e.message } } finally { busy.value-- }
}

async function save() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    const d = await saveRollCount({ gstin: gstin.value, warehouse: warehouse.value, rolls: rolls.value })
    rolls.value = []
    flash.value = null
    saved.value = `${d.rolls} rolls saved.`
    window.scrollTo({ top: 0 })
    await load()
  } catch (e) { error.value = e.message } finally { saving.value = false }
}
async function undo(l) {
  saving.value = true
  error.value = ''
  try {
    await undoRollCount(l.name, gstin.value)
    saved.value = `Count of batch ${l.batch} undone.`
    await load()
  } catch (e) { saved.value = ''; loadError.value = e.message } finally { saving.value = false; asking.value = '' }
}
async function load() {
  loadError.value = ''
  try {
    const d = await getCountOptions(gstin.value)
    gstin.value = d.gstin
    warehouses.value = d.warehouses
    lists.value = d.lists
  } catch (e) { loadError.value = e.message } finally { loaded.value = true }
}
onMounted(async () => {
  await load()
  const w = String(route.query.warehouse || '')
  if (warehouses.value.includes(w)) { warehouse.value = w; restore() }
})
</script>

<style scoped>
.rc-saved { display:flex; justify-content:space-between; gap:12px; font-size:13px; }
.rc-saved > div:first-child { min-width:0; overflow-wrap:anywhere; }
.rc-saved .r { text-align:right; flex-shrink:0; }
.rc-saved .gt-link { min-height:32px; }
.rc-no { color:#b91c1c; margin-right:12px; }
</style>
