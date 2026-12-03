<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import {
  apiFetch,
  subscribeJobStream,
  type AuditProjectDetail,
  type AuditProjectItem,
  type HybridSearchResponse,
  type JobStreamEvent,
  type ParsedStructureResponse,
  type SearchHitItem,
  type UploadDocumentResponse,
} from '../api/client'
import PdfEvidenceViewer, { type PdfOverlayProvenance } from '../components/PdfEvidenceViewer.vue'

const { t } = useI18n()
const route = useRoute()

const projects = ref<AuditProjectItem[]>([])
const selectedProjectId = ref<string>('')
const projectDetail = ref<AuditProjectDetail | null>(null)

const activeTab = ref<'search' | 'structure'>('search')
const query = ref('')
const searching = ref(false)
const searchResult = ref<HybridSearchResponse | null>(null)

const activeDocId = ref<string | null>(null)
const activeVersionId = ref<string | null>(null)
const activeFilename = ref<string>('')
const activeMime = ref<string>('application/pdf')
const parsedStructure = ref<ParsedStructureResponse | null>(null)
const loadingStructure = ref(false)

const highlightProvenance = ref<PdfOverlayProvenance | null>(null)
const highlightKey = ref(0)
const selectedChunkId = ref<string | null>(null)

const uploading = ref(false)
const activeJob = ref<JobStreamEvent | null>(null)
let jobStreamCtrl: AbortController | null = null

const activeLinkedDocs = computed(() =>
  (projectDetail.value?.linked_documents || []).filter((d) => d.link_status === 'active'),
)

const isPdfActive = computed(
  () => activeMime.value === 'application/pdf' || activeFilename.value.toLowerCase().endsWith('.pdf'),
)

async function loadProjects() {
  projects.value = await apiFetch<AuditProjectItem[]>('/api/v1/projects')
  const qProj = typeof route.query.projectId === 'string' ? route.query.projectId : ''
  if (qProj && projects.value.some((p) => p.id === qProj)) {
    selectedProjectId.value = qProj
  } else if (!selectedProjectId.value && projects.value.length > 0) {
    selectedProjectId.value = projects.value[0].id
  }
}

async function loadProjectDetail() {
  if (!selectedProjectId.value) {
    projectDetail.value = null
    return
  }
  projectDetail.value = await apiFetch<AuditProjectDetail>(
    `/api/v1/projects/${selectedProjectId.value}`,
  )
  const qDoc = typeof route.query.docId === 'string' ? route.query.docId : null
  const qVer = typeof route.query.versionId === 'string' ? route.query.versionId : null

  if (qDoc && qVer) {
    await openDocument(qDoc, qVer, (route.query.filename as string) || 'Document')
  } else if (!activeVersionId.value && activeLinkedDocs.value.length > 0) {
    const first = activeLinkedDocs.value[0]
    await openDocument(first.document_id, first.document_version_id, first.original_filename)
  }
}

async function openDocument(docId: string, versionId: string, filename: string) {
  activeDocId.value = docId
  activeVersionId.value = versionId
  activeFilename.value = filename
  activeMime.value = filename.toLowerCase().endsWith('.pdf') ? 'application/pdf' : 'application/octet-stream'
  loadingStructure.value = true
  try {
    parsedStructure.value = await apiFetch<ParsedStructureResponse>(
      `/api/v1/documents/${docId}/versions/${versionId}/parsed-structure`,
    )
  } catch (err) {
    parsedStructure.value = null
    ElMessage.error(err instanceof Error ? err.message : 'Failed to load parsed structure')
  } finally {
    loadingStructure.value = false
  }
}

async function runSearch(preset?: string) {
  if (preset) query.value = preset
  if (!selectedProjectId.value || !query.value.trim()) return
  searching.value = true
  activeTab.value = 'search'
  try {
    searchResult.value = await apiFetch<HybridSearchResponse>(
      `/api/v1/projects/${selectedProjectId.value}/search`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: query.value.trim(), top_k: 15, include_parent: true }),
      },
    )
    if (searchResult.value.hits && searchResult.value.hits.length > 0) {
      await selectHit(searchResult.value.hits[0])
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Search failed')
  } finally {
    searching.value = false
  }
}

