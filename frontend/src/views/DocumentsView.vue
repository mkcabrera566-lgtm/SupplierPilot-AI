<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, ref } from 'vue'
import { apiFetch, getAccessToken, type DocumentItem } from '../api/client'

const documents = ref<DocumentItem[]>([])
const loading = ref(false)
const uploading = ref(false)

async function load() {
  loading.value = true
  try {
    documents.value = await apiFetch<DocumentItem[]>('/api/v1/documents')
  } finally {
    loading.value = false
  }
}

async function onFileSelected(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('title', file.name)
    await apiFetch('/api/v1/documents/upload', {
      method: 'POST',
      headers: { 'Idempotency-Key': `upload-${Date.now()}-${file.name}` },
      body: fd,
    })
    ElMessage.success('Document uploaded & queued for parsing')
    await load()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Upload failed')
  } finally {
    uploading.value = false
    input.value = ''
  }
}

async function downloadVersion(doc: DocumentItem) {
  if (!doc.latest_version) return
  const token = getAccessToken()
  const resp = await fetch(
    `/api/v1/documents/${doc.id}/versions/${doc.latest_version.id}/content`,
    { headers: token ? { Authorization: `Bearer ${token}` } : {}, credentials: 'include' },
  )
  if (!resp.ok) {
    ElMessage.error(`Download failed (${resp.status})`)
    return
  }
  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  window.open(url, '_blank', 'noopener')
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <div class="flex items-center justify-between">
      <h2 class="text-lg font-semibold m-0">Evidence Library / 证据文档库</h2>
      <div class="flex gap-2 items-center">
        <el-button @click="load">刷新</el-button>
        <label class="inline-block">
          <input type="file" accept=".pdf,.docx,.xlsx" class="hidden" @change="onFileSelected" />
          <el-button type="primary" :loading="uploading" tag="span">上传 PDF / DOCX / XLSX</el-button>
        </label>
      </div>
    </div>
    <el-table :data="documents" v-loading="loading" border stripe>
      <el-table-column prop="title" label="文档标题" min-width="220" />
      <el-table-column label="版本" width="90">
        <template #default="{ row }">v{{ row.latest_version?.version_number ?? '-' }}</template>
      </el-table-column>
      <el-table-column label="状态" width="120">
        <template #default="{ row }">
          <el-tag type="success">{{ row.latest_version?.upload_status ?? '-' }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="大小 (Bytes)" width="140">
        <template #default="{ row }">{{ row.latest_version?.byte_size ?? 0 }}</template>
      </el-table-column>
      <el-table-column label="操作" width="120">
        <template #default="{ row }">
          <el-button size="small" @click="downloadVersion(row)">打开原件</el-button>
        </template>
      </el-table-column>
    </el-table>
  </div>
</template>
