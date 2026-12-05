<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import {
  apiFetch,
  subscribeJobStream,
  type AskCitationItem,
  type AskEvidenceResponse,
  type AuditProjectDetail,
  type AuditProjectItem,
  type HybridSearchResponse,
  type JobStreamEvent,
  type ParsedStructureResponse,
  type SearchHitItem,
  type UploadDocumentResponse,
} from '../api/client'
import PdfEvidenceViewer, { type PdfOverlayProvenance } from '../components/PdfEvidenceViewer.vue'
import SplitPane from '../components/SplitPane.vue'

const { t } = useI18n()
const route = useRoute()

const splitPaneRef = ref<InstanceType<typeof SplitPane> | null>(null)
const pdfViewerRef = ref<InstanceType<typeof PdfEvidenceViewer> | null>(null)

const projects = ref<AuditProjectItem[]>([])
const selectedProjectId = ref<string>('')
const projectDetail = ref<AuditProjectDetail | null>(null)

const activeTab = ref<'ask' | 'search' | 'structure'>('ask')
const query = ref('')
const searching = ref(false)
const searchResult = ref<HybridSearchResponse | null>(null)
const asking = ref(false)
const askResult = ref<AskEvidenceResponse | null>(null)

const activeDocId = ref<string | null>(null)
const activeVersionId = ref<string | null>(null)
const activeFilename = ref<string>('')
const activeMime = ref<string>('application/pdf')
const parsedStructure = ref<ParsedStructureResponse | null>(null)
const loadingStructure = ref(false)

const highlightProvenance = ref<PdfOverlayProvenance | null>(null)
const highlightLabel = ref<string>('')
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

let projectEpoch = 0
let docEpoch = 0
let askEpoch = 0

async function loadProjectDetail() {
  const epoch = ++projectEpoch
  if (!selectedProjectId.value) {
    projectDetail.value = null
    return
  }
  const det = await apiFetch<AuditProjectDetail>(`/api/v1/projects/${selectedProjectId.value}`)
  if (epoch !== projectEpoch) return
  projectDetail.value = det
  const qDoc = typeof route.query.docId === 'string' ? route.query.docId : null
  const qVer = typeof route.query.versionId === 'string' ? route.query.versionId : null

  if (qDoc && qVer && activeLinkedDocs.value.some((d) => d.document_version_id === qVer)) {
    await openDocument(qDoc, qVer, (route.query.filename as string) || 'Document')
  } else if (activeLinkedDocs.value.length > 0) {
    const first = activeLinkedDocs.value[0]
    await openDocument(first.document_id, first.document_version_id, first.original_filename)
  } else {
    activeDocId.value = null
    activeVersionId.value = null
    parsedStructure.value = null
  }
}

async function openDocument(docId: string, versionId: string, filename: string) {
  const epoch = ++docEpoch
  activeDocId.value = docId
  activeVersionId.value = versionId
  activeFilename.value = filename
  activeMime.value = filename.toLowerCase().endsWith('.pdf') ? 'application/pdf' : 'application/octet-stream'
  loadingStructure.value = true
  try {
    const struct = await apiFetch<ParsedStructureResponse>(
      `/api/v1/documents/${docId}/versions/${versionId}/parsed-structure`,
    )
    if (epoch !== docEpoch) return
    parsedStructure.value = struct
  } catch (err) {
    if (epoch !== docEpoch) return
    parsedStructure.value = null
    ElMessage.error(err instanceof Error ? err.message : '文档结构加载失败')
  } finally {
    if (epoch === docEpoch) {
      loadingStructure.value = false
    }
  }
}

async function runAsk(preset?: string) {
  if (preset) query.value = preset
  if (!selectedProjectId.value || !query.value.trim()) return
  const epoch = ++askEpoch
  asking.value = true
  activeTab.value = 'ask'
  try {
    const res = await apiFetch<AskEvidenceResponse>(
      `/api/v1/projects/${selectedProjectId.value}/ask`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: query.value.trim(), top_k: 6 }),
      },
    )
    if (epoch !== askEpoch) return
    askResult.value = res
    if (askResult.value.citations && askResult.value.citations.length > 0) {
      await locateAskCitation(askResult.value.citations[0])
    }
  } catch (err) {
    if (epoch === askEpoch) {
      ElMessage.error(err instanceof Error ? err.message : '证据检索摘要失败')
    }
  } finally {
    if (epoch === askEpoch) {
      asking.value = false
    }
  }
}

