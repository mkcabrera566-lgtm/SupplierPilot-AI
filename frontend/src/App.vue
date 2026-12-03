<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from './stores/auth'

const { t, locale } = useI18n()
const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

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
  <el-container v-else class="min-h-screen">
    <el-aside width="220px" class="bg-slate-900 text-slate-100 flex flex-col">
      <div class="px-5 py-4 border-b border-slate-700">
        <div class="font-bold text-base">{{ auth.runtimeConfig.brand_name }}</div>
        <div class="text-xs text-slate-400 mt-1">{{ t('app.subtitle') }}</div>
      </div>
      <el-menu
        :default-active="route.path"
        router
        background-color="#0f172a"
        text-color="#cbd5e1"
        active-text-color="#38bdf8"
        class="border-none flex-1"
      >
        <el-menu-item index="/">{{ t('nav.dashboard') }}</el-menu-item>
        <el-menu-item index="/suppliers">{{ t('nav.suppliers') }}</el-menu-item>
        <el-menu-item index="/projects">{{ t('nav.projects') }}</el-menu-item>
        <el-menu-item index="/documents">{{ t('nav.documents') }}</el-menu-item>
      </el-menu>
    </el-aside>
    <el-container>
      <el-header class="bg-white border-b border-slate-200 flex items-center justify-between px-6">
        <div class="text-sm text-slate-600">
          {{ auth.principal?.tenant_name }} · {{ auth.principal?.email }}
        </div>
        <div class="flex items-center gap-3">
          <el-button size="small" @click="toggleLocale">{{ t('app.langSwitch') }}</el-button>
          <el-button size="small" type="danger" plain @click="onLogout">{{ t('app.logout') }}</el-button>
        </div>
      </el-header>
      <el-main class="p-6">
        <router-view />
      </el-main>
    </el-container>
  </el-container>
</template>
