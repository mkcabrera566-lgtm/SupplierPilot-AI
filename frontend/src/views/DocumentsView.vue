<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  apiFetch,
  getAccessToken,
  subscribeJobStream,
  type DocumentItem,
  type JobStreamEvent,
  type UploadDocumentResponse,
} from '../api/client'

const router = useRouter()
const documents = ref<DocumentItem[]>([])
const loading = ref(false)
const uploading = ref(false)
const liveJobs = ref<Record<string, JobStreamEvent>>({})
const controllers: AbortController[] = []

async function load() {
  loading.value = true
  try {
    documents.value = await apiFetch<DocumentItem[]>('/api/v1/documents')
  } finally {
    loading.value = false
  }
}

function trackJob(jobId: string) {
  const ctrl = subscribeJobStream(jobId, async (ev) => {
    liveJobs.value[jobId] = ev
    if (['completed', 'failed', 'cancelled'].includes(ev.status)) {
      await load()
    }
  })
  controllers.push(ctrl)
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
    const res = await apiFetch<UploadDocumentResponse>('/api/v1/documents/upload', {
      method: 'POST',
      headers: { 'Idempotency-Key': `upload-${Date.now()}-${file.name}` },
      body: fd,
    })
    ElMessage.success('文档已上传并进入公平准入解析队列')
    await load()
    if (res.job_id) {
      trackJob(res.job_id)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Upload failed')
  } finally {
    uploading.value = false
    input.value = ''
  }
}

async function reparseDoc(doc: DocumentItem) {
  if (!doc.latest_version) return
  try {
    const res = await apiFetch<{ job_id: string }>(
      `/api/v1/documents/${doc.id}/versions/${doc.latest_version.id}/reparse`,
      { method: 'POST' },
    )
    ElMessage.info('已触发新版本解析（不覆写历史证据）')
    trackJob(res.job_id)
    await load()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Reparse failed')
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

function openInWorkbench(doc: DocumentItem) {
  if (!doc.latest_version) return
  void router.push({
    path: '/workbench',
    query: {
      docId: doc.id,
      versionId: doc.latest_version.id,
      filename: doc.latest_version.original_filename,
    },
  })
}

function parseBadgeClass(doc: DocumentItem): string {
  const jid = doc.latest_version?.latest_job_id
  const live = jid ? liveJobs.value[jid] : undefined
  const st = live?.status || doc.latest_version?.latest_parse_status || doc.latest_version?.latest_job_status
  if (st === 'complete' || st === 'completed') return 'sp-pill-success'
  if (st === 'partial' || st === 'running' || st === 'queued') return 'sp-pill-warning'
  if (st === 'failed') return 'sp-pill-danger'
  return 'sp-pill-neutral'
}

function parseBadgeLabel(doc: DocumentItem): string {
  const jid = doc.latest_version?.latest_job_id
  const live = jid ? liveJobs.value[jid] : undefined
  if (live && !['completed', 'failed', 'cancelled'].includes(live.status)) {
    return `${live.stage || live.status} ${live.progress_pct}%`
  }
  return (
    doc.latest_version?.latest_parse_status ||
    doc.latest_version?.latest_job_status ||
    'pending'
  )
}

onMounted(load)
onBeforeUnmount(() => {
  for (const c of controllers) c.abort()
})
</script>

<template>
  <div class="space-y-4">
    <div class="sp-card p-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-base font-semibold text-slate-900 m-0">证据文档库 / Evidence Library</h2>
        <p class="text-xs text-slate-500 mt-0.5 mb-0">
          支持 PDF（含扫描件离线 RapidOCR）、Word (.docx)、Excel (.xlsx/.xls)；上传后自动进入沙箱解析与混合索引。
        </p>
      </div>
      <div class="flex gap-2 items-center">
        <el-button plain @click="load">刷新</el-button>
        <label class="inline-block">
          <input
            type="file"
            accept=".pdf,.docx,.xlsx,.xls"
            class="hidden"
            @change="onFileSelected"
          />
          <el-button type="primary" :loading="uploading" tag="span">
            上传证据文档
          </el-button>
        </label>
      </div>
    </div>

    <div class="sp-card overflow-hidden">
      <el-table :data="documents" v-loading="loading" stripe>
        <el-table-column prop="title" label="文档标题" min-width="220">
          <template #default="{ row }">
            <div class="font-medium text-slate-800">{{ row.title }}</div>
            <div class="text-xs text-slate-400 font-mono">
              {{ row.latest_version?.original_filename }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="版本" width="80">
          <template #default="{ row }">
            <span class="tabular-nums text-xs font-medium text-slate-600">
              v{{ row.latest_version?.version_number ?? '-' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="解析与索引状态" width="170">
          <template #default="{ row }">
            <span class="sp-pill" :class="parseBadgeClass(row)">
              {{ parseBadgeLabel(row) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="页 / 表数" width="95">
          <template #default="{ row }">
            <span class="tabular-nums text-xs text-slate-600">
              {{ row.latest_version?.page_count ?? '-' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="大小" width="110">
          <template #default="{ row }">
            <span class="tabular-nums text-xs text-slate-600">
              {{ ((row.latest_version?.byte_size || 0) / 1024).toFixed(1) }} KB
            </span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="260" align="right">
          <template #default="{ row }">
            <div class="flex justify-end gap-1.5">
              <el-button size="small" type="primary" plain @click="openInWorkbench(row)">
                证据工作台
              </el-button>
              <el-button size="small" plain @click="reparseDoc(row)">重解析</el-button>
              <el-button size="small" text @click="downloadVersion(row)">原件</el-button>
            </div>
          </template>
        </el-table-column>
      </el-table>
    </div>
  </div>
</template>