async function selectHit(hit: SearchHitItem) {
  selectedChunkId.value = hit.chunk_id
  if (activeVersionId.value !== hit.document_version_id) {
    await openDocument(hit.document_id, hit.document_version_id, hit.original_filename)
  }
  highlightProvenance.value = (hit.provenance as unknown as PdfOverlayProvenance) || null
  highlightKey.value += 1
}

function selectStructureChunk(
  chunk: NonNullable<ParsedStructureResponse['chunks']>[number],
) {
  selectedChunkId.value = chunk.chunk_id
  highlightProvenance.value = (chunk.provenance as unknown as PdfOverlayProvenance) || null
  highlightKey.value += 1
}

function watchJob(jobId: string, docId: string, versionId: string, filename: string) {
  if (jobStreamCtrl) jobStreamCtrl.abort()
  activeJob.value = {
    event: 'connecting',
    job_id: jobId,
    status: 'pending_admission',
    progress_pct: 5,
    stage: 'pending_admission',
    version: 0,
  }
  jobStreamCtrl = subscribeJobStream(
    jobId,
    async (ev) => {
      activeJob.value = ev
      if (ev.status === 'completed') {
        ElMessage.success('文档解析与向量索引已完成，可以立即检索！')
        await loadProjectDetail()
        await openDocument(docId, versionId, filename)
      } else if (ev.status === 'failed') {
        ElMessage.error(`解析失败: ${ev.error_detail || ev.error_code || 'Unknown error'}`)
      }
    },
    () => {
      // Fallback gracefully if SSE closes early
    },
  )
}

async function onUploadAndAttach(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file || !selectedProjectId.value) return

  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('title', file.name)
    if (projectDetail.value?.supplier_id) {
      fd.append('supplier_id', projectDetail.value.supplier_id)
    }
    const uploaded = await apiFetch<UploadDocumentResponse>('/api/v1/documents/upload', {
      method: 'POST',
      headers: { 'Idempotency-Key': `wb-${Date.now()}-${file.name}` },
      body: fd,
    })
    await apiFetch(
      `/api/v1/projects/${selectedProjectId.value}/documents/${uploaded.version_id}`,
      { method: 'POST' },
    )
    ElMessage.success('已上传并关联到当前项目，正在后台沙箱解析...')
    await loadProjectDetail()
    await openDocument(uploaded.document_id, uploaded.version_id, file.name)
    if (uploaded.job_id) {
      watchJob(uploaded.job_id, uploaded.document_id, uploaded.version_id, file.name)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Upload failed')
  } finally {
    uploading.value = false
    input.value = ''
  }
}

async function triggerReparse() {
  if (!activeDocId.value || !activeVersionId.value) return
  try {
    const res = await apiFetch<{ job_id: string }>(
      `/api/v1/documents/${activeDocId.value}/versions/${activeVersionId.value}/reparse`,
      { method: 'POST' },
    )
    ElMessage.info('已提交新版本解析任务（历史解析记录保持不可变）')
    watchJob(res.job_id, activeDocId.value, activeVersionId.value, activeFilename.value)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Reparse failed')
  }
}

async function cancelActiveJob() {
  if (!activeJob.value) return
  try {
    await apiFetch(`/api/v1/jobs/${activeJob.value.job_id}/cancel`, { method: 'POST' })
    ElMessage.warning('已发送协作式取消请求')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Cancel failed')
  }
}

function trackLabel(track: string): string {
  if (track === 'exact_identifier') return '精确编号'
  if (track === 'lexical') return '词法匹配'
  if (track === 'vector') return '语义向量'
  return track
}

function trackClass(track: string): string {
  if (track === 'exact_identifier') return 'sp-pill-success'
  if (track === 'lexical') return 'sp-pill-info'
  return 'sp-pill-warning'
}

watch(selectedProjectId, () => {
  searchResult.value = null
  activeVersionId.value = null
  activeDocId.value = null
  highlightProvenance.value = null
  void loadProjectDetail()
})

onMounted(async () => {
  await loadProjects()
  if (selectedProjectId.value) {
    await loadProjectDetail()
  }
})

onBeforeUnmount(() => {
  if (jobStreamCtrl) jobStreamCtrl.abort()
})
</script>

