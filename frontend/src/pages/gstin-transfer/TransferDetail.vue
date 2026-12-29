<template>
  <div v-if="!t" class="card gt-empty">
    <div v-if="error" class="gt-msg gt-msg--error">{{ error }}</div>
    <template v-else>Loading…</template>
  </div>
  <template v-else>
    <!-- Summary -->
    <div class="card">
      <div class="td-top">
        <div>
          <div class="td-name">{{ inv.name }}</div>
          <div class="gt-sub">{{ t.from.state }} → {{ t.to.state }} · {{ day(inv.posting_date) }}</div>
          <div class="gt-sub">To: {{ inv.shipping_address_name || inv.customer_name }}<span v-if="inv.vehicle_no"> · {{ inv.vehicle_no }}</span></div>
        </div>
        <div class="td-right">
          <span v-if="inv.docstatus === 1" class="gt-badge" :class="'gt-badge--' + STATUS_CLASS[t.status]">{{ t.status }}</span>
          <span v-else class="gt-badge gt-badge--muted">{{ inv.docstatus ? 'Cancelled' : 'Draft invoice' }}</span>
          <a :href="deskUrl('sales-invoice', inv.name)" target="_blank" rel="noopener">Open in ERPNext</a>
        </div>
      </div>
      <div v-for="(w, i) in t.warnings" :key="i" class="gt-msg" :class="'gt-msg--' + w.level" style="margin-top:10px">{{ w.text }}</div>
      <div v-if="inv.docstatus === 0" class="gt-msg gt-msg--info" style="margin-top:10px">
        This invoice is a draft. Check rates and submit it in ERPNext; {{ t.to.state }} can receive it after that.
      </div>
      <div v-if="done" class="gt-msg gt-msg--ok" style="margin-top:10px">{{ done }}</div>

      <div class="gt-tablewrap" style="margin-top:14px">
        <table class="gt-table gt-lines">
          <thead><tr><th>Item / batch</th><th class="r">Invoiced</th><th class="r">Rolls packed</th><th class="r">Received</th><th class="r">Open</th></tr></thead>
          <tbody>
            <tr v-for="l in t.lines" :key="l.item_code + l.batch">
              <td class="gt-mono">{{ l.item_code }}<div class="gt-dim">{{ l.batch }}</div></td>
              <td class="r" data-l="Invoiced">{{ num(l.qty) }} {{ l.uom }}</td>
              <td class="r" data-l="Packed">{{ l.packed_rolls ? l.packed_rolls + ' rolls' : '—' }}<div v-if="l.packed_rolls" class="gt-dim">{{ num(l.packed_qty) }} {{ l.uom }}</div></td>
              <td class="r" data-l="Received">{{ num(l.received) }}<div v-if="l.in_draft" class="gt-dim">+ {{ num(l.in_draft) }} in draft</div></td>
              <td class="r" data-l="Open"><b>{{ l.balance ? num(l.balance) : '0' }}</b></td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="t.receipts.length" class="gt-sub" style="margin-top:12px">
        Purchase receipts:
        <span v-for="(r, i) in t.receipts" :key="r.name">{{ i ? ', ' : '' }}<a :href="deskUrl('purchase-receipt', r.name)" target="_blank" rel="noopener">{{ r.name }}</a>{{ r.docstatus ? '' : ' (draft, submit it in ERPNext)' }}</span>
      </div>
    </div>

    <div class="td-tabs" role="tablist" v-if="inv.docstatus < 2">
      <button role="tab" :aria-selected="tab === 'receive'" :class="{ on: tab === 'receive' }" @click="tab = 'receive'">Receive in {{ t.to.state }}</button>
      <button role="tab" :aria-selected="tab === 'pack'" :class="{ on: tab === 'pack' }" @click="tab = 'pack'">Packing list</button>
    </div>

    <!-- ── Receive ─────────────────────────────────────────────────────── -->
    <div class="card" v-if="tab === 'receive' && inv.docstatus < 2">
      <div v-if="inv.docstatus === 0" class="gt-empty">Nothing to receive until the invoice is submitted.</div>
      <div v-else-if="!openLines.length" class="gt-empty">Nothing is open on this invoice.</div>
      <div v-else-if="!t.can_receive" class="gt-empty">You don't have the right to make purchase receipts.</div>
      <template v-else>
        <div v-if="t.rolls.length && t.roll_source !== 'packing'" class="gt-msg gt-msg--info" style="margin-bottom:12px">
          No packing list was made for this invoice, so these rolls come from {{ t.roll_source }}.
        </div>
        <template v-if="openRolls.length">
          <RollScanBox ref="scanBox" :flash="flash" :disabled="!!saving" @scan="onReceiveScan">{{ tickedRolls.length }} of {{ openRolls.length }} rolls</RollScanBox>
          <div v-if="unsure" class="gt-msg gt-msg--warn" style="margin-top:10px">
            {{ unsure.text }}
            <div class="gt-btns" style="margin-top:8px">
              <button class="btn btn-outline" @click="unsure = null">Not this roll</button>
              <button class="btn btn-primary" @click="tick(unsure.roll); unsure = null">It is this roll</button>
            </div>
          </div>
        </template>
        <div v-for="g in receiveGroups" :key="g.key" class="gt-batch">
          <div class="gt-batch__hd"><div><b>{{ g.item_code }}</b><div class="gt-dim gt-mono">{{ g.batch }}</div></div>
            <div class="r">{{ g.rolls.filter(r => r.received_on || ticked[r.key]).length }}/{{ g.rolls.length }}</div></div>
          <div class="gt-rolls">
            <button v-for="r in g.rolls" :key="r.key" type="button" class="gt-roll" :disabled="!!saving"
              :class="{ 'gt-roll--on': ticked[r.key], 'gt-roll--done': r.received_on, 'gt-roll--hit': hit === r.key }"
              :aria-pressed="!!(r.received_on || ticked[r.key])" @click="toggle(r)">
              <b>{{ ticked[r.key] || r.received_on ? '✓ ' : '' }}{{ r.roll }}</b>
              <span>{{ r.received_on ? r.received_on : `${num(r.qty)} ${r.uom}` }}</span>
            </button>
          </div>
        </div>
        <div v-for="l in qtyLines" :key="l.item_code + l.batch" class="gt-batch">
          <div class="gt-batch__hd"><div><b>{{ l.item_code }}</b><div class="gt-dim gt-mono">{{ l.batch || 'No batch' }} · no roll list, enter the quantity</div></div></div>
          <div class="gt-row" style="align-items:center">
            <input type="number" inputmode="decimal" min="0" :max="l.balance" step="any" class="form-input" v-model="qty[l.item_code + '|' + l.batch]" :aria-label="'Quantity of ' + l.item_code" placeholder="0" />
            <span class="gt-fit gt-sub">of {{ num(l.balance) }} {{ l.uom }}</span>
          </div>
        </div>

        <div class="gt-row gt-stack" style="margin-top:16px">
          <div>
            <label class="form-label" for="td-wh">Received into warehouse</label>
            <select id="td-wh" class="form-input" v-model="warehouse">
              <option value="">Select…</option>
              <option v-for="w in defaults?.warehouses || []" :key="w.name" :value="w.name">{{ w.name }}</option>
            </select>
          </div>
          <div v-if="defaults?.received_at_options.length">
            <label class="form-label" for="td-at">Received at</label>
            <select id="td-at" class="form-input" v-model="receivedAt">
              <option v-for="o in defaults.received_at_options" :key="o">{{ o }}</option>
            </select>
          </div>
        </div>
        <div v-if="defaultsError" class="gt-msg gt-msg--error" style="margin-top:12px">{{ defaultsError }}</div>
        <div v-if="openRolls.length && tickedRolls.length && tickedRolls.length < openRolls.length" class="gt-msg gt-msg--warn" style="margin-top:12px">
          {{ openRolls.length - tickedRolls.length }} roll(s) not scanned. They stay open on this invoice and can be received later.
        </div>
        <div v-if="error" class="gt-msg gt-msg--error" style="margin-top:12px">{{ error }}</div>
        <div class="gt-btns" style="margin-top:14px">
          <button class="btn btn-outline" :disabled="!canReceive" @click="receive(0)">{{ saving === 'draft' ? 'Saving…' : 'Save as draft' }}</button>
          <button v-if="t.can_submit_receipt" class="btn btn-primary" :disabled="!canReceive" @click="receive(1)">{{ saving === 'submit' ? 'Submitting…' : 'Receive ' + receiveText }}</button>
        </div>
      </template>
    </div>

    <!-- ── Packing list ────────────────────────────────────────────────── -->
    <div class="card" v-if="tab === 'pack' && inv.docstatus < 2">
      <div v-if="!saleLists.length" class="gt-sub">No rolls are linked to this invoice yet.</div>
      <div v-for="p in saleLists" :key="p.name" class="gt-batch">
        <div class="gt-batch__hd">
          <div><b>{{ p.item_code }}</b><div class="gt-dim gt-mono">{{ p.batch }}</div>
            <div class="gt-dim">{{ p.rolls }} rolls · {{ num(p.qty) }} {{ p.uom }} · <a :href="deskUrl('roll-packing-list', p.name)" target="_blank" rel="noopener">{{ p.name }}</a></div></div>
          <button v-if="t.can_pack" class="gt-link" :disabled="!!saving" @click="confirmCancel = p.name">Remove</button>
        </div>
        <div v-if="confirmCancel === p.name" class="gt-msg gt-msg--warn">
          Cancel {{ p.name }} and take its {{ p.rolls }} rolls off this invoice?
          <div class="gt-btns" style="margin-top:8px">
            <button class="btn btn-outline" @click="confirmCancel = ''">Keep it</button>
            <button class="btn btn-primary" :disabled="!!saving" @click="removeList(p.name)">Cancel packing list</button>
          </div>
        </div>
      </div>

      <template v-if="t.can_pack && needsPacking">
        <h2 class="gt-h" style="margin-top:18px">Add rolls</h2>
        <button v-if="suggestion?.rolls.length && !toPack.length" class="btn btn-outline btn-full" style="margin-bottom:10px" @click="toPack = [...suggestion.rolls]">
          Load {{ suggestion.rolls.length }} rolls from {{ suggestion.source }}
        </button>
        <RollScanBox ref="packBox" :flash="flash" :disabled="!!saving" @scan="onPackScan">{{ toPack.length }} rolls</RollScanBox>
        <div v-for="g in packGroups" :key="g.key" class="gt-batch">
          <div class="gt-batch__hd"><div><b>{{ g.item_code }}</b><div class="gt-dim gt-mono">{{ g.batch }}</div></div>
            <div class="r">{{ g.rolls.length }} rolls<div class="gt-dim" :class="{ 'gt-over': isOver(g) }">{{ qtyText(g.rolls) }} of {{ num(billed(g)) }} invoiced</div></div></div>
          <div class="gt-rolls">
            <button v-for="r in g.rolls" :key="r.key" type="button" class="gt-roll gt-roll--on" :title="'Remove roll ' + r.roll" @click="toPack = toPack.filter(x => x.key !== r.key)">
              <b>{{ r.roll }}</b><span>{{ num(r.qty) }} {{ r.uom }} · tap to remove</span>
            </button>
          </div>
        </div>
        <button v-if="toPack.length" class="btn btn-primary btn-full" style="margin-top:14px" :disabled="!!saving" @click="pack">
          {{ saving ? 'Saving…' : `Create packing list${packGroups.length > 1 ? 's' : ''} (${toPack.length} rolls, ${packGroups.length} batch${packGroups.length > 1 ? 'es' : ''})` }}
        </button>
      </template>
      <div v-if="error" class="gt-msg gt-msg--error" style="margin-top:12px">{{ error }}</div>
      <div v-if="!t.can_pack" class="gt-sub" style="margin-top:10px">You don't have the right to add packing lists.</div>
    </div>
  </template>
