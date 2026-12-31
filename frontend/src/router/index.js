import { createRouter, createWebHistory } from 'vue-router'
import { isLoggedIn } from '@/api/frappe'
import { loadAccess, can, homePath } from '@/utils/access'

// ── Eager (statically bundled) — reachable even when the network drops ──
import LoginPage       from '@/pages/login/LoginPage.vue'
import CreateRollsPage from '@/pages/create-rolls/CreateRollsPage.vue'
import RollsPage       from '@/pages/rolls/RollsPage.vue'

// Decided by role in the guard below, see homePath()
const HOME = '/roll-app/home'
const GSTIN = ['gstin_send', 'gstin_receive']

const routes = [
  { path: '/',         redirect: HOME },
  { path: '/roll-app', redirect: HOME },

  { path: '/roll-app/login', component: LoginPage },

  // Redirected to the user's first page by the guard
  { path: HOME, component: LoginPage },
  { path: '/roll-app/no-access', component: () => import('@/pages/no-access/NoAccessPage.vue') },

  // Side-menu pages. meta.needs: the feature (utils/access.js) that opens it
  { path: '/roll-app/my-pick-orders', component: () => import('@/pages/my-pick-orders/MyPickOrdersPage.vue'), meta: { needs: 'floor' } },
  { path: '/roll-app/create-rolls',   component: CreateRollsPage, meta: { needs: 'floor' } },
  { path: '/roll-app/rolls',          component: RollsPage, meta: { needs: 'floor' } },

  { path: '/roll-app/qi-finish-rolls', component: () => import('@/pages/qi-finish-rolls/QIFinishRollsPage.vue'), meta: { needs: 'floor' } },
  { path: '/roll-app/qi-cc-finish-rolls', component: () => import('@/pages/qi-cc-finish-rolls/QICCFinishRollsPage.vue'), meta: { needs: 'floor' } },
  { path: '/roll-app/create-pick-order', component: () => import('@/pages/create-pick-order/CreatePickOrderPage.vue'), meta: { needs: 'floor' } },
  { path: '/roll-app/stock',          component: () => import('@/pages/stock/StockPage.vue'), meta: { needs: 'floor' } },
  { path: '/roll-app/verify-rolls',   component: () => import('@/pages/verify-rolls/VerifyRollsPage.vue'), meta: { needs: 'floor' } },
  { path: '/roll-app/outward-request', component: () => import('@/pages/outward-request/OutwardRequestPage.vue'), meta: { needs: 'floor' } },

  // Sale between our own GSTINs: ?invoice=… opens one invoice
  { path: '/roll-app/gstin-transfer', component: () => import('@/pages/gstin-transfer/GstinTransferPage.vue'), meta: { needs: GSTIN } },
  { path: '/roll-app/gstin-sell',     component: () => import('@/pages/gstin-transfer/GstinSellPage.vue'), meta: { needs: 'gstin_send' } },
  { path: '/roll-app/customer-sell',  component: () => import('@/pages/gstin-transfer/CustomerSellPage.vue'), meta: { needs: 'customer_sell' } },
  { path: '/roll-app/customer-orders',    component: () => import('@/pages/customer-orders/CustomerOrdersPage.vue'), meta: { needs: 'customer_sell' } },
  { path: '/roll-app/customer-order-new', component: () => import('@/pages/customer-orders/CustomerOrderNewPage.vue'), meta: { needs: 'customer_sell' } },
  { path: '/roll-app/roll-stock',     component: () => import('@/pages/roll-stock/RollStockPage.vue'), meta: { needs: [...GSTIN, 'customer_sell'] } },
  { path: '/roll-app/roll-count',     component: () => import('@/pages/roll-stock/RollCountPage.vue'), meta: { needs: 'gstin_receive' } },

  // Opened from a row on My Pick Orders (not in the menu itself)
  { path: '/roll-app/roll-wise-pick-order-execution', component: () => import('@/pages/roll-wise-pick-order-execution/RollWisePickOrderExecutionPage.vue'), meta: { needs: 'floor' } },

  // Anything else (old bookmarks, typos) → landing page
  { path: '/roll-app/:pathMatch(.*)*', redirect: HOME },
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

router.beforeEach(async (to) => {
  const loggedIn = isLoggedIn()
  const login = { path: '/roll-app/login', query: { redirect: to.fullPath } }
  if (to.path === '/roll-app/login') return loggedIn ? { path: HOME } : true
  if (!loggedIn) return login
  try {
    await loadAccess()
  } catch {
    return login   // session expired
  }
  if (to.path === HOME) return { path: homePath(), replace: true }
  if (!can(to.meta.needs)) return { path: '/roll-app/no-access', query: { from: to.fullPath }, replace: true }
  return true
})

export default router