<template>
  <div class="flex flex-col h-[calc(100vh-56px)] bg-slate-50">
    <!-- Top Context & Action Bar -->
    <div class="px-5 py-3 bg-white border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3 flex-wrap">
        <el-select
          v-model="selectedProjectId"
          :placeholder="t('workbench.selectProject')"
          style="width: 260px"
        >
          <el-option
            v-for="p in projects"
            :key="p.id"
            :label="`${p.title} (${p.supplier_name})`"
            :value="p.id"
          />
        </el-select>

        <el-select
          :model-value="activeVersionId || ''"
          placeholder="选择项目证据文档"
          style="width: 240px"
          :disabled="activeLinkedDocs.length === 0"
          @change="(vid: string) => {
            const found = activeLinkedDocs.find((d) => d.document_version_id === vid)
            if (found) openDocument(found.document_id, found.document_version_id, found.original_filename)
          }"
        >
          <el-option
            v-for="doc in activeLinkedDocs"
            :key="doc.document_version_id"
            :label="`${doc.original_filename} (v${doc.version_number})`"
            :value="doc.document_version_id"
          />
        </el-select>

        <label v-if="selectedProjectId" class="inline-block">
          <input
            type="file"
            accept=".pdf,.docx,.xlsx,.xls"
            class="hidden"
            @change="onUploadAndAttach"
          />
          <el-button type="primary" :loading="uploading" tag="span">
            {{ t('workbench.uploadAttach') }}
          </el-button>
        </label>

        <el-button v-if="activeVersionId" plain @click="triggerReparse">
          {{ t('workbench.reparse') }}
        </el-button>
      </div>

      <!-- Real-Time SSE Parse Progress Pill -->
      <div
        v-if="activeJob"
        class="flex items-center gap-3 px-3 py-1.5 rounded-lg bg-slate-100 border border-slate-200 text-xs"
      >
        <span
          class="w-2 h-2 rounded-full"
          :class="
            activeJob.status === 'completed'
              ? 'bg-emerald-500'
              : activeJob.status === 'failed'
                ? 'bg-rose-500'
                : 'bg-blue-500 animate-pulse'
          "
        ></span>
        <span class="font-medium text-slate-700">{{ activeJob.stage || activeJob.status }}</span>
        <span class="tabular-nums text-slate-500">{{ activeJob.progress_pct }}%</span>
        <el-button
          v-if="!['completed', 'failed', 'cancelled'].includes(activeJob.status)"
          size="small"
          type="danger"
          text
          @click="cancelActiveJob"
        >
          取消
        </el-button>
      </div>
    </div>

    <!-- Split-Screen Evidence Workbench -->
    <div class="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 gap-4 p-4">
      <!-- Left Pane: 3-Track Hybrid Search & Parsed Structure (5 cols) -->
      <div class="lg:col-span-5 flex flex-col min-h-0 sp-card overflow-hidden">
        <!-- Search Input Box -->
        <div class="p-4 border-b border-slate-200 bg-slate-50/70">
          <form class="flex gap-2" @submit.prevent="runSearch()">
            <el-input
              v-model="query"
              :placeholder="t('workbench.searchPlaceholder')"
              clearable
              @keyup.enter="runSearch()"
            />
            <el-button
              type="primary"
              :loading="searching"
              :disabled="!selectedProjectId"
              @click="runSearch()"
            >
              {{ t('workbench.searchBtn') }}
            </el-button>
          </form>
          <div class="flex items-center gap-1.5 mt-2.5 flex-wrap text-xs">
            <span class="text-slate-400">快捷检索：</span>
            <button
              v-for="chip in ['ISO 9001:2015', 'CERT-2026', '有效期', '质量管理体系']"
              :key="chip"
              type="button"
              class="px-2 py-0.5 rounded-full bg-white hover:bg-blue-50 text-slate-600 hover:text-blue-700 border border-slate-200 cursor-pointer text-[11px]"
              @click="runSearch(chip)"
            >
              {{ chip }}
            </button>
          </div>
        </div>

        <!-- Tabs: Search Hits / Parsed Structure -->
        <div class="flex border-b border-slate-200 px-4 bg-white text-sm">
          <button
            type="button"
            class="py-2.5 px-3 border-0 border-b-2 bg-transparent cursor-pointer font-medium transition-colors"
            :class="
              activeTab === 'search'
                ? 'border-blue-700 text-blue-700'
                : 'border-transparent text-slate-500 hover:text-slate-800'
            "
            @click="activeTab = 'search'"
          >
            {{ t('workbench.tabSearch') }}
            <span v-if="searchResult" class="ml-1 text-xs tabular-nums text-slate-400">
              ({{ searchResult.hits?.length || 0 }})
            </span>
          </button>
          <button
            type="button"
            class="py-2.5 px-3 border-0 border-b-2 bg-transparent cursor-pointer font-medium transition-colors"
            :class="
              activeTab === 'structure'
                ? 'border-blue-700 text-blue-700'
                : 'border-transparent text-slate-500 hover:text-slate-800'
            "
            @click="activeTab = 'structure'"
          >
            {{ t('workbench.tabStructure') }}
            <span v-if="parsedStructure" class="ml-1 text-xs tabular-nums text-slate-400">
              ({{ parsedStructure.chunks?.length || 0 }})
            </span>
          </button>
        </div>

        <!-- Tab Content Scroll Area -->
        <div class="flex-1 overflow-auto p-4 space-y-3">
          <!-- TAB 1: Hybrid Search Hits -->
          <template v-if="activeTab === 'search'">
            <div
              v-if="searchResult"
              class="flex items-center justify-between text-xs px-3 py-2 rounded-lg bg-slate-100 text-slate-600"
            >
              <div class="flex items-center gap-2">
                <span
                  class="sp-pill"
                  :class="
                    searchResult.retrieval_status === 'complete'
                      ? 'sp-pill-success'
                      : 'sp-pill-warning'
                  "
                >
                  {{ searchResult.retrieval_status }}
                </span>
                <span>策略: {{ searchResult.search_strategy }}</span>
              </div>
              <span class="tabular-nums">授权切片: {{ searchResult.authorized_chunk_count }}</span>
            </div>

            <div
              v-if="!searchResult"
              class="text-center py-14 px-6 text-slate-400 text-sm leading-relaxed"
            >
              {{ t('workbench.noHits') }}
            </div>
            <div
              v-else-if="!(searchResult.hits && searchResult.hits.length)"
              class="text-center py-14 px-6 text-slate-500 text-sm"
            >
              当前项目授权范围内未找到匹配切片（请确认文档已完成解析并关联到本项目）。
            </div>

            <div
              v-for="hit in searchResult?.hits || []"
              :key="hit.chunk_id"
              class="p-3.5 rounded-xl border transition-all cursor-pointer"
              :class="
                selectedChunkId === hit.chunk_id
                  ? 'border-blue-600 bg-blue-50/40 ring-1 ring-blue-600/20'
                  : 'border-slate-200 bg-white hover:border-slate-300'
              "
              @click="selectHit(hit)"
            >
              <div class="flex items-center justify-between gap-2 mb-1.5">
                <div class="font-medium text-xs text-slate-800 truncate">
                  {{ hit.original_filename }}
                  <span v-if="hit.provenance?.page" class="text-blue-700 ml-1 tabular-nums">
                    P.{{ hit.provenance.page }}
                  </span>
                </div>
                <span class="text-[11px] tabular-nums text-slate-400">
                  RRF {{ hit.rrf_score.toFixed(4) }}
                </span>
              </div>

              <div class="flex flex-wrap gap-1 mb-2">
                <span
                  v-for="tr in hit.matched_tracks"
                  :key="tr"
                  class="sp-pill text-[11px]"
                  :class="trackClass(tr)"
                >
                  {{ trackLabel(tr) }}
                </span>
                <span
                  v-for="idVal in hit.identifier_matches"
                  :key="idVal"
                  class="sp-pill sp-pill-neutral text-[11px] font-mono"
                >
                  {{ idVal }}
                </span>
                <span
                  v-if="hit.ocr_confidence !== null && hit.ocr_confidence !== undefined"
                  class="sp-pill sp-pill-warning text-[11px]"
                >
                  OCR {{ Math.round(hit.ocr_confidence * 100) }}%
                </span>
              </div>

              <p class="text-xs text-slate-700 leading-relaxed m-0 line-clamp-4 whitespace-pre-wrap">
                {{ hit.content }}
              </p>

              <div class="mt-2 pt-2 border-t border-slate-100 flex items-center justify-between text-[11px] text-slate-400">
                <span>{{ hit.node_type }} · #{{ hit.ordinal }}</span>
                <span class="text-blue-700 font-medium">{{ t('workbench.clickToLocate') }} →</span>
              </div>
            </div>
          </template>

          <!-- TAB 2: Parsed Structure & Tables -->
          <template v-else>
            <div v-if="loadingStructure" class="text-center py-12 text-slate-400 text-sm">
              正在加载文档解析结构...
            </div>
            <div v-else-if="!parsedStructure" class="text-center py-12 text-slate-400 text-sm">
              请先选择一份已关联到项目的证据文档。
            </div>
            <template v-else>
              <div class="p-3 rounded-lg bg-slate-100 text-xs text-slate-600 space-y-1">
                <div class="flex items-center justify-between">
                  <span class="font-semibold text-slate-800">
                    解析状态: {{ parsedStructure.parse_status }}
                  </span>
                  <span class="tabular-nums">页/表数: {{ parsedStructure.page_count }}</span>
                </div>
                <div v-if="parsedStructure.parser_name" class="text-[11px] text-slate-500">
                  {{ parsedStructure.parser_name }} v{{ parsedStructure.parser_version }}
                  <span v-if="parsedStructure.ocr_model_version">
                    · {{ parsedStructure.ocr_model_version }}
                  </span>
                </div>
                <div
                  v-for="(w, i) in parsedStructure.warnings"
                  :key="i"
                  class="text-amber-700 bg-amber-50 border border-amber-200 rounded px-2 py-1 mt-1"
                >
                  {{ w }}
                </div>
              </div>

              <div
                v-for="chunk in parsedStructure.chunks"
                :key="chunk.chunk_id"
                class="p-3 rounded-lg border cursor-pointer transition-colors"
                :class="
                  selectedChunkId === chunk.chunk_id
                    ? 'border-blue-600 bg-blue-50/40'
                    : 'border-slate-200 bg-white hover:border-slate-300'
                "
                @click="selectStructureChunk(chunk)"
              >
                <div class="flex items-center justify-between text-[11px] text-slate-400 mb-1">
                  <span>
                    #{{ chunk.ordinal }} · {{ chunk.node_type }}
                    <span v-if="chunk.provenance?.page" class="text-blue-700 ml-1">
                      P.{{ chunk.provenance.page }}
                    </span>
                  </span>
                  <span v-if="chunk.provenance?.source_type">{{ chunk.provenance.source_type }}</span>
                </div>
                <div class="text-xs text-slate-700 whitespace-pre-wrap line-clamp-4">
                  {{ chunk.content }}
                </div>
              </div>
            </template>
          </template>
        </div>
      </div>

      <!-- Right Pane: PDF.js Coordinate Viewer or Structured Excel/DOCX Viewer (7 cols) -->
      <div class="lg:col-span-7 min-h-0 flex flex-col">
        <PdfEvidenceViewer
          v-if="isPdfActive || !activeVersionId"
          :document-id="activeDocId"
          :version-id="activeVersionId"
          :filename="activeFilename"
          :highlight-provenance="highlightProvenance"
          :highlight-key="highlightKey"
        />

        <!-- Structured Spreadsheet / DOCX Evidence Inspector for non-PDF files -->
        <div
          v-else
          class="flex flex-col h-full sp-card overflow-hidden"
        >
          <div class="px-4 py-3 border-b border-slate-200 bg-slate-50 flex items-center justify-between">
            <div>
              <div class="font-semibold text-sm text-slate-800">{{ activeFilename }}</div>
              <div class="text-xs text-slate-500">
                结构化表格与单元格公式保真视图（缺失缓存显式标 missing，绝不静默转 0）
              </div>
            </div>
            <span class="sp-pill sp-pill-info">{{ parsedStructure?.parse_status || 'pending' }}</span>
          </div>
          <div class="flex-1 overflow-auto p-4 space-y-4">
            <div v-if="!(parsedStructure?.tables && parsedStructure.tables.length)" class="text-sm text-slate-500 py-8 text-center">
              暂无提取的结构化表格，请在左侧“文档解析结构”标签查看正文切片。
            </div>
            <div
              v-for="(tbl, tIdx) in parsedStructure?.tables || []"
              :key="String(tbl.table_id || tIdx)"
              class="border border-slate-200 rounded-lg overflow-hidden"
            >
              <div class="px-3 py-2 bg-slate-100 text-xs font-semibold text-slate-700 flex justify-between">
                <span>{{ tbl.title || tbl.sheet_name || tbl.table_id }}</span>
                <span class="tabular-nums text-slate-500">{{ tbl.row_count }} × {{ tbl.col_count }}</span>
              </div>
              <pre class="p-3 m-0 text-xs overflow-auto bg-white text-slate-700 font-mono leading-relaxed">{{ tbl.markdown_preview }}</pre>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