</template>

<script setup>
import { ref, reactive, computed, watch, onMounted } from 'vue'
import RollScanBox from '@/components/RollScanBox.vue'
import {
  getGstinTransfer, getSuggestedRolls, addPackingLists, cancelPackingList,
  getReceiptDefaults, createGstinReceipt, resolveSaleRoll,
} from '@/api/frappe'
import { STATUS_CLASS, num, day, deskUrl, qtyText, matchScan, groupByBatch } from '@/utils/gstinTransfer'

const props = defineProps({ name: { type: String, required: true } })

const t = ref(null)
const inv = computed(() => t.value.invoice)
const error = ref('')
const done = ref('')
const saving = ref('')
const flash = ref(null)
const tab = ref('receive')

// Receive
const ticked = reactive({})
const qty = reactive({})
const hit = ref('')
const unsure = ref(null)
const warehouse = ref('')
const receivedAt = ref('')
const defaults = ref(null)
const defaultsError = ref('')
const scanBox = ref(null)
// Pack
const suggestion = ref(null)
const toPack = ref([])
const confirmCancel = ref('')
const packBox = ref(null)

const storeKey = `ROLL_GSTIN_RECEIVE:${props.name}`

function show(data) {
  t.value = data
  const open = new Set(data.rolls.filter(r => !r.received_on).map(r => r.key))
  for (const k of Object.keys(ticked)) if (!open.has(k)) delete ticked[k]
}