async function locateAskCitation(cit: AskCitationItem) {
  selectedChunkId.value = cit.chunk_id
  if (activeVersionId.value !== cit.document_version_id) {
    await openDocument(cit.document_id, cit.document_version_id, cit.original_filename)
  }
  highlightProvenance.value = (cit.provenance as unknown as PdfOverlayProvenance) || null
  highlightLabel.value = `[${cit.index}] ${cit.original_filename}${cit.page_no ? ` · 第 ${cit.page_no} 页` : ''}`
  highlightKey.value += 1
}

function runPrimaryQuery(preset?: string) {
  if (activeTab.value === 'ask') {
    void runAsk(preset)
  } else {
    void runSearch(preset)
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
      await selectHit(searchResult.value.hits[0], false)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '检索失败')
  } finally {
    searching.value = false
  }
}

async function selectHit(hit: SearchHitItem, switchNarrowTab = true) {
  selectedChunkId.value = hit.chunk_id
  if (activeVersionId.value !== hit.document_version_id) {
    await openDocument(hit.document_id, hit.document_version_id, hit.original_filename)
  }
  highlightProvenance.value = (hit.provenance as unknown as PdfOverlayProvenance) || null
  highlightLabel.value = hit.identifier_matches?.[0] || `检索命中 #${hit.ordinal}`
  highlightKey.value += 1
  if (switchNarrowTab) splitPaneRef.value?.showRightTab()
}

function selectStructureChunk(chunk: NonNullable<ParsedStructureResponse['chunks']>[number]) {
  selectedChunkId.value = chunk.chunk_id
  highlightProvenance.value = (chunk.provenance as unknown as PdfOverlayProvenance) || null
  highlightLabel.value = `切片 #${chunk.ordinal}`
  highlightKey.value += 1
  splitPaneRef.value?.showRightTab()
}

function watchJob(jobId: string, docId: string, versionId: string, filename: string) {
  if (jobStreamCtrl) jobStreamCtrl.abort()
  activeJob.value = {
    event: 'connecting',
    job_id: jobId,
    status: 'pending_admission',
    progress_pct: 5,
    stage: '排队中',
    version: 0,
  }
  jobStreamCtrl = subscribeJobStream(
    jobId,
    async (ev) => {
      activeJob.value = ev
      if (ev.status === 'completed') {
        ElMessage.success('文档解析与索引已完成，可以立即检索！')
        await loadProjectDetail()
        await openDocument(docId, versionId, filename)
      } else if (ev.status === 'failed') {
        ElMessage.error(`解析失败：${ev.error_detail || ev.error_code || '未知错误'}`)
      }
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
    ElMessage.success('已上传并关联到当前项目，后台正在解析…')
    await loadProjectDetail()
    await openDocument(uploaded.document_id, uploaded.version_id, file.name)
    if (uploaded.job_id) {
      watchJob(uploaded.job_id, uploaded.document_id, uploaded.version_id, file.name)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '上传失败')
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
    ElMessage.info('已提交新版本解析任务')
    watchJob(res.job_id, activeDocId.value, activeVersionId.value, activeFilename.value)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '重新解析失败')
  }
}

