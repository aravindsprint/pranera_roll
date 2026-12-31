<template>
  <div>
    <AppHeader title="Roll App" :username="auth.username" :designation="auth.designation" />
    <div class="na">
      <div class="card na-card">
        <template v-if="access.error">
          <h2>Couldn't check your access</h2>
          <p>{{ access.error }}</p>
          <button class="btn btn-primary btn-full" :disabled="busy" @click="retry">{{ busy ? 'Checking…' : 'Try again' }}</button>
        </template>
        <template v-else-if="home !== '/roll-app/no-access'">
          <h2>This page isn't part of your role</h2>
          <p>If you need it, ask your system administrator to add the role to your user.</p>
          <button class="btn btn-primary btn-full" @click="$router.replace(home)">Go to my pages</button>
        </template>
        <template v-else>
          <h2>You don't have a Roll App role yet</h2>
          <p>Ask your system administrator to add one of these roles to <b>{{ user }}</b> in ERPNext: Roll App User, GSTIN Transfer Sender, GSTIN Transfer Receiver or Roll App Customer Sales.</p>
          <button class="btn btn-primary btn-full" :disabled="busy" @click="retry">{{ busy ? 'Checking…' : 'Check again' }}</button>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import AppHeader from '@/components/AppHeader.vue'
import { access, reloadAccess, homePath } from '@/utils/access'

const auth = useAuthStore()
const router = useRouter()
const route = useRoute()
const busy = ref(false)
const home = computed(homePath)
const user = window.__FRAPPE_SESSION__?.user || 'your user'

async function retry() {
  busy.value = true
  try {
    await reloadAccess()
    const from = String(route.query.from || '')
    if (!access.error && homePath() !== '/roll-app/no-access') router.replace(from.startsWith('/roll-app') ? from : homePath())
  } catch { /* session expired: App.vue sends the user to login */ } finally { busy.value = false }
}
</script>

<style scoped>
.na { max-width:480px; margin:0 auto; padding:24px 16px; }
.na-card h2 { font-size:18px; font-weight:700; margin:0 0 8px; color:#0f172a; }
.na-card p { font-size:14px; line-height:1.6; color:#475569; margin:0 0 16px; overflow-wrap:anywhere; }
</style>
