<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { apiFetch, type ApprovalQueueItem } from './api/client'
import { useAuthStore } from './stores/auth'

const { t, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const userCollapsed = ref(false)
const pendingApprovalCount = ref<number | null>(null)

const isFullBleed = computed(() => Boolean(route.meta.fullBleed))
const isCollapsed = computed(() => isFullBleed.value || userCollapsed.value)

const pageTitle = computed(() => {
  const key = typeof route.meta.titleKey === 'string' ? route.meta.titleKey : 'nav.dashboard'
  return t(key)
})

const roleLabel = computed(() => {
  const r = auth.principal?.role || ''
  const key = `roles.${r}`
  return t(key) !== key ? t(key) : r
})

const userInitial = computed(() => {
  const name = auth.principal?.display_name || auth.principal?.email || 'U'
  return name.trim().charAt(0).toUpperCase()
})

const canViewApprovals = computed(() =>
  ['reviewer', 'audit_manager', 'tenant_admin'].includes(auth.principal?.role || ''),
)

const canViewGovernance = computed(() =>
  ['audit_manager', 'tenant_admin'].includes(auth.principal?.role || ''),
)

const navGroups = computed(() => {
  const groups: Array<{
    label: string
    items: Array<{ path: string; label: string; icon: string; count?: number | null }>
  }> = [
    {
      label: t('nav.sectionCore'),
      items: [
        { path: '/', label: t('nav.dashboard'), icon: 'dashboard' },
        { path: '/runs', label: t('nav.runs'), icon: 'runs' },
        {
          path: '/approvals',
          label: t('nav.approvals'),
          icon: 'approvals',
          count:
            pendingApprovalCount.value && pendingApprovalCount.value > 0
              ? pendingApprovalCount.value
              : null,
        },
        { path: '/workbench', label: t('nav.workbench'), icon: 'workbench' },
      ],
    },
    {
      label: t('nav.sectionAssets'),
      items: [
        { path: '/templates', label: t('nav.templates'), icon: 'templates' },
        { path: '/assets', label: t('nav.assets'), icon: 'projects' },
      ],
    },
  ]
  if (canViewGovernance.value) {
    groups.push({
      label: t('nav.sectionGovernance'),
      items: [{ path: '/governance', label: t('nav.governance'), icon: 'governance' }],
    })
  }
  return groups
})

async function refreshPendingCount() {
  if (!auth.principal || !canViewApprovals.value) {
    pendingApprovalCount.value = null
    return
  }
  try {
    const items = await apiFetch<ApprovalQueueItem[]>('/api/v1/approvals?status=pending')
    pendingApprovalCount.value = items.length
  } catch {
    pendingApprovalCount.value = null
  }
}

function toggleLocale() {
  locale.value = locale.value === 'zh-CN' ? 'en-US' : 'zh-CN'
}

async function onUserMenuCommand(cmd: string) {
  if (cmd === 'lang') {
    toggleLocale()
  } else if (cmd === 'logout') {
    await auth.logout()
    await router.push({ name: 'login' })
  }
}

watch(
  () => [auth.principal?.user_id, route.path],
  () => {
    void refreshPendingCount()
  },
)

onMounted(() => {
  void refreshPendingCount()
})
</script>

<template>
  <router-view v-if="route.name === 'login'" />

  <div v-else class="min-h-screen flex bg-[var(--sp-bg)] text-[var(--sp-ink)]">
    <!-- Refined Light Enterprise Sidebar (216px default, 56px collapsed/split-screen rail) -->
    <aside
      class="shrink-0 bg-white border-r border-[var(--sp-border)] flex flex-col select-none transition-[width] duration-150"
      :style="{ width: isCollapsed ? '58px' : '218px' }"
    >
      <!-- Brand Header -->
      <div
        class="h-14 flex items-center border-b border-[var(--sp-border)] shrink-0"
        :class="isCollapsed ? 'justify-center px-2' : 'justify-between px-3.5'"
      >
        <router-link to="/" class="flex items-center gap-2.5 no-underline min-w-0">
          <div
            class="w-8 h-8 rounded-lg bg-[var(--sp-brand)] flex items-center justify-center shadow-xs shrink-0"
          >
            <svg class="w-4 h-4 text-white" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <path d="M12 2L4 6v6c0 5.5 3.4 9.7 8 11 4.6-1.3 8-5.5 8-11V6l-8-4z" />
              <path d="M9 12l2 2 4-4" />
            </svg>
          </div>
          <div v-if="!isCollapsed" class="min-w-0">
            <div class="font-semibold text-[14px] tracking-tight text-[var(--sp-ink)] truncate">
              {{ auth.runtimeConfig.brand_name }}
            </div>
          </div>
        </router-link>

        <button
          v-if="!isCollapsed && !isFullBleed"
          type="button"
          class="w-7 h-7 rounded-md border-0 bg-transparent hover:bg-slate-100 text-slate-400 hover:text-slate-700 flex items-center justify-center cursor-pointer transition-colors"
          :title="t('app.collapseSidebar')"
          @click="userCollapsed = true"
        >
          <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M15 18l-6-6 6-6" />
          </svg>
        </button>
      </div>

      <!-- Tenant Workspace Pill -->
      <div v-if="!isCollapsed" class="px-3 pt-3 pb-1">
        <div class="px-2.5 py-2 rounded-lg bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] flex items-center gap-2">
          <span class="w-2 h-2 rounded-full bg-[var(--sp-success)] shrink-0"></span>
          <span class="text-xs font-medium text-[var(--sp-ink)] truncate">
            {{ auth.principal?.tenant_name || 'Workspace' }}
          </span>
        </div>
      </div>

      <!-- Navigation Groups -->
      <nav class="flex-1 px-2.5 py-3 space-y-5 overflow-y-auto">
        <div v-for="group in navGroups" :key="group.label">
          <div
            v-if="!isCollapsed"
            class="px-2.5 mb-1.5 text-[11px] font-semibold tracking-wide text-[var(--sp-ink-subtle)]"
          >
            {{ group.label }}
          </div>
          <div class="space-y-0.5">
            <router-link
              v-for="item in group.items"
              :key="item.path"
              :to="item.path"
              :title="isCollapsed ? item.label : undefined"
              class="relative flex items-center rounded-lg text-[13px] font-medium no-underline transition-colors"
              :class="[
                isCollapsed ? 'justify-center h-9 w-9 mx-auto' : 'justify-between px-2.5 py-2',
                route.path === item.path
                  ? 'bg-[var(--sp-brand-soft)] text-[var(--sp-brand)]'
                  : 'text-[var(--sp-ink-muted)] hover:bg-[var(--sp-surface-hover)] hover:text-[var(--sp-ink)]',
              ]"
            >
              <span class="flex items-center gap-2.5 min-w-0">
                <!-- Minimal crisp line icons -->
                <svg v-if="item.icon === 'dashboard'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <rect x="3" y="3" width="7" height="7" rx="1.5" />
                  <rect x="14" y="3" width="7" height="7" rx="1.5" />
                  <rect x="3" y="14" width="7" height="7" rx="1.5" />
                  <rect x="14" y="14" width="7" height="7" rx="1.5" />
                </svg>
                <svg v-else-if="item.icon === 'runs'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M22 12h-4l-3 9L9 3l-3 9H2" />
                </svg>
                <svg v-else-if="item.icon === 'approvals'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M9 11l3 3L22 4" />
                  <path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11" />
                </svg>
                <svg v-else-if="item.icon === 'workbench'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <circle cx="11" cy="11" r="7" />
                  <path d="M21 21l-4.35-4.35" />
                </svg>
                <svg v-else-if="item.icon === 'projects'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" />
                </svg>
                <svg v-else-if="item.icon === 'suppliers'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M3 21h18" />
                  <path d="M5 21V7l8-4v18" />
                  <path d="M19 21V11l-6-4" />
                </svg>
                <svg v-else-if="item.icon === 'templates'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
                  <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
                  <path d="M8 7h8M8 11h6" />
                </svg>
                <svg v-else-if="item.icon === 'governance'" class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M12 2L4 5v6c0 5.5 3.4 9.7 8 11 4.6-1.3 8-5.5 8-11V5l-8-3z" />
                  <path d="M12 8v4l2.5 2.5" />
                </svg>
                <svg v-else class="w-4 h-4 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                  <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                  <path d="M14 2v6h6" />
                </svg>

                <span v-if="!isCollapsed" class="truncate">{{ item.label }}</span>
              </span>

              <!-- Meaningful pending approval badge -->
              <span
                v-if="item.count && !isCollapsed"
                class="px-1.5 py-0.5 min-w-[20px] text-center text-[11px] font-semibold tabular-nums rounded-full bg-amber-100 text-amber-800 border border-amber-200"
              >
                {{ item.count }}
              </span>
              <span
                v-else-if="item.count && isCollapsed"
                class="absolute top-1.5 right-1.5 w-2 h-2 rounded-full bg-amber-500"
              ></span>
            </router-link>
          </div>
        </div>
      </nav>

      <!-- Bottom Expand Toggle (when manually collapsed) -->
      <div v-if="isCollapsed && !isFullBleed" class="p-2 border-t border-[var(--sp-border)] flex justify-center">
        <button
          type="button"
          class="w-8 h-8 rounded-md border-0 bg-transparent hover:bg-slate-100 text-slate-400 hover:text-slate-700 flex items-center justify-center cursor-pointer"
          :title="t('app.expandSidebar')"
          @click="userCollapsed = false"
        >
          <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M9 18l6-6-6-6" />
          </svg>
        </button>
      </div>
    </aside>

    <!-- Main Content Column -->
    <div class="flex-1 min-w-0 flex flex-col">
      <!-- Slim 56px Top Header Bar -->
      <header class="h-14 shrink-0 bg-white border-b border-[var(--sp-border)] px-5 flex items-center justify-between gap-4">
        <div class="flex items-center gap-2 min-w-0">
          <span class="text-xs text-[var(--sp-ink-subtle)] hidden sm:inline truncate">
            {{ auth.principal?.tenant_name }}
          </span>
          <span class="text-xs text-slate-300 hidden sm:inline">/</span>
          <h1 class="text-[15px] font-semibold text-[var(--sp-ink)] m-0 truncate">{{ pageTitle }}</h1>
        </div>

        <div class="flex items-center gap-3 shrink-0">
          <el-button
            v-if="route.path !== '/' && route.path !== '/approvals'"
            size="small"
            type="primary"
            @click="router.push('/')"
          >
            + {{ t('app.startAudit') }}
          </el-button>

          <!-- Compact Avatar Menu (Language + Sign Out tucked neatly inside) -->
          <el-dropdown trigger="click" @command="onUserMenuCommand">
            <button
              type="button"
              class="flex items-center gap-2.5 pl-1.5 pr-2.5 py-1 rounded-full bg-[var(--sp-surface-subtle)] hover:bg-[var(--sp-surface-hover)] border border-[var(--sp-border)] cursor-pointer transition-colors"
            >
              <span
                class="w-6 h-6 rounded-full bg-[var(--sp-brand)] text-white text-xs font-semibold flex items-center justify-center"
              >
                {{ userInitial }}
              </span>
              <span class="text-left hidden sm:block leading-tight">
                <span class="block text-xs font-medium text-[var(--sp-ink)] max-w-[120px] truncate">
                  {{ auth.principal?.display_name || auth.principal?.email }}
                </span>
                <span class="block text-[10px] text-[var(--sp-ink-subtle)]">
                  {{ roleLabel }}
                </span>
              </span>
              <svg class="w-3.5 h-3.5 text-slate-400" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <path d="M6 9l6 6 6-6" />
              </svg>
            </button>
            <template #dropdown>
              <el-dropdown-menu>
                <div class="px-3 py-2 border-b border-slate-100">
                  <div class="text-xs font-medium text-[var(--sp-ink)]">{{ auth.principal?.email }}</div>
                  <div class="text-[11px] text-[var(--sp-ink-subtle)] mt-0.5">{{ roleLabel }}</div>
                </div>
                <el-dropdown-item command="lang">{{ t('app.langSwitch') }}</el-dropdown-item>
                <el-dropdown-item command="logout" divided>
                  <span class="text-rose-600">{{ t('app.logout') }}</span>
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>
        </div>
      </header>

      <!-- Workspace Canvas -->
      <main :class="isFullBleed ? 'flex-1 min-h-0 flex flex-col' : 'flex-1 p-6 max-w-[1440px] w-full mx-auto'">
        <router-view />
      </main>
    </div>
  </div>
</template>