async function cancelActiveJob() {
  if (!activeJob.value) return
  try {
    await apiFetch(`/api/v1/jobs/${activeJob.value.job_id}/cancel`, { method: 'POST' })
    ElMessage.warning('已发送取消请求')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '取消失败')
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

function onSplitDragEnd() {
  void pdfViewerRef.value?.fitToWidth()
}

watch(selectedProjectId, () => {
  searchResult.value = null
  askResult.value = null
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
  <div class="sp-split-page">
    <header class="sp-context-bar sp-actions justify-between">
      <div>
        <h1 class="text-sm font-semibold m-0">{{ t('workbench.title') }}</h1>
        <p class="text-xs text-[var(--sp-ink-muted)] m-0">{{ t('workbench.contextSubtitle') }}</p>
      </div>
      <div class="sp-actions">
        <el-select
          v-model="selectedProjectId"
          :placeholder="t('workbench.selectProject')"
          class="sp-context-select"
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
          placeholder="选择项目文档"
          class="sp-context-select"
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

        <label v-if="selectedProjectId" class="inline-block focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-blue-600 rounded-lg">
          <input type="file" accept=".pdf,.docx,.xlsx,.xls" class="sr-only" @change="onUploadAndAttach" />
          <el-button size="small" type="primary" :loading="uploading" tag="span">
            {{ t('workbench.uploadAttach') }}
          </el-button>
        </label>

        <el-button v-if="activeVersionId" size="small" plain @click="triggerReparse">
          {{ t('workbench.reparse') }}
        </el-button>
      </div>

      <!-- Parse Progress Indicator -->
      <div
        v-if="activeJob"
        class="flex items-center gap-2.5 px-3 py-1 rounded-full bg-slate-100 border border-slate-200 text-xs"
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
        <span class="font-medium text-[var(--sp-ink)]">{{ activeJob.stage || activeJob.status }}</span>
        <span class="tabular-nums text-[var(--sp-ink-muted)]">{{ activeJob.progress_pct }}%</span>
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
    </header>

    <!-- Draggable SplitPane (shared ergonomic foundation with Approvals) -->
    <SplitPane
      ref="splitPaneRef"
      storage-key="sp_split_workbench_v1"
      :default-ratio="44"
      :min-left-px="370"
      :min-right-px="460"
      left-label="检索与结构"
      right-label="原文预览"
      @drag-end="onSplitDragEnd"
    >
      <template #left>
        <div class="flex-1 min-h-0 flex flex-col sp-card overflow-hidden">
          <!-- Unified AI Q&A + Hybrid Search Bar -->
          <div class="p-3.5 border-b border-[var(--sp-border)] bg-white shrink-0">
            <form class="flex gap-2" @submit.prevent="runPrimaryQuery()">
              <el-input
                v-model="query"
                :placeholder="
                  activeTab === 'ask'
                    ? '向当前项目文档提问，例如：证书有效期到哪天？是否存在日期冲突或违约风险？'
                    : t('workbench.searchPlaceholder')
                "
                clearable
                @keyup.enter="runPrimaryQuery()"
              />
              <el-button
                type="primary"
                :loading="asking || searching"
                :disabled="!selectedProjectId"
                @click="runPrimaryQuery()"
              >
                {{ activeTab === 'ask' ? 'AI 溯源问答' : t('workbench.searchBtn') }}
              </el-button>
            </form>
            <div class="flex items-center gap-1.5 mt-2.5 flex-wrap text-xs">
              <span class="text-[var(--sp-ink-subtle)]">{{ activeTab === 'ask' ? '试试这样问：' : '快捷检索：' }}</span>
              <button
                v-for="chip in activeTab === 'ask'
                  ? ['ISO 9001 证书编号和有效期是什么？', '是否存在跨文档日期冲突或过期风险？', '环保或安全合规条款结论如何？']
                  : ['ISO 9001:2015', 'CERT-2026-9901', '2027-12-31', 'ISO 14001']"
                :key="chip"
                type="button"
                class="px-2.5 py-0.5 rounded-full bg-white hover:bg-[var(--sp-brand-soft)] text-[var(--sp-ink-muted)] hover:text-[var(--sp-brand)] border border-[var(--sp-border)] cursor-pointer text-[11px] transition-colors"
                @click="runPrimaryQuery(chip)"
              >
                {{ chip }}
              </button>
            </div>
          </div>

          <!-- Tabs -->
          <div class="flex flex-wrap border-b border-[var(--sp-border)] px-2 sm:px-4 bg-white text-[13px] shrink-0">
            <button
              type="button"
              class="py-2.5 px-3 border-0 border-b-2 bg-transparent cursor-pointer font-medium transition-colors"
              :class="
                activeTab === 'ask'
                  ? 'border-[var(--sp-brand)] text-[var(--sp-brand)]'
                  : 'border-transparent text-[var(--sp-ink-muted)] hover:text-[var(--sp-ink)]'
              "
              @click="activeTab = 'ask'"
            >
              证据检索摘要
              <span v-if="askResult" class="ml-1 text-xs tabular-nums text-[var(--sp-ink-subtle)]">
                ({{ askResult.citations?.length || 0 }})
              </span>
            </button>
            <button
              type="button"
              class="py-2.5 px-3 border-0 border-b-2 bg-transparent cursor-pointer font-medium transition-colors"
              :class="
                activeTab === 'search'
                  ? 'border-[var(--sp-brand)] text-[var(--sp-brand)]'
                  : 'border-transparent text-[var(--sp-ink-muted)] hover:text-[var(--sp-ink)]'
              "
              @click="activeTab = 'search'"
            >
              {{ t('workbench.tabSearch') }}
              <span v-if="searchResult" class="ml-1 text-xs tabular-nums text-[var(--sp-ink-subtle)]">
                ({{ searchResult.hits?.length || 0 }})
              </span>
            </button>
            <button
              type="button"
              class="py-2.5 px-3 border-0 border-b-2 bg-transparent cursor-pointer font-medium transition-colors"
              :class="
                activeTab === 'structure'
                  ? 'border-[var(--sp-brand)] text-[var(--sp-brand)]'
                  : 'border-transparent text-[var(--sp-ink-muted)] hover:text-[var(--sp-ink)]'
              "
              @click="activeTab = 'structure'"
            >
              {{ t('workbench.tabStructure') }}
              <span v-if="parsedStructure" class="ml-1 text-xs tabular-nums text-[var(--sp-ink-subtle)]">
                ({{ parsedStructure.chunks?.length || 0 }})
              </span>
            </button>
          </div>

          <!-- Grounded Evidence Retrieval Summary Body -->
          <div v-if="activeTab === 'ask'" class="flex-1 min-h-0 overflow-y-auto p-3.5 space-y-3 bg-[var(--sp-bg)]" v-loading="asking">
            <div
              v-if="!askResult"
              class="sp-empty space-y-2"
            >
              <div class="text-sm font-semibold text-[var(--sp-ink)]">基于授权文档的证据检索摘要</div>
              <div>输入合规关键词或证书编号，系统通过三路混合检索提取原文摘要、日期角色与风险词，点击编号引文即可在右侧 PDF 高亮对应段落。</div>
            </div>

            <template v-else>
              <div
                class="sp-card sp-actions justify-between text-xs px-3 py-2 text-[var(--sp-ink-muted)]"
              >
                <div class="sp-actions">
                  <span
                    class="sp-pill"
                    :class="
                      askResult.retrieval_status === 'complete'
                        ? 'sp-pill-success'
                        : askResult.retrieval_status === 'failed'
                          ? 'sp-pill-danger'
                          : 'sp-pill-warning'
                    "
                  >
                    {{
                      askResult.retrieval_status === 'complete'
                        ? '覆盖完整'
                        : askResult.retrieval_status === 'failed'
                          ? '检索失败'
                          : '覆盖降级'
                    }}
                  </span>
                  <span class="sp-pill sp-pill-ai">离线检索摘要</span>
                </div>
                <span class="tabular-nums">锚定 {{ (askResult.citations || []).length }} 处原文</span>
              </div>

              <div
                v-if="(askResult as any).warnings && (askResult as any).warnings.length > 0"
                class="sp-notice sp-notice-warning space-y-1"
              >
                <div class="font-semibold">检索告警</div>
                <div v-for="(w, i) in (askResult as any).warnings" :key="i">{{ w }}</div>
              </div>

              <div
                v-if="(askResult as any).conflict_alerts && (askResult as any).conflict_alerts.length > 0"
                class="sp-notice sp-notice-danger space-y-1"
              >
                <div class="font-semibold">证据冲突</div>
                <div v-for="(ca, i) in (askResult as any).conflict_alerts" :key="i">{{ ca }}</div>
              </div>

              <div class="sp-card sp-evidence-summary p-4 space-y-3">
                <h2 class="m-0 text-sm font-semibold text-[var(--sp-ai)]">证据检索摘要</h2>
                <div class="flex flex-wrap items-center gap-1.5">
                  <span
                    v-for="d in (askResult.key_dates || []).slice(0, 4)"
                    :key="d"
                    class="sp-pill sp-pill-neutral tabular-nums"
                  >
                    {{ d }}
                  </span>
                  <span
                    v-for="id in (askResult.key_identifiers || []).slice(0, 3)"
                    :key="id"
                    class="sp-pill sp-pill-success sp-mono"
                  >
                    {{ id }}
                  </span>
                  <span
                    v-for="rk in (askResult.risk_signals || []).slice(0, 3)"
                    :key="rk"
                    class="sp-pill sp-pill-danger"
                  >
                    风险词: {{ rk }}
                  </span>
                </div>
                <div class="text-[13px] text-[var(--sp-ink)] whitespace-pre-line break-words leading-relaxed">
                  {{ askResult.answer }}
                </div>
              </div>

              <div v-if="(askResult.citations || []).length > 0" class="space-y-2">
                <div class="text-[11.5px] font-semibold text-[var(--sp-ink-muted)] px-1">
                  点击引文立即在右侧原件高亮定位
                </div>
                <button
                  v-for="cit in askResult.citations || []"
                  :key="cit.chunk_id"
                  type="button"
                  class="sp-card-interactive w-full text-left p-3 cursor-pointer"
                  :aria-pressed="selectedChunkId === cit.chunk_id"
                  @click="locateAskCitation(cit)"
                >
                  <div class="flex items-center justify-between gap-2 text-xs mb-1">
                    <span class="font-semibold text-[var(--sp-ink)] truncate">
                      <span class="sp-pill sp-pill-ai mr-1">#{{ cit.index }}</span>
                      {{ cit.original_filename }}
                    </span>
                    <span class="sp-pill sp-pill-info shrink-0">
                      {{ cit.page_no ? `第 ${cit.page_no} 页 →` : '定位 →' }}
                    </span>
                  </div>
                  <div class="text-xs text-[var(--sp-ink-muted)] line-clamp-3 leading-relaxed">
                    “{{ cit.excerpt }}”
                  </div>
                </button>
              </div>
            </template>
          </div>

          <!-- Tab Content -->
          <div v-else class="flex-1 min-h-0 overflow-y-auto p-3.5 space-y-2.5 bg-[var(--sp-bg)]">
            <template v-if="activeTab === 'search'">
              <div
                v-if="searchResult"
                class="sp-card sp-actions justify-between text-xs px-3 py-2 text-[var(--sp-ink-muted)]"
              >
                <span
                  class="sp-pill"
                  :class="searchResult.retrieval_status === 'complete' ? 'sp-pill-success' : 'sp-pill-warning'"
                >
                  {{ searchResult.retrieval_status === 'complete' ? '覆盖完整' : '覆盖受限' }}
                </span>
                <span class="tabular-nums">授权切片 {{ searchResult.authorized_chunk_count }} 条</span>
              </div>

              <div v-if="!searchResult" class="sp-empty leading-relaxed">
                {{ t('workbench.noHits') }}
              </div>
              <div
                v-else-if="!(searchResult.hits && searchResult.hits.length)"
                class="sp-empty"
              >
                当前项目授权范围内未找到匹配切片。
              </div>

              <button
                v-for="hit in searchResult?.hits || []"
                :key="hit.chunk_id"
                type="button"
                class="w-full text-left p-3.5 rounded-xl border transition-all cursor-pointer block"
                :class="
                  selectedChunkId === hit.chunk_id
                    ? 'border-[var(--sp-brand)] bg-[var(--sp-brand-soft)]/60 shadow-xs'
                    : 'border-[var(--sp-border)] bg-white hover:border-slate-300'
                "
                @click="selectHit(hit)"
              >
                <div class="flex items-center justify-between gap-2 mb-1.5">
                  <div class="font-medium text-xs text-[var(--sp-ink)] truncate">
                    {{ hit.original_filename }}
                    <span v-if="hit.provenance?.page" class="text-[var(--sp-brand)] ml-1 tabular-nums">
                      · 第 {{ hit.provenance.page }} 页
                    </span>
                  </div>
                  <span class="text-[11px] tabular-nums text-[var(--sp-ink-subtle)]">
                    匹配度 {{ (hit.rrf_score * 100).toFixed(1) }}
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
                    class="sp-pill sp-pill-neutral text-[11px] sp-mono"
                  >
                    {{ idVal }}
                  </span>
                </div>

                <p class="text-xs text-[var(--sp-ink-muted)] leading-relaxed m-0 line-clamp-3 whitespace-pre-wrap">
                  {{ hit.content }}
                </p>
              </button>
            </template>

            <template v-else>
              <div v-if="loadingStructure" class="text-center py-12 text-[var(--sp-ink-subtle)] text-xs">
                正在加载文档结构…
              </div>
              <div v-else-if="!parsedStructure" class="sp-empty">
                请先选择一份已关联到项目的证据文档。
              </div>
              <template v-else>
                <button
                  v-for="chunk in parsedStructure.chunks"
                  :key="chunk.chunk_id"
                  type="button"
                  class="w-full text-left p-3 rounded-lg border cursor-pointer transition-colors block"
                  :class="
                    selectedChunkId === chunk.chunk_id
                      ? 'border-[var(--sp-brand)] bg-[var(--sp-brand-soft)]/60'
                      : 'border-[var(--sp-border)] bg-white hover:border-slate-300'
                  "
                  @click="selectStructureChunk(chunk)"
                >
                  <div class="flex items-center justify-between text-[11px] text-[var(--sp-ink-subtle)] mb-1">
                    <span class="tabular-nums">
                      #{{ chunk.ordinal }}
                      <span v-if="chunk.provenance?.page" class="text-[var(--sp-brand)] ml-1">
                        · 第 {{ chunk.provenance.page }} 页
                      </span>
                    </span>
                    <span>{{ chunk.node_type }}</span>
                  </div>
                  <div class="text-xs text-[var(--sp-ink-muted)] whitespace-pre-wrap line-clamp-3">
                    {{ chunk.content }}
                  </div>
                </button>
              </template>
            </template>
          </div>
        </div>
      </template>

      <template #right>
        <PdfEvidenceViewer
          v-if="isPdfActive || !activeVersionId"
          ref="pdfViewerRef"
          :document-id="activeDocId"
          :version-id="activeVersionId"
          :filename="activeFilename"
          :highlight-provenance="highlightProvenance"
          :highlight-label="highlightLabel"
          :highlight-key="highlightKey"
        />
        <div v-else class="flex flex-col h-full sp-card overflow-hidden">
          <div class="px-4 py-3 border-b border-[var(--sp-border)] bg-[var(--sp-surface-subtle)] flex items-center justify-between">
            <div class="font-semibold text-sm text-[var(--sp-ink)] min-w-0 truncate" :title="activeFilename">{{ activeFilename }}</div>
            <span class="sp-pill sp-pill-info">{{ parsedStructure?.parse_status || 'pending' }}</span>
          </div>
          <div class="flex-1 overflow-auto p-4 space-y-4">
            <div v-if="!(parsedStructure?.tables && parsedStructure.tables.length)" class="text-xs text-[var(--sp-ink-subtle)] py-10 text-center">
              暂无结构化表格，可在左侧「文档结构」查看正文切片。
            </div>
            <div
              v-for="(tbl, tIdx) in parsedStructure?.tables || []"
              :key="String(tbl.table_id || tIdx)"
              class="border border-[var(--sp-border)] rounded-lg overflow-hidden"
            >
              <div class="px-3 py-2 bg-slate-50 text-xs font-semibold text-[var(--sp-ink)] flex justify-between">
                <span>{{ tbl.title || tbl.sheet_name || tbl.table_id }}</span>
                <span class="tabular-nums text-[var(--sp-ink-subtle)]">{{ tbl.row_count }} × {{ tbl.col_count }}</span>
              </div>
              <pre class="p-3 m-0 text-xs overflow-auto bg-white text-[var(--sp-ink-muted)] sp-mono leading-relaxed">{{ tbl.markdown_preview }}</pre>
            </div>
          </div>
        </div>
      </template>
    </SplitPane>
  </div>
</template>

<style scoped>
.sp-evidence-summary {
  border-inline-start: 3px solid var(--sp-ai-border);
}
</style>
