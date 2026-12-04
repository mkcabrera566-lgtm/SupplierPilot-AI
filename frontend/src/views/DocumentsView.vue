<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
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
const searchText = ref('')
const liveJobs = ref<Record<string, JobStreamEvent>>({})
const controllers: AbortController[] = []

const filteredDocuments = computed(() => {
  const q = searchText.value.trim().toLowerCase()
  if (!q) return documents.value
  return documents.value.filter((d) => {
    const title = (d.title || '').toLowerCase()
    const filename = (d.latest_version?.original_filename || '').toLowerCase()
    return title.includes(q) || filename.includes(q)
  })
})

async function load() {
  loading.value = true
  try {
    documents.value = await apiFetch<DocumentItem[]>('/api/v1/documents')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '加载文档列表失败')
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
    ElMessage.success('文档已上传，正在自动解析与建立索引')
    await load()
    if (res.job_id) {
      trackJob(res.job_id)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '文档上传失败')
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
    ElMessage.info('已发起新版本解析，历史证据版本不受影响')
    trackJob(res.job_id)
    await load()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '重新解析失败')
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
    ElMessage.error(`原件下载失败 (${resp.status})`)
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

function handleMoreCommand(command: string, doc: DocumentItem) {
  if (command === 'reparse') {
    void reparseDoc(doc)
  } else if (command === 'download') {
    void downloadVersion(doc)
  }
}

function resolveStatus(doc: DocumentItem): string {
  const jid = doc.latest_version?.latest_job_id
  const live = jid ? liveJobs.value[jid] : undefined
  return (
    live?.status ||
    doc.latest_version?.latest_parse_status ||
    doc.latest_version?.latest_job_status ||
    'pending'
  )
}

function parseBadgeClass(doc: DocumentItem): string {
  const st = resolveStatus(doc)
  if (st === 'complete' || st === 'completed') return 'sp-pill-success'
  if (st === 'partial' || st === 'running' || st === 'queued') return 'sp-pill-warning'
  if (st === 'failed') return 'sp-pill-danger'
  return 'sp-pill-neutral'
}

function parseBadgeLabel(doc: DocumentItem): string {
  const jid = doc.latest_version?.latest_job_id
  const live = jid ? liveJobs.value[jid] : undefined
  if (live && !['completed', 'failed', 'cancelled'].includes(live.status)) {
    return `解析中 ${live.progress_pct}%`
  }
  const st = resolveStatus(doc)
  const map: Record<string, string> = {
    complete: '已完成',
    completed: '已完成',
    partial: '部分完成',
    running: '解析中',
    queued: '排队中',
    failed: '解析失败',
    cancelled: '已取消',
    pending: '待解析',
  }
  return map[st] ?? st
}

function formatSize(bytes?: number | null): string {
  if (!bytes) return '0 KB'
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  return `${(bytes / 1024).toFixed(1)} KB`
}

onMounted(load)
onBeforeUnmount(() => {
  for (const c of controllers) c.abort()
})
</script>

<template>
  <div class="space-y-4">
    <div class="sp-card px-5 py-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-base font-semibold text-[var(--sp-ink)] m-0">证据文档库</h2>
        <p class="text-xs text-[var(--sp-ink-muted)] mt-1 mb-0">
          支持 PDF（含扫描件识别）、Word (.docx) 与 Excel (.xlsx/.xls)，上传后自动解析并建立可溯源证据索引。
        </p>
      </div>
      <div class="flex flex-wrap gap-2 items-center">
        <el-input
          v-model="searchText"
          placeholder="搜索标题或文件名…"
          clearable
          style="width: 210px"
        />
        <el-button plain @click="load">刷新</el-button>
        <label class="inline-block cursor-pointer">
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
      <el-table :data="filteredDocuments" v-loading="loading" stripe>
        <el-table-column prop="title" label="文档名称" min-width="260">
          <template #default="{ row }">
            <div class="font-medium text-[var(--sp-ink)] leading-snug">{{ row.title }}</div>
            <div class="text-xs text-[var(--sp-ink-subtle)] font-mono mt-0.5 truncate">
              {{ row.latest_version?.original_filename }}
            </div>
          </template>
        </el-table-column>
        <el-table-column label="版本" width="84">
          <template #default="{ row }">
            <span class="tabular-nums text-xs font-medium text-[var(--sp-ink-muted)]">
              v{{ row.latest_version?.version_number ?? '-' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="解析状态" width="140">
          <template #default="{ row }">
            <span class="sp-pill" :class="parseBadgeClass(row)">
              {{ parseBadgeLabel(row) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="页 / 表数" width="96" align="right">
          <template #default="{ row }">
            <span class="tabular-nums text-xs text-[var(--sp-ink-muted)]">
              {{ row.latest_version?.page_count ?? '-' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="大小" width="110" align="right">
          <template #default="{ row }">
            <span class="tabular-nums text-xs text-[var(--sp-ink-muted)]">
              {{ formatSize(row.latest_version?.byte_size) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="操作" width="168" align="right">
          <template #default="{ row }">
            <div class="flex justify-end items-center gap-1.5">
              <el-button
                size="small"
                type="primary"
                plain
                :disabled="!row.latest_version"
                @click="openInWorkbench(row)"
              >
                打开
              </el-button>
              <el-dropdown
                trigger="click"
                @command="(cmd: string) => handleMoreCommand(cmd, row)"
              >
                <el-button size="small" plain :disabled="!row.latest_version">
                  更多
                </el-button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item command="reparse">重新解析</el-dropdown-item>
                    <el-dropdown-item command="download">下载原件</el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </template>
        </el-table-column>

        <template #empty>
          <div class="py-10 text-center text-xs text-[var(--sp-ink-muted)]">
            {{ searchText ? '未找到匹配的证据文档' : '暂无证据文档，请点击右上角「上传证据文档」' }}
          </div>
        </template>
      </el-table>
    </div>
  </div>
</template>
