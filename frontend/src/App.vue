<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from './stores/auth'

const { t, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const isFullBleed = computed(() => Boolean(route.meta.fullBleed))
const pageTitle = computed(() => {
  const key = typeof route.meta.titleKey === 'string' ? route.meta.titleKey : 'nav.dashboard'
  return t(key)
})

const navGroups = computed(() => [
  {
    label: t('nav.sectionCore'),
    items: [
      { path: '/', label: t('nav.dashboard'), icon: 'grid' },
      { path: '/workbench', label: t('nav.workbench'), icon: 'search' },
      { path: '/runs', label: t('nav.runs'), icon: 'play', badge: 'M3' },
      { path: '/approvals', label: t('nav.approvals'), icon: 'shield', badge: 'HITL' },
    ],
  },
  {
    label: t('nav.sectionAssets'),
    items: [
      { path: '/projects', label: t('nav.projects'), icon: 'folder' },
      { path: '/suppliers', label: t('nav.suppliers'), icon: 'building' },
      { path: '/documents', label: t('nav.documents'), icon: 'file' },
    ],
  },
])

function toggleLocale() {
  locale.value = locale.value === 'zh-CN' ? 'en-US' : 'zh-CN'
}

async function onLogout() {
  await auth.logout()
  await router.push({ name: 'login' })
}
</script>

<template>
  <router-view v-if="route.name === 'login'" />

  <div v-else class="min-h-screen flex bg-slate-50 text-slate-900">
    <!-- Deep Obsidian Enterprise Sidebar -->
    <aside class="w-60 shrink-0 bg-[#0b1120] text-slate-200 flex flex-col border-r border-slate-800/80 select-none">
      <!-- Brand Header -->
      <div class="h-14 px-4 flex items-center gap-2.5 border-b border-slate-800/80">
        <div class="w-8 h-8 rounded-lg bg-gradient-to-br from-blue-500 to-indigo-700 flex items-center justify-center shadow-sm shrink-0">
          <svg class="w-4 h-4 text-white" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M12 2L4 6v6c0 5.5 3.4 9.7 8 11 4.6-1.3 8-5.5 8-11V6l-8-4z" />
            <path d="M9 12l2 2 4-4" />
          </svg>
        </div>
        <div class="min-w-0">
          <div class="font-semibold text-sm tracking-tight text-white truncate">
            {{ auth.runtimeConfig.brand_name }}
          </div>
          <div class="text-[11px] text-slate-400 truncate">{{ t('app.subtitle') }}</div>
        </div>
      </div>

      <!-- Navigation Groups -->
      <nav class="flex-1 px-3 py-4 space-y-5 overflow-y-auto">
        <div v-for="group in navGroups" :key="group.label">
          <div class="px-2.5 mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
            {{ group.label }}
          </div>
          <div class="space-y-1">
            <router-link
              v-for="item in group.items"
              :key="item.path"
              :to="item.path"
              class="flex items-center justify-between px-2.5 py-2 rounded-lg text-[13px] font-medium no-underline transition-colors"
              :class="
                route.path === item.path
                  ? 'bg-blue-600/20 text-blue-300 ring-1 ring-blue-500/30'
                  : 'text-slate-300 hover:bg-slate-800/70 hover:text-white'
              "
            >
              <span class="flex items-center gap-2.5">
                <span
                  class="w-1.5 h-1.5 rounded-full"
                  :class="route.path === item.path ? 'bg-blue-400' : 'bg-slate-600'"
                ></span>
                <span>{{ item.label }}</span>
              </span>
              <span
                v-if="item.badge"
                class="px-1.5 py-0.5 text-[10px] font-semibold rounded bg-blue-600/30 text-blue-200"
              >
                {{ item.badge }}
              </span>
            </router-link>
          </div>
        </div>
      </nav>

      <!-- Tenant & Principal Footer Card -->
      <div class="p-3 border-t border-slate-800/80 bg-slate-950/40">
        <div class="px-2.5 py-2 rounded-lg bg-slate-900/90 border border-slate-800">
          <div class="text-xs font-medium text-white truncate">
            {{ auth.principal?.display_name || auth.principal?.email }}
          </div>
          <div class="text-[11px] text-slate-400 truncate mt-0.5">
            {{ auth.principal?.tenant_name }}
          </div>
          <div class="mt-2 flex items-center justify-between">
            <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/30">
              {{ auth.principal?.role }}
            </span>
            <span class="text-[10px] text-slate-500 font-mono">RLS ON</span>
          </div>
        </div>
      </div>
    </aside>

    <!-- Main Workspace Area -->
    <div class="flex-1 min-w-0 flex flex-col">
      <!-- Slim Top Header Bar -->
      <header class="h-14 shrink-0 bg-white border-b border-slate-200 px-6 flex items-center justify-between">
        <div class="flex items-center gap-3">
          <h1 class="text-[15px] font-semibold text-slate-900 m-0">{{ pageTitle }}</h1>
          <span class="text-xs text-slate-400 hidden sm:inline">
            / {{ auth.principal?.tenant_name }}
          </span>
        </div>
        <div class="flex items-center gap-2.5">
          <router-link v-if="route.path !== '/workbench'" to="/workbench" class="no-underline">
            <el-button size="small" type="primary" plain>{{ t('app.openWorkbench') }}</el-button>
          </router-link>
          <el-button size="small" @click="toggleLocale">{{ t('app.langSwitch') }}</el-button>
          <el-button size="small" plain @click="onLogout">{{ t('app.logout') }}</el-button>
        </div>
      </header>

      <!-- Content Surface -->
      <main :class="isFullBleed ? 'flex-1 min-h-0' : 'flex-1 p-6 max-w-[1440px] w-full mx-auto'">
        <router-view />
      </main>
    </div>
  </div>
</template>
