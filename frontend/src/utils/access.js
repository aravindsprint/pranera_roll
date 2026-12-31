// Which parts of the app this user may open (server: pranera_roll/access.py).
// Only decides what is shown; the server checks the role again on every call.
import { reactive } from 'vue'
import { call, isSessionExpiredError } from '@/api/frappe'

const KEY = 'ROLL_ACCESS'
const FEATURES = ['floor', 'gstin_send', 'gstin_receive', 'customer_sell']

export const access = reactive({ floor: false, gstin_send: false, gstin_receive: false, customer_sell: false, error: '' })
let loading = null

const currentUser = () => window.__FRAPPE_SESSION__?.user || ''

function apply(a) {
  for (const f of FEATURES) access[f] = !!a?.[f]
  access.error = ''
}
function cached() {
  try {
    const a = JSON.parse(localStorage.getItem(KEY) || 'null')
    return a && a.user === currentUser() ? a : null   // never another user's
  } catch { return null }
}

async function fetchAccess() {
  const saved = cached()
  const request = call('pranera_roll.access.get_access').then(r => {
    try { localStorage.setItem(KEY, JSON.stringify(r.message)) } catch { /* private mode */ }
    return r.message
  })
  // Offline or a slow line: go on with what this user had last time
  const wait = saved ? new Promise(res => setTimeout(() => res(saved), 4000)) : new Promise(() => {})
  try {
    apply(await Promise.race([request, wait]))
    request.then(apply).catch(() => {})
  } catch (e) {
    if (isSessionExpiredError(e)) throw e
    if (saved) apply(saved)
    else { apply(null); access.error = e.message || 'Could not check your access'; loading = null }
  }
}

// Once per page load; after an error the next navigation tries again
export function loadAccess() {
  if (!loading) loading = fetchAccess().catch(e => { loading = null; throw e })
  return loading
}
export function reloadAccess() { loading = null; return loadAccess() }
export function clearAccess() {
  loading = null
  apply(null)
  try { localStorage.removeItem(KEY) } catch { /* ignore */ }
}

// needs: one feature, or a list of which any one is enough
export const can = needs => !needs || [].concat(needs).some(f => access[f])
export const homePath = () => access.floor ? '/roll-app/my-pick-orders'
  : can(['gstin_send', 'gstin_receive']) ? '/roll-app/gstin-transfer'
  : access.customer_sell ? '/roll-app/customer-sell' : '/roll-app/no-access'
