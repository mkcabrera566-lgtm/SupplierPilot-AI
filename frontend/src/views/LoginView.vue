<script setup lang="ts">
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const { t } = useI18n()
const router = useRouter()
const auth = useAuthStore()

const email = ref('')
const password = ref('')
const loading = ref(false)
const errorMessage = ref('')

async function onSubmit() {
  errorMessage.value = ''
  loading.value = true
  try {
    await auth.login(email.value, password.value)
    await router.push({ name: 'dashboard' })
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : t('login.failed')
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="min-h-screen grid grid-cols-1 lg:grid-cols-12 bg-slate-50">
    <!-- Left Enterprise Trust Panel -->
    <div class="hidden lg:flex lg:col-span-6 bg-[#0b1120] text-slate-100 p-12 flex-col justify-between relative overflow-hidden">
      <div class="absolute inset-0 bg-[radial-gradient(circle_at_25%_20%,rgba(29,78,216,0.28),transparent_55%),radial-gradient(circle_at_80%_85%,rgba(5,150,105,0.18),transparent_50%)]"></div>

      <div class="relative z-10 flex items-center gap-3">
        <div class="w-9 h-9 rounded-xl bg-gradient-to-br from-blue-500 to-indigo-700 flex items-center justify-center shadow">
          <svg class="w-5 h-5 text-white" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M12 2L4 6v6c0 5.5 3.4 9.7 8 11 4.6-1.3 8-5.5 8-11V6l-8-4z" />
            <path d="M9 12l2 2 4-4" />
          </svg>
        </div>
        <span class="text-lg font-semibold tracking-tight">{{ auth.runtimeConfig.brand_name }}</span>
      </div>

      <div class="relative z-10 max-w-lg space-y-6">
        <h2 class="text-3xl font-bold leading-tight text-white m-0">
          可验证、可追溯、可私有化部署的企业供应商审计智能平台
        </h2>
        <p class="text-sm text-slate-300 leading-relaxed m-0">
          拒绝“黑盒聊天式 AI”。从文档沙箱解析、离线 RapidOCR 到三路混合检索与 PDF 原文坐标高亮，每一条审计证据都锚定在不可变源文件版本上。
        </p>

        <div class="grid grid-cols-2 gap-3 pt-2">
          <div class="p-3.5 rounded-xl bg-slate-900/75 border border-slate-800">
            <div class="text-xs font-semibold text-blue-300">PG16 FORCE RLS</div>
            <div class="text-xs text-slate-400 mt-1">三角色最小权限 + 多租户硬隔离</div>
          </div>
          <div class="p-3.5 rounded-xl bg-slate-900/75 border border-slate-800">
            <div class="text-xs font-semibold text-emerald-300">离线 RapidOCR</div>
            <div class="text-xs text-slate-400 mt-1">零 AGPL · SHA-256 模型校验</div>
          </div>
          <div class="p-3.5 rounded-xl bg-slate-900/75 border border-slate-800">
            <div class="text-xs font-semibold text-amber-300">三路混合检索</div>
            <div class="text-xs text-slate-400 mt-1">精确编号 + 中英词法 + 隔离向量</div>
          </div>
          <div class="p-3.5 rounded-xl bg-slate-900/75 border border-slate-800">
            <div class="text-xs font-semibold text-sky-300">原文坐标定位</div>
            <div class="text-xs text-slate-400 mt-1">同源 PDF.js PageViewport 精确叠加</div>
          </div>
        </div>
      </div>

      <div class="relative z-10 text-xs text-slate-500">
        Unified Codebase · Local Dev / Cloud SaaS / Air-Gapped Private Deployment
      </div>
    </div>

    <!-- Right Sign-In Form -->
    <div class="lg:col-span-6 flex items-center justify-center p-6 sm:p-12">
      <div class="w-full max-w-md sp-card p-8">
        <div class="mb-6">
          <h1 class="text-xl font-bold text-slate-900 m-0">{{ t('login.heading') }}</h1>
          <p class="text-xs text-slate-500 mt-1.5 mb-0">{{ t('login.subheading') }}</p>
        </div>

        <el-alert v-if="errorMessage" :title="errorMessage" type="error" show-icon class="mb-4" />

        <el-form label-position="top" @submit.prevent="onSubmit">
          <el-form-item :label="t('login.email')">
            <el-input
              v-model="email"
              size="large"
              type="email"
              autocomplete="username"
              placeholder="admin@demo.local"
            />
          </el-form-item>
          <el-form-item :label="t('login.password')">
            <el-input
              v-model="password"
              size="large"
              type="password"
              show-password
              autocomplete="current-password"
            />
          </el-form-item>
          <el-button
            type="primary"
            size="large"
            native-type="submit"
            :loading="loading"
            class="w-full mt-2"
          >
            {{ t('login.submit') }}
          </el-button>
        </el-form>
      </div>
    </div>
  </div>
</template>
