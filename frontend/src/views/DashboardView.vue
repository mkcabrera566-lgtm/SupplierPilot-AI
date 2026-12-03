<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { apiFetch, type AuditProjectItem, type DocumentItem, type SupplierItem } from '../api/client'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const stats = ref({ suppliers: 0, projects: 0, documents: 0 })

onMounted(async () => {
  try {
    const [sups, projs, docs] = await Promise.all([
      apiFetch<SupplierItem[]>('/api/v1/suppliers'),
      apiFetch<AuditProjectItem[]>('/api/v1/projects'),
      apiFetch<DocumentItem[]>('/api/v1/documents'),
    ])
    stats.value = { suppliers: sups.length, projects: projs.length, documents: docs.length }
  } catch {
    // Handled by empty state
  }
})
</script>

<template>
  <div class="space-y-6">
    <div class="flex items-center justify-between">
      <div>
        <h2 class="text-xl font-semibold m-0">{{ auth.principal?.tenant_name }}</h2>
        <p class="text-sm text-slate-500 mt-1 mb-0">
          {{ auth.principal?.display_name }} ({{ auth.principal?.role }})
        </p>
      </div>
    </div>
    <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
      <el-card shadow="hover">
        <div class="text-sm text-slate-500">Suppliers / 供应商数</div>
        <div class="text-3xl font-bold mt-2 text-slate-800">{{ stats.suppliers }}</div>
      </el-card>
      <el-card shadow="hover">
        <div class="text-sm text-slate-500">Audit Projects / 审计项目</div>
        <div class="text-3xl font-bold mt-2 text-blue-600">{{ stats.projects }}</div>
      </el-card>
      <el-card shadow="hover">
        <div class="text-sm text-slate-500">Evidence Documents / 证据文档</div>
        <div class="text-3xl font-bold mt-2 text-emerald-600">{{ stats.documents }}</div>
      </el-card>
    </div>
  </div>
</template>