const openLines = computed(() => t.value.lines.filter(l => l.balance > 0.01))
const openRolls = computed(() => t.value.rolls.filter(r => !r.received_on))
const tickedRolls = computed(() => openRolls.value.filter(r => ticked[r.key]))
const receiveGroups = computed(() => groupByBatch(t.value.rolls))
const qtyLines = computed(() => openLines.value.filter(l =>
  !t.value.rolls.some(r => r.item_code === l.item_code && r.batch === l.batch)))
const typedQty = computed(() => qtyLines.value
  .map(l => ({ item_code: l.item_code, batch: l.batch, uom: l.uom, qty: Number(qty[l.item_code + '|' + l.batch]) || 0 }))
  .filter(q => q.qty > 0))
const canReceive = computed(() => !saving.value && !!warehouse.value && (tickedRolls.value.length || typedQty.value.length))
const receiveText = computed(() => [
  tickedRolls.value.length ? `${tickedRolls.value.length} roll${tickedRolls.value.length === 1 ? '' : 's'}` : '',
  typedQty.value.length ? qtyText(typedQty.value) : '',
].filter(Boolean).join(' + '))

const saleLists = computed(() => t.value.packing_lists.filter(p => p.document_type === 'Sales Invoice'))
const packGroups = computed(() => groupByBatch(toPack.value))
const billed = g => t.value.lines.find(l => l.item_code === g.item_code && l.batch === g.batch)?.qty || 0
const isOver = g => g.rolls.reduce((s, r) => s + r.qty, 0) > billed(g) * 1.05
const needsPacking = computed(() => t.value.lines.some(l => l.batch && l.packed_qty < l.qty * 0.98))

