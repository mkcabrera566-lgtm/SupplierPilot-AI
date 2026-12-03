<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { apiFetch, type AuditProjectItem, type DocumentItem, type SupplierItem } from '../api/client'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

const loading = ref(true)
const suppliers = ref<SupplierItem[]>([])
const projects = ref<AuditProjectItem[]>([])
const documents = ref<DocumentItem[]>([])

const parsedCount = ref(0)

onMounted(async () => {
  loading.value = true
  try {
    const [sups, projs, docs] = await Promise.all([
      apiFetch<SupplierItem[]>('/api/v1/suppliers'),
      apiFetch<AuditProjectItem[]>('/api/v1/projects'),
      apiFetch<DocumentItem[]>('/api/v1/documents'),
    ])
    suppliers.value = sups
    projects.value = projs
    documents.value = docs
    parsedCount.value = docs.filter((d) =>
      ['complete', 'partial'].includes(d.latest_version?.latest_parse_status || ''),
    ).length
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <div class="space-y-6">
    <!-- Welcome Banner -->
    <div class="sp-card p-6 flex flex-wrap items-center justify-between gap-4 bg-gradient-to-r from-white via-white to-blue-50/50">
      <div>
        <div class="text-xs font-semibold uppercase tracking-wider text-blue-700">
          Enterprise Audit Workspace
        </div>
        <h2 class="text-xl font-bold text-slate-900 mt-1 mb-0">
          {{ auth.principal?.tenant_name }}
        </h2>
        <p class="text-sm text-slate-500 mt-1 mb-0">
          当前登录：{{ auth.principal?.display_name }} · 角色
          <span class="font-medium text-slate-700">{{ auth.principal?.role }}</span>
        </p>
      </div>
      <div class="flex items-center gap-2.5">
        <el-button type="primary" @click="router.push('/workbench')">
          进入 PDF 证据检索工作台 →
        </el-button>
        <el-button plain @click="router.push('/projects')">管理审计项目</el-button>
      </div>
    </div>

    <!-- KPI Grid -->
    <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4" v-loading="loading">
      <div class="sp-card p-5">
        <div class="text-xs font-medium text-slate-500">供应商档案 / Suppliers</div>
        <div class="text-3xl font-bold text-slate-900 mt-2 tabular-nums">{{ suppliers.length }}</div>
        <div class="text-xs text-slate-400 mt-1">租户 RLS 隔离主数据</div>
      </div>

      <div class="sp-card p-5">
        <div class="text-xs font-medium text-slate-500">审计项目 / Audit Projects</div>
        <div class="text-3xl font-bold text-blue-700 mt-2 tabular-nums">{{ projects.length }}</div>
        <div class="text-xs text-slate-400 mt-1">已冻结检查清单快照</div>
      </div>

      <div class="sp-card p-5">
        <div class="text-xs font-medium text-slate-500">证据文档 / Evidence Files</div>
        <div class="text-3xl font-bold text-slate-900 mt-2 tabular-nums">{{ documents.length }}</div>
        <div class="text-xs text-slate-400 mt-1">SHA-256 不可变对象存储</div>
      </div>

      <div class="sp-card p-5">
        <div class="text-xs font-medium text-slate-500">已解析可检索 / Indexed</div>
        <div class="text-3xl font-bold text-emerald-600 mt-2 tabular-nums">
          {{ parsedCount }}
          <span class="text-sm font-normal text-slate-400">/ {{ documents.length }}</span>
        </div>
        <div class="text-xs text-slate-400 mt-1">三路混合索引 + pgvector</div>
      </div>
    </div>

    <!-- Recent Projects & Documents -->
    <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <div class="sp-card p-5">
        <div class="flex items-center justify-between mb-4">
          <h3 class="text-sm font-semibold text-slate-900 m-0">最近审计项目</h3>
          <el-button size="small" text type="primary" @click="router.push('/projects')">查看全部</el-button>
        </div>
        <div v-if="projects.length === 0" class="text-xs text-slate-400 py-8 text-center">
          尚未创建审计项目，点击右上角进入“审计项目”新建。
        </div>
        <div v-else class="divide-y divide-slate-100">
          <div
            v-for="p in projects.slice(0, 5)"
            :key="p.id"
            class="py-3 flex items-center justify-between gap-3"
          >
            <div class="min-w-0">
              <div class="text-sm font-medium text-slate-800 truncate">{{ p.title }}</div>
              <div class="text-xs text-slate-500 truncate">{{ p.supplier_name }}</div>
            </div>
            <el-button
              size="small"
              plain
              @click="router.push({ path: '/workbench', query: { projectId: p.id } })"
            >
              打开工作台
            </el-button>
          </div>
        </div>
      </div>

      <div class="sp-card p-5">
        <div class="flex items-center justify-between mb-4">
          <h3 class="text-sm font-semibold text-slate-900 m-0">最近上传证据文档</h3>
          <el-button size="small" text type="primary" @click="router.push('/documents')">查看全部</el-button>
        </div>
        <div v-if="documents.length === 0" class="text-xs text-slate-400 py-8 text-center">
          尚未上传文档，支持 PDF（含扫描件离线 OCR）、Word (.docx)、Excel (.xlsx/.xls)。
        </div>
        <div v-else class="divide-y divide-slate-100">
          <div
            v-for="d in documents.slice(0, 5)"
            :key="d.id"
            class="py-3 flex items-center justify-between gap-3"
          >
            <div class="min-w-0">
              <div class="text-sm font-medium text-slate-800 truncate">{{ d.title }}</div>
              <div class="text-xs text-slate-400 tabular-nums">
                v{{ d.latest_version?.version_number ?? 1 }} ·
                {{ ((d.latest_version?.byte_size || 0) / 1024).toFixed(1) }} KB
              </div>
            </div>
            <span
              class="sp-pill"
              :class="
                d.latest_version?.latest_parse_status === 'complete'
                  ? 'sp-pill-success'
                  : d.latest_version?.latest_parse_status === 'partial'
                    ? 'sp-pill-warning'
                    : 'sp-pill-neutral'
              "
            >
              {{ d.latest_version?.latest_parse_status || d.latest_version?.latest_job_status || 'pending' }}
            </span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
