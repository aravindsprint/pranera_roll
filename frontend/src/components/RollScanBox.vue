<template>
  <div class="rsb">
    <div class="rsb-row">
      <button type="button" class="btn btn-primary" :disabled="disabled" @click="open">
        <i class="pi pi-camera"></i> Scan
      </button>
      <input
        v-model="text" class="form-input rsb-input" :disabled="disabled"
        placeholder="or type / scanner-gun a roll no, then Enter"
        autocomplete="off" autocapitalize="off" spellcheck="false"
        @keydown.enter.prevent="submitText"
      />
    </div>
    <div v-if="flash" class="rsb-flash" :class="'rsb-flash--' + flash.kind" role="status">{{ flash.msg }}</div>

    <div v-if="camera.open" class="rsb-overlay" @click.self="close">
      <div class="rsb-modal">
        <div class="rsb-title">Scan roll stickers</div>
        <div id="gstin-roll-camera" class="rsb-camera"></div>
        <div class="rsb-count"><slot /></div>
        <div v-if="flash" class="rsb-flash" :class="'rsb-flash--' + flash.kind">{{ flash.msg }}</div>
        <div v-if="camera.error" class="rsb-flash rsb-flash--err">
          {{ camera.error }}
          <button type="button" class="btn btn-outline btn-full" style="margin-top:8px" @click="start">Retry</button>
        </div>
        <button type="button" class="btn btn-outline btn-full" style="margin-top:12px" @click="close">Done</button>
      </div>
    </div>
  </div>
</template>

<script setup>
// Camera + typed / scanner-gun roll entry. Emits 'scan' with the raw text; the
// page answers through the `flash` prop ({ kind: 'ok'|'warn'|'err', msg }).
import { ref, reactive, nextTick, onBeforeUnmount } from 'vue'
import { startCameraScanner, stopCameraScanner } from '@/utils/cameraScanner'

defineProps({ flash: { type: Object, default: null }, disabled: { type: Boolean, default: false } })
const emit = defineEmits(['scan'])

const text = ref('')
const camera = reactive({ open: false, error: '' })
let last = { value: '', at: 0 }

function submitText() {
  const v = text.value.trim()
  text.value = ''
  if (v) emit('scan', v)
}
// The camera reports the same sticker many times a second while it's in view.
function onCamera(value) {
  const now = Date.now()
  if (value === last.value && now - last.at < 2500) { last.at = now; return }
  last = { value, at: now }
  emit('scan', value)
}
async function start() {
  camera.error = ''
  await nextTick()
  try { await startCameraScanner('gstin-roll-camera', onCamera) } catch (e) { camera.error = e.message }
}
function open() { camera.open = true; start() }
async function close() { await stopCameraScanner(); camera.open = false }
defineExpose({ close })
onBeforeUnmount(() => { stopCameraScanner() })
</script>

<style scoped>
.rsb-row { display:flex; gap:8px; }
.rsb-row .btn { flex-shrink:0; }
.rsb-input { flex:1; min-width:0; }
.rsb-flash { margin-top:10px; padding:10px 12px; border-radius:8px; font-size:13px; font-weight:600; overflow-wrap:anywhere; }
.rsb-flash--ok { background:#dcfce7; color:#166534; }
.rsb-flash--warn { background:#fef3c7; color:#92400e; }
.rsb-flash--err { background:#fee2e2; color:#991b1b; }
.rsb-overlay { position:fixed; inset:0; background:rgba(15,23,42,.55); display:flex; align-items:center; justify-content:center; z-index:500; padding:16px; }
.rsb-modal { background:#fff; border-radius:14px; padding:18px; width:100%; max-width:420px; max-height:95vh; overflow:auto; }
.rsb-title { font-weight:700; font-size:16px; margin-bottom:10px; text-align:center; }
.rsb-camera { width:100%; aspect-ratio:1/1; border-radius:10px; overflow:hidden; background:#0f172a; }
.rsb-camera :deep(video) { width:100% !important; height:100% !important; object-fit:cover !important; }
.rsb-count { margin-top:10px; text-align:center; font-weight:700; }
</style>