// ── Receive ──────────────────────────────────────────────────────────────
function tick(r) {
  ticked[r.key] = true
  hit.value = r.key
  flash.value = { kind: 'ok', msg: `Roll ${r.roll} ✓  ${num(r.qty)} ${r.uom}` }
}
function toggle(r) {
  if (r.received_on) return
  if (ticked[r.key]) delete ticked[r.key]
  else tick(r)
}
function onReceiveScan(value) {
  unsure.value = null
  const m = matchScan(value, t.value.rolls)
  if (m.error) { flash.value = { kind: 'err', msg: m.error }; return }
  if (m.roll.received_on) { flash.value = { kind: 'warn', msg: `Roll ${m.roll.roll} was already received on ${m.roll.received_on}` }; return }
  if (ticked[m.roll.key]) { flash.value = { kind: 'warn', msg: `Roll ${m.roll.roll} is already ticked` }; return }
  if (m.unsure) {
    unsure.value = { roll: m.roll, text: m.unsure }
    flash.value = null
    scanBox.value?.close()
    return
  }
  tick(m.roll)
}
// A half-scanned truck survives a refresh or a phone call
watch([ticked, warehouse], () => {
  try {
    const keys = Object.keys(ticked)
    if (keys.length) localStorage.setItem(storeKey, JSON.stringify({ keys, warehouse: warehouse.value }))
    else localStorage.removeItem(storeKey)
  } catch { /* private mode */ }
})
function restore() {
  try {
    const s = JSON.parse(localStorage.getItem(storeKey) || 'null')
    if (!s) return
    const open = new Set(openRolls.value.map(r => r.key))
    for (const k of s.keys) if (open.has(k)) ticked[k] = true
    warehouse.value = s.warehouse || ''
  } catch { /* ignore */ }
}

