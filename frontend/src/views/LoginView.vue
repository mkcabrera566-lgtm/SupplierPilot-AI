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

const pillars = [
  {
    title: '多租户数据隔离',
    desc: '企业数据独立隔离存储，按项目与岗位角色精细管控访问权限',
    tone: 'text-blue-300',
  },
  {
    title: '证照与文档智能解析',
    desc: '支持 PDF 扫描件、Word 与 Excel 自动提取并建立结构化索引',
    tone: 'text-emerald-300',
  },
  {
    title: '证据原文一键定位',
    desc: '点击任意审计结论即可在右侧原件中精准高亮对应段落与页码',
    tone: 'text-sky-300',
  },
  {
    title: '独立复核与不可变签批',
    desc: '发起人与审批人职责分离，完整留存人工复核、覆写与签发记录',
    tone: 'text-amber-300',
  },
]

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
  <div class="min-h-screen grid grid-cols-1 lg:grid-cols-12 bg-[var(--sp-canvas)]">
    <!-- Left Enterprise Trust Panel -->
    <div
      class="hidden lg:flex lg:col-span-6 bg-[#101A2E] text-slate-100 p-12 flex-col justify-between relative overflow-hidden"
    >
      <div
        class="absolute inset-0 pointer-events-none bg-[radial-gradient(circle_at_20%_18%,rgba(36,84,214,0.34),transparent_55%),radial-gradient(circle_at_85%_82%,rgba(8,122,93,0.2),transparent_48%)]"
      ></div>

      <div class="relative z-10 flex items-center gap-3">
        <div
          class="w-9 h-9 rounded-xl bg-[var(--sp-brand)] flex items-center justify-center shadow-sm"
        >
          <svg
            class="w-5 h-5 text-white"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.2"
          >
            <path d="M12 2L4 6v6c0 5.5 3.4 9.7 8 11 4.6-1.3 8-5.5 8-11V6l-8-4z" />
            <path d="M9 12l2 2 4-4" />
          </svg>
        </div>
        <div>
          <div class="text-base font-semibold tracking-tight text-white">
            {{ auth.runtimeConfig.brand_name }}
          </div>
          <div class="text-[11px] text-slate-400">企业供应商合规审计工作台</div>
        </div>
      </div>

      <div class="relative z-10 max-w-lg space-y-6">
        <h2 class="text-[28px] font-bold leading-[1.3] tracking-tight text-white m-0">
          可验证、可追溯的企业多场景文档合规审查平台
        </h2>
        <p class="text-sm text-slate-300 leading-relaxed m-0">
          覆盖供应商资质准入、采购合同法务风控、招投标防废标与 EHS 安全审查。每一条 AI 结论均锚定原始文件版本与页码坐标，结合独立复核与全链路留痕，让合规审核既快又经得起复查。
        </p>

        <div class="grid grid-cols-2 gap-3 pt-1">
          <div
            v-for="item in pillars"
            :key="item.title"
            class="p-4 rounded-xl bg-white/[0.04] border border-white/[0.09] backdrop-blur-xs"
          >
            <div class="text-[13px] font-semibold" :class="item.tone">{{ item.title }}</div>
            <div class="text-xs text-slate-300/85 mt-1.5 leading-relaxed">{{ item.desc }}</div>
          </div>
        </div>
      </div>

      <div class="relative z-10 flex items-center justify-between text-xs text-slate-400/80">
        <span>SupplierPilot AI · 供应商合规与证据审计系统</span>
        <span>支持云端及企业私有化部署</span>
      </div>
    </div>

    <!-- Right Sign-In Form -->
    <div class="lg:col-span-6 flex items-center justify-center p-6 sm:p-12">
      <div class="w-full max-w-[420px]">
        <!-- Mobile Brand Header -->
        <div class="flex lg:hidden items-center gap-2.5 mb-6 justify-center">
          <div
            class="w-8 h-8 rounded-lg bg-[var(--sp-brand)] flex items-center justify-center shadow-xs"
          >
            <svg
              class="w-4 h-4 text-white"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.2"
            >
              <path d="M12 2L4 6v6c0 5.5 3.4 9.7 8 11 4.6-1.3 8-5.5 8-11V6l-8-4z" />
              <path d="M9 12l2 2 4-4" />
            </svg>
          </div>
          <span class="text-base font-semibold text-[var(--sp-ink)]">
            {{ auth.runtimeConfig.brand_name }}
          </span>
        </div>

        <div class="sp-card p-8 shadow-sm">
          <div class="mb-6">
            <h1 class="text-xl font-bold text-[var(--sp-ink)] m-0 tracking-tight">
              {{ t('login.heading') }}
            </h1>
            <p class="text-[13px] text-[var(--sp-ink-muted)] mt-1.5 mb-0">
              {{ t('login.subheading') }}
            </p>
          </div>

          <el-alert v-if="errorMessage" :title="errorMessage" type="error" show-icon class="mb-4" />

          <el-form label-position="top" @submit.prevent="onSubmit">
            <el-form-item :label="t('login.email')">
              <el-input
                v-model="email"
                size="large"
                type="email"
                autocomplete="username"
                placeholder="name@company.com"
              />
            </el-form-item>
            <el-form-item :label="t('login.password')">
              <el-input
                v-model="password"
                size="large"
                type="password"
                show-password
                autocomplete="current-password"
                placeholder="请输入登录密码"
              />
            </el-form-item>
            <el-button
              type="primary"
              size="large"
              native-type="submit"
              :loading="loading"
              :disabled="!email.trim() || !password"
              class="w-full mt-2"
            >
              {{ t('login.submit') }}
            </el-button>
          </el-form>
        </div>
      </div>
    </div>
  </div>
</template>
