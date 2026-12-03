<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, ref } from 'vue'
import { apiFetch, type AuditProjectItem, type SupplierItem } from '../api/client'

const projects = ref<AuditProjectItem[]>([])
const suppliers = ref<SupplierItem[]>([])
const loading = ref(false)
const dialogOpen = ref(false)
const form = ref({ title: '', supplier_id: '' })

async function load() {
  loading.value = true
  try {
    const [p, s] = await Promise.all([
      apiFetch<AuditProjectItem[]>('/api/v1/projects'),
      apiFetch<SupplierItem[]>('/api/v1/suppliers'),
    ])
    projects.value = p
    suppliers.value = s
  } finally {
    loading.value = false
  }
}

async function createProject() {
  try {
    await apiFetch('/api/v1/projects', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: form.value.title, supplier_id: form.value.supplier_id }),
    })
    dialogOpen.value = false
    form.value = { title: '', supplier_id: '' }
    ElMessage.success('Audit project created')
    await load()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Failed to create project')
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <div class="flex items-center justify-between">
      <h2 class="text-lg font-semibold m-0">Audit Projects / 审计项目</h2>
      <div class="flex gap-2">
        <el-button @click="load">刷新</el-button>
        <el-button type="primary" @click="dialogOpen = true">新建项目</el-button>
      </div>
    </div>
    <el-table :data="projects" v-loading="loading" border stripe>
      <el-table-column prop="title" label="项目名称" min-width="240" />
      <el-table-column prop="supplier_name" label="供应商" min-width="180" />
      <el-table-column prop="status" label="状态" width="120" />
      <el-table-column prop="created_at" label="创建时间" width="220" />
    </el-table>

    <el-dialog v-model="dialogOpen" title="新建审计项目" width="460px">
      <el-form label-position="top">
        <el-form-item label="项目名称" required>
          <el-input v-model="form.title" placeholder="2026 ISO 9001 年度供应商审计" />
        </el-form-item>
        <el-form-item label="目标供应商" required>
          <el-select v-model="form.supplier_id" class="w-full" placeholder="选择供应商">
            <el-option v-for="s in suppliers" :key="s.id" :label="s.legal_name" :value="s.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button
          type="primary"
          :disabled="!form.title || !form.supplier_id"
          @click="createProject"
        >
          确定
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
