import { createRouter, createWebHistory } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', name: 'login', component: () => import('../views/LoginView.vue') },
    {
      path: '/',
      name: 'dashboard',
      component: () => import('../views/DashboardView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.dashboard' },
    },
    {
      path: '/workbench',
      name: 'workbench',
      component: () => import('../views/WorkbenchView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.workbench', fullBleed: true },
    },
    {
      path: '/runs',
      name: 'runs',
      component: () => import('../views/AuditRunsView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.runs' },
    },
    {
      path: '/approvals',
      name: 'approvals',
      component: () => import('../views/ApprovalsView.vue'),
      meta: {
        requiresAuth: true,
        titleKey: 'nav.approvals',
        fullBleed: true,
        allowedRoles: ['reviewer', 'audit_manager', 'tenant_admin'],
      },
    },
    {
      path: '/templates',
      name: 'templates',
      component: () => import('../views/TemplatesView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.templates' },
    },
    {
      path: '/assets',
      name: 'assets',
      component: () => import('../views/AssetsHubView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.assets' },
    },
    {
      path: '/suppliers',
      name: 'suppliers',
      component: () => import('../views/SuppliersView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.suppliers' },
    },
    {
      path: '/projects',
      name: 'projects',
      component: () => import('../views/ProjectsView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.projects' },
    },
    {
      path: '/documents',
      name: 'documents',
      component: () => import('../views/DocumentsView.vue'),
      meta: { requiresAuth: true, titleKey: 'nav.documents' },
    },
    {
      path: '/governance',
      name: 'governance',
      component: () => import('../views/GovernanceView.vue'),
      meta: {
        requiresAuth: true,
        titleKey: 'nav.governance',
        allowedRoles: ['audit_manager', 'tenant_admin'],
      },
    },
  ],
})

router.beforeEach(async (to) => {
  const auth = useAuthStore()
  if (!auth.initialized) {
    await auth.hydrateSession()
  }
  if (to.meta.requiresAuth && !auth.principal) {
    return { name: 'login' }
  }
  if (to.name === 'login' && auth.principal) {
    return { name: 'dashboard' }
  }
  const allowed = to.meta.allowedRoles as string[] | undefined
  if (allowed && auth.principal && !allowed.includes(auth.principal.role)) {
    return { name: 'dashboard' }
  }
  return true
})

export default router
