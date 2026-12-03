<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, ref } from 'vue'
import { apiFetch, type SupplierItem } from '../api/client'

const suppliers = ref<SupplierItem[]>([])
const loading = ref(false)
const dialogOpen = ref(false)
const form = ref({ code: '', legal_name: '', tier: 'Tier-1', category: '' })

async function load() {
  loading.value = true
  try {
    suppliers.value = await apiFetch<SupplierItem[]>('/api/v1/suppliers')
  } finally {
    loading.value = false
  }
}

async function createSupplier() {
  try {
    await apiFetch<SupplierItem>('/api/v1/suppliers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        code: form.value.code || null,
        legal_name: form.value.legal_name,
        tier: form.value.tier || null,
        category: form.value.category || null,
      }),
    })
    dialogOpen.value = false
    form.value = { code: '', legal_name: '', tier: 'Tier-1', category: '' }
    ElMessage.success('Supplier created')
    await load()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Failed to create supplier')
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <div class="flex items-center justify-between">
      <h2 class="text-lg font-semibold m-0">Suppliers / 供应商档案</h2>
      <div class="flex gap-2">
        <el-button @click="load">刷新</el-button>
        <el-button type="primary" @click="dialogOpen = true">新建供应商</el-button>
      </div>
    </div>
    <el-table :data="suppliers" v-loading="loading" border stripe>
      <el-table-column prop="code" label="编码" width="140" />
      <el-table-column prop="legal_name" label="法定名称" min-width="220" />
      <el-table-column prop="tier" label="分级" width="120" />
      <el-table-column prop="category" label="品类" width="160" />
      <el-table-column prop="created_at" label="创建时间" width="220" />
    </el-table>

    <el-dialog v-model="dialogOpen" title="新建供应商" width="460px">
      <el-form label-position="top">
        <el-form-item label="编码">
          <el-input v-model="form.code" placeholder="SUP-001" />
        </el-form-item>
        <el-form-item label="法定名称" required>
          <el-input v-model="form.legal_name" placeholder="Apex Precision Co., Ltd." />
        </el-form-item>
        <el-form-item label="分级">
          <el-input v-model="form.tier" placeholder="Tier-1" />
        </el-form-item>
        <el-form-item label="品类">
          <el-input v-model="form.category" placeholder="Electronics / Precision" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button type="primary" :disabled="!form.legal_name" @click="createSupplier">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>