async function loadDefaults() {
  if (!t.value.can_receive || inv.value.docstatus !== 1 || !openLines.value.length) return
  try {
    defaults.value = await getReceiptDefaults(props.name)
    receivedAt.value = defaults.value.received_at || defaults.value.received_at_options[0] || ''
    const names = defaults.value.warehouses.map(w => w.name)
    if (!names.includes(warehouse.value)) warehouse.value = names.length === 1 ? names[0] : ''
  } catch (e) { defaultsError.value = e.message }
}

async function receive(submit) {
  saving.value = submit ? 'submit' : 'draft'
  error.value = ''
  done.value = ''
  try {
    const r = await createGstinReceipt({
      name: props.name, warehouse: warehouse.value, received_at: receivedAt.value || undefined,
      rolls: tickedRolls.value.map(x => x.key), quantities: typedQty.value, submit,
    })
    for (const k of Object.keys(ticked)) delete ticked[k]
    for (const k of Object.keys(qty)) delete qty[k]
    flash.value = null
    show(r.transfer)
    done.value = `${r.name} ${r.docstatus ? 'submitted' : 'saved as draft'}${r.rolls ? ` with ${r.rolls} roll${r.rolls === 1 ? '' : 's'}` : ''}.`
    window.scrollTo({ top: 0, behavior: 'smooth' })
  } catch (e) { error.value = e.message } finally { saving.value = '' }
}

// ── Packing ──────────────────────────────────────────────────────────────
async function onPackScan(value) {
  try {
    const r = await resolveSaleRoll(value, {
      batches: t.value.lines.map(l => l.batch).filter(Boolean), fromGstin: t.value.from.gstin, invoice: props.name,
    })
    if (toPack.value.some(x => x.key === r.key) || (t.value.roll_source === 'packing' && t.value.rolls.some(x => x.key === r.key))) {
      flash.value = { kind: 'warn', msg: `Roll ${r.roll} is already added` }
      return
    }
    toPack.value = [...toPack.value, r]
    flash.value = { kind: 'ok', msg: `Roll ${r.roll} added  ${num(r.qty)} ${r.uom}` }
  } catch (e) { flash.value = { kind: 'err', msg: e.message } }
}
async function loadSuggestion() {
  if (!t.value.can_pack || !needsPacking.value) return
  try { suggestion.value = await getSuggestedRolls(props.name) } catch { suggestion.value = null }
}
async function pack() {
  saving.value = 'pack'
  error.value = ''
  done.value = ''
  try {
    const n = toPack.value.length
    show(await addPackingLists(props.name, toPack.value))
    toPack.value = []
    flash.value = null
    done.value = `${n} rolls linked to ${props.name}.`
    window.scrollTo({ top: 0, behavior: 'smooth' })
    loadSuggestion()
  } catch (e) { error.value = e.message } finally { saving.value = '' }
}
async function removeList(name) {
  saving.value = 'pack'
  done.value = ''
  error.value = ''
  try {
    show(await cancelPackingList(name))
    done.value = `${name} cancelled.`
    confirmCancel.value = ''
    loadSuggestion()
  } catch (e) { error.value = e.message; confirmCancel.value = '' } finally { saving.value = '' }
}

watch(tab, () => { flash.value = null; error.value = ''; unsure.value = null })

onMounted(async () => {
  try {
    show(await getGstinTransfer(props.name))
    if (inv.value.docstatus === 0 || (t.value.can_pack && !t.value.can_receive)) tab.value = 'pack'
    restore()
    loadDefaults()
    loadSuggestion()
  } catch (e) { error.value = e.message || 'Could not open the invoice' }
})
</script>

<style scoped>
.td-top { display:flex; justify-content:space-between; gap:12px; }
.td-name { font-size:19px; font-weight:800; color:#0f172a; overflow-wrap:anywhere; }
.td-right { display:flex; flex-direction:column; align-items:flex-end; gap:8px; font-size:13px; flex-shrink:0; }
.td-tabs { display:grid; grid-template-columns:1fr 1fr; gap:8px; }
.td-tabs button { padding:12px 8px; border:2px solid #e2e8f0; border-radius:12px; background:#fff; font:inherit; font-size:14px; font-weight:700; color:#334155; cursor:pointer; }
.td-tabs button.on { border-color:var(--app-primary,#1e3a5f); color:var(--app-primary,#1e3a5f); }
</style>
