<script setup lang="ts">
/**
 * Flagship Split-Screen HITL Approval & PDF Evidence Workbench:
 * - Draggable 42:58 SplitPane with ratio memory & narrow-screen tabs
 * - SVG Deterministic Risk Score Ring + SoD Guard + Cross-Doc Conflict Callout
 * - Accessible <button> citation links with J/K keyboard review & auto-center highlight
 * - Inline OCR Visual Confirmation Modal calling /confirm-visual-review
 * - Full-width sticky bottom decision dock (NO default-selected Approve + confirmation modal)
 */
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  apiFetch,
  subscribeRunStream,
  type ApprovalDetailResponse,
  type ApprovalQueueItem,
} from '../api/client'
import PdfEvidenceViewer, { type PdfOverlayProvenance } from '../components/PdfEvidenceViewer.vue'
import SplitPane from '../components/SplitPane.vue'

type ApprovalFinding = NonNullable<ApprovalDetailResponse['findings']>[number]
type ApprovalCitation = NonNullable<ApprovalFinding['citations']>[number]

interface FlatCitationEntry {
  finding: ApprovalFinding
  citation: ApprovalCitation
}

const route = useRoute()
const router = useRouter()

const splitPaneRef = ref<InstanceType<typeof SplitPane> | null>(null)
const pdfViewerRef = ref<InstanceType<typeof PdfEvidenceViewer> | null>(null)

const queue = ref<ApprovalQueueItem[]>([])
const selectedApprovalId = ref('')
const detail = ref<ApprovalDetailResponse | null>(null)
const loadingQueue = ref(false)
const loadingDetail = ref(false)
const queueError = ref('')

// Right-pane live PDF viewer state
const activeCitationId = ref<string | null>(null)
const activeDocId = ref<string | null>(null)
const activeVersionId = ref<string | null>(null)
const activeFilename = ref<string>('')
const highlightProvenance = ref<PdfOverlayProvenance | null>(null)
const highlightLabel = ref<string>('')
const highlightKey = ref(0)

// Decision dock & confirmation dialog (never defaults to Approve!)
const comment = ref('')
const confirmDialogOpen = ref(false)
const pendingDecision = ref<'approve' | 'reject' | null>(null)
const submitting = ref(false)
const decisionBanner = ref<{ kind: 'recorded' | 'issued'; text: string; projectId?: string; runId?: string } | null>(null)
let issuanceStreamCtrl: AbortController | null = null

function stopIssuanceStream() {
  if (issuanceStreamCtrl) {
    issuanceStreamCtrl.abort()
    issuanceStreamCtrl = null
  }
}

onBeforeUnmount(stopIssuanceStream)

// OCR Visual Review Confirmation Modal
const ocrDialogOpen = ref(false)
const ocrTargetFinding = ref<ApprovalFinding | null>(null)
const ocrTargetCitation = ref<ApprovalCitation | null>(null)
const ocrForm = ref({
  confirmed_verdict: 'pass' as 'pass' | 'fail' | 'partial' | 'needs_review',
  confirmed_severity: 'major' as 'critical' | 'major' | 'minor' | 'observation',
  notes: '',
})
const ocrSubmitting = ref(false)

const flatCitations = computed<FlatCitationEntry[]>(() => {
  const list: FlatCitationEntry[] = []
  for (const f of detail.value?.findings || []) {
    for (const c of f.citations || []) {
      list.push({ finding: f, citation: c })
    }
  }
  return list
})

const scoreNumeric = computed(() => {
  const raw = detail.value?.overall_score
  const n = raw !== null && raw !== undefined ? Number(raw) : 0
  return Number.isNaN(n) ? 0 : Math.max(0, Math.min(100, n))
})

const ringCircumference = 2 * Math.PI * 18
const ringDashOffset = computed(() => ringCircumference * (1 - scoreNumeric.value / 100))

const ringStrokeColor = computed(() => {
  const tier = detail.value?.risk_tier
  if (tier === 'low') return '#087a5d'
  if (tier === 'medium') return '#d97706'
  return '#b42318'
})

function statusLabel(st: string | null | undefined): string {
  const map: Record<string, string> = {
    pending: '待人工审批',
    decided: '已审批',
    invalidated: '已作废',
    pass: '通过',
    fail: '不通过',
    partial: '部分符合',
    needs_review: '待人工复核',
    verified: '引文已验',
    rejected: '引文驳回',
    needs_visual_review: '待视觉核对',
    low: '低风险',
    medium: '中风险',
    high: '高风险',
    critical: '极高风险',
    approve: '批准签发',
    reject: '驳回重审',
  }
  return st ? map[st] || st : '—'
}

function pillClass(st: string | null | undefined): string {
  if (!st) return 'sp-pill-neutral'
  if (['pass', 'verified', 'decided', 'low', 'approve'].includes(st)) return 'sp-pill-success'
  if (['pending', 'needs_review', 'needs_visual_review', 'partial', 'medium'].includes(st)) {
    return 'sp-pill-warning'
  }
  if (['fail', 'rejected', 'high', 'critical', 'reject'].includes(st)) return 'sp-pill-danger'
  return 'sp-pill-neutral'
}

async function loadQueue(preferredId?: string) {
  loadingQueue.value = true
  queueError.value = ''
  try {
    queue.value = await apiFetch<ApprovalQueueItem[]>('/api/v1/approvals')
    const qId = preferredId || (typeof route.query.approvalId === 'string' ? route.query.approvalId : '')
    if (qId && queue.value.some((a) => a.approval_id === qId)) {
      selectedApprovalId.value = qId
    } else if (selectedApprovalId.value && queue.value.some((a) => a.approval_id === selectedApprovalId.value)) {
      // Keep current selection
    } else if (queue.value.length > 0) {
      const firstPending = queue.value.find((a) => a.status === 'pending')
      selectedApprovalId.value = (firstPending || queue.value[0]).approval_id
    } else {
      selectedApprovalId.value = ''
      detail.value = null
    }
    if (selectedApprovalId.value) {
      await loadDetail(selectedApprovalId.value)
    }
  } catch (err) {
    queueError.value = err instanceof Error ? err.message : '审批队列加载失败'
  } finally {
    loadingQueue.value = false
  }
}

async function loadDetail(approvalId: string) {
  selectedApprovalId.value = approvalId
  loadingDetail.value = true
  try {
    detail.value = await apiFetch<ApprovalDetailResponse>(`/api/v1/approvals/${approvalId}`)
    const firstPdf = flatCitations.value.find(
      (item) => !item.citation.redacted && item.citation.original_filename.toLowerCase().endsWith('.pdf'),
    )
    if (firstPdf) {
      jumpToCitation(firstPdf.finding, firstPdf.citation, false)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '审批包详情加载失败')
  } finally {
    loadingDetail.value = false
  }
}

function jumpToCitation(finding: ApprovalFinding, cit: ApprovalCitation, switchNarrowTab = true) {
  if (cit.redacted) {
    ElMessage.warning('该证据文档已从项目撤销，无法展示原文。')
    return
  }
  activeCitationId.value = cit.citation_id
  activeDocId.value = cit.document_id
  activeVersionId.value = cit.document_version_id
  activeFilename.value = cit.original_filename
  highlightProvenance.value = (cit.anchor_json as unknown as PdfOverlayProvenance) || null
  highlightLabel.value = `${finding.item_code} · 原文已核验`
  highlightKey.value += 1
  if (switchNarrowTab) {
    splitPaneRef.value?.showRightTab()
  }
}

function openDecisionConfirm(action: 'approve' | 'reject') {
  if (!detail.value || detail.value.status !== 'pending' || !detail.value.can_current_user_approve) return
  pendingDecision.value = action
  confirmDialogOpen.value = true
}

async function submitConfirmedDecision() {
  if (!detail.value || !pendingDecision.value) return
  submitting.value = true
  const action = pendingDecision.value
  const targetRunId = detail.value.run_id
  try {
    await apiFetch(`/api/v1/approvals/${detail.value.approval_id}/decision`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Idempotency-Key': `hitl-${detail.value.approval_id}-${action}-${Date.now()}`,
      },
      body: JSON.stringify({
        decision: action,
        content_digest_hex: detail.value.content_digest_hex,
        comment: comment.value.trim(),
        edits: [],
      }),
    })
    confirmDialogOpen.value = false
    comment.value = ''
    decisionBanner.value = {
      kind: 'recorded',
      text:
        action === 'approve'
          ? '审批决策已写入不可变账本，后台正在恢复流程并签发正式报告…'
          : '驳回决策已记录，后台正在启动新一轮复评与审批周期…',
    }
    ElMessage.success(action === 'approve' ? '决策已记录，正在签发报告' : '已驳回并排期重评')
    await loadQueue(detail.value.approval_id)

    // Subscribe to durable Run SSE stream until formal report issuance completes
    if (action === 'approve') {
      stopIssuanceStream()
      const targetProjectId = detail.value.project_id
      const checkIssued = async () => {
        try {
          const run = await apiFetch<{ status: string; report_ids?: string[] }>(`/api/v1/runs/${targetRunId}`)
          if (run.status === 'completed' && run.report_ids && run.report_ids.length > 0) {
            decisionBanner.value = {
              kind: 'issued',
              text: `正式审计报告已签发归档（报告 ID：${run.report_ids[0].slice(0, 8)}…）。`,
              projectId: targetProjectId,
              runId: targetRunId,
            }
            stopIssuanceStream()
            return true
          }
        } catch {
          // Non-fatal check
        }
        return false
      }
      if (!(await checkIssued())) {
        issuanceStreamCtrl = subscribeRunStream(
          targetRunId,
          (ev) => {
            if (ev.event === 'run_completed') {
              void checkIssued()
            } else if (ev.event === 'run_failed' || ev.status === 'failed') {
              decisionBanner.value = {
                kind: 'recorded',
                text: '报告签发任务执行异常，请前往「审计任务」页面查看详情。',
                projectId: targetProjectId,
                runId: targetRunId,
              }
              stopIssuanceStream()
            }
          },
          () => {
            void checkIssued()
          },
          ['run_completed', 'run_failed', 'failed', 'cancelled'],
        )
      }
    }
  } catch (err) {
    // Preserve reviewer comment on error so nothing is lost
    ElMessage.error(err instanceof Error ? err.message : '决策提交失败')
  } finally {
    submitting.value = false
  }
}

function openOcrConfirmModal(finding: ApprovalFinding) {
  const ocrCit = (finding.citations || []).find((c) => c.citation_kind === 'ocr_region') || finding.citations?.[0] || null
  if (!ocrCit) {
    ElMessage.warning('该检查项缺少可核对的 OCR 原文坐标。')
    return
  }
  jumpToCitation(finding, ocrCit, false)
  ocrTargetFinding.value = finding
  ocrTargetCitation.value = ocrCit
  ocrForm.value = {
    confirmed_verdict: (finding.final_verdict as 'pass' | 'fail' | 'partial' | 'needs_review') || 'pass',
    confirmed_severity: (finding.final_severity as 'critical' | 'major' | 'minor' | 'observation') || 'major',
    notes: '',
  }
  ocrDialogOpen.value = true
}

async function submitOcrVisualConfirm() {
  if (!detail.value || !ocrTargetFinding.value || !ocrTargetCitation.value) return
  if (ocrForm.value.notes.trim().length < 3) {
    ElMessage.warning('请填写至少 3 个字的视觉核对说明。')
    return
  }
  ocrSubmitting.value = true
  try {
    const anchor = (ocrTargetCitation.value.anchor_json || {}) as {
      page?: number
      regions?: { bbox?: number[] }[]
    }
    const bbox = anchor.regions?.[0]?.bbox || [0, 0, 100, 40]
    const res = await apiFetch<{ new_approval_id?: string }>(
      `/api/v1/runs/${detail.value.run_id}/findings/${ocrTargetFinding.value.finding_id}/confirm-visual-review`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          document_version_id: ocrTargetCitation.value.document_version_id,
          page: anchor.page || 1,
          bbox,
          confirmed_verdict: ocrForm.value.confirmed_verdict,
          confirmed_severity: ocrForm.value.confirmed_severity,
          notes: ocrForm.value.notes.trim(),
        }),
      },
    )
    ocrDialogOpen.value = false
    ElMessage.success('OCR 视觉核对已确认，已自动刷新最新审批包版本与摘要。')
    await loadQueue(res.new_approval_id || undefined)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'OCR 视觉核对提交失败')
  } finally {
    ocrSubmitting.value = false
  }
}

function handleKeyboardShortcuts(e: KeyboardEvent) {
  if (e.isComposing || confirmDialogOpen.value || ocrDialogOpen.value) return
  const tag = (e.target as HTMLElement | null)?.tagName?.toLowerCase()
  if (tag === 'input' || tag === 'textarea' || tag === 'select' || (e.target as HTMLElement | null)?.isContentEditable) {
    return
  }
  if ((e.key === 'j' || e.key === 'J' || e.key === 'k' || e.key === 'K') && flatCitations.value.length > 0) {
    e.preventDefault()
    const idx = flatCitations.value.findIndex((x) => x.citation.citation_id === activeCitationId.value)
    const delta = e.key === 'j' || e.key === 'J' ? 1 : -1
    const nextIdx = idx === -1 ? 0 : (idx + delta + flatCitations.value.length) % flatCitations.value.length
    const next = flatCitations.value[nextIdx]
    jumpToCitation(next.finding, next.citation, false)
  }
}

function onSplitDragEnd() {
  void pdfViewerRef.value?.fitToWidth()
}

watch(
  () => route.query.approvalId,
  (val) => {
    if (typeof val === 'string' && val && val !== selectedApprovalId.value) {
      void loadDetail(val)
    }
  },
)

onMounted(() => {
  void loadQueue()
  window.addEventListener('keydown', handleKeyboardShortcuts)
})

onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeyboardShortcuts)
})
</script>

<template>
  <div class="sp-split-page">
    <header class="sp-context-bar sp-actions justify-between">
      <div>
        <h1 class="text-sm font-semibold m-0">双屏审批中心</h1>
        <p class="text-xs text-[var(--sp-ink-muted)] m-0">并排核对检查项与引证，签批审查结果。</p>
      </div>
      <div class="sp-actions">
        <el-select
          v-model="selectedApprovalId"
          placeholder="选择待审审计包"
          class="sp-context-select sp-context-select-wide"
          @change="(id: string) => loadDetail(id)"
        >
          <el-option
            v-for="item in queue"
            :key="item.approval_id"
            :label="`[${statusLabel(item.status)}] ${item.project_title} · ${item.supplier_name}（版本 #${item.gate_revision}）`"
            :value="item.approval_id"
          />
        </el-select>
        <el-button size="small" plain :loading="loadingQueue" @click="loadQueue()">刷新</el-button>
      </div>

      <div v-if="detail" class="sp-actions">
        <span
          class="hidden md:inline-flex items-center px-2 py-0.5 rounded-md bg-slate-100 border border-slate-200 text-[11px] text-[var(--sp-ink-muted)] sp-mono"
          :title="detail.content_digest_hex"
        >
          SHA256: {{ detail.content_digest_hex.slice(0, 10) }}…
        </span>
        <span class="sp-pill" :class="pillClass(detail.status)">
          {{ statusLabel(detail.status) }}
        </span>
      </div>
    </header>

    <!-- Decision Status Feedback Strip -->
    <div
      v-if="decisionBanner"
      class="px-5 py-2 text-xs font-medium border-b sp-actions justify-between shrink-0"
      :class="
        decisionBanner.kind === 'issued'
          ? 'bg-emerald-50 text-emerald-800 border-emerald-200'
          : 'bg-blue-50 text-blue-800 border-blue-200'
      "
    >
      <span>{{ decisionBanner.text }}</span>
      <el-button
        v-if="detail"
        size="small"
        text
        type="primary"
        @click="router.push('/runs')"
      >
        查看审计任务 →
      </el-button>
    </div>

    <!-- Error Fallback -->
    <div v-if="queueError" class="m-5 sp-card p-6 text-center space-y-3">
      <div class="text-sm font-medium text-[var(--sp-danger)]">{{ queueError }}</div>
      <el-button size="small" plain @click="loadQueue()">重试加载</el-button>
    </div>

    <!-- Main 42:58 Draggable Split-Screen Workspace -->
    <SplitPane
      v-else
      ref="splitPaneRef"
      storage-key="sp_split_approvals_v1"
      :default-ratio="42"
      :min-left-px="360"
      :min-right-px="460"
      left-label="检查项与引文"
      right-label="PDF 原文证据"
      @drag-end="onSplitDragEnd"
    >
      <template #left>
        <div class="flex-1 min-h-0 flex flex-col sp-card overflow-hidden" v-loading="loadingDetail">
          <div
            v-if="!detail"
            class="flex-1 flex flex-col items-center justify-center p-10 text-center space-y-3"
          >
            <div class="text-sm font-medium text-[var(--sp-ink)]">暂无待审批审计包</div>
            <p class="text-xs text-[var(--sp-ink-subtle)] max-w-xs m-0">
              在「审计任务」发起审计并完成逐项校验后，冻结审批包将自动进入此队列。
            </p>
            <el-button size="small" type="primary" plain @click="router.push('/runs')">
              前往发起审计任务
            </el-button>
          </div>

          <template v-else>
            <!-- Score Ring + SoD Governance Summary -->
            <div class="p-4 border-b border-[var(--sp-border)] bg-white space-y-3 shrink-0">
              <div class="flex items-center justify-between gap-3">
                <div class="flex items-center gap-3 min-w-0">
                  <!-- Deterministic Risk Score Ring -->
                  <div class="relative w-11 h-11 shrink-0">
                    <svg class="w-11 h-11 -rotate-90" viewBox="0 0 44 44">
                      <circle cx="22" cy="22" r="18" fill="none" stroke="#e2e8f0" stroke-width="4" />
                      <circle
                        cx="22"
                        cy="22"
                        r="18"
                        fill="none"
                        :stroke="ringStrokeColor"
                        stroke-width="4"
                        stroke-linecap="round"
                        :stroke-dasharray="ringCircumference"
                        :stroke-dashoffset="ringDashOffset"
                      />
                    </svg>
                    <span
                      class="absolute inset-0 flex items-center justify-center text-[11px] font-bold tabular-nums text-[var(--sp-ink)]"
                    >
                      {{ detail.overall_score ?? '-' }}
                    </span>
                  </div>
                  <div class="min-w-0">
                    <div class="text-sm font-semibold text-[var(--sp-ink)] truncate">
                      {{ detail.project_title }}
                    </div>
                    <div class="text-xs text-[var(--sp-ink-muted)] flex items-center gap-1.5 mt-0.5">
                      <span class="truncate">{{ detail.supplier_name }}</span>
                      <span>·</span>
                      <span class="tabular-nums">版本 #{{ detail.gate_revision }}</span>
                      <span v-if="detail.risk_tier" class="sp-pill" :class="pillClass(detail.risk_tier)">
                        {{ statusLabel(detail.risk_tier) }}
                      </span>
                    </div>
                  </div>
                </div>

                <!-- SoD Compliance Pill -->
                <span
                  v-if="detail.status === 'pending'"
                  class="sp-pill shrink-0"
                  :class="detail.can_current_user_approve ? 'sp-pill-success' : 'sp-pill-danger'"
                >
                  {{ detail.can_current_user_approve ? '独立复核合规' : '职责分离拦截' }}
                </span>
              </div>

              <!-- SoD Block Callout -->
              <div
                v-if="!detail.can_current_user_approve && detail.status === 'pending'"
                class="sp-notice sp-notice-danger leading-relaxed"
              >
                <strong>职责分离（SoD）阻断：</strong>{{ detail.sod_block_reason }}。请切换独立复核员账号登录完成审批签发。
              </div>

              <!-- Cross-Document Consistency Conflict Banner -->
              <div
                v-if="detail.consistency_warnings && detail.consistency_warnings.length > 0"
                class="sp-notice sp-notice-warning space-y-1"
              >
                <div class="font-semibold flex items-center gap-1.5">
                  <span>跨文档一致性冲突告警（{{ detail.consistency_warnings.length }}）</span>
                </div>
                <div v-for="(w, idx) in detail.consistency_warnings" :key="idx" class="leading-snug">
                  • {{ w }}
                </div>
              </div>
            </div>

            <!-- Scrollable Findings & Clickable Citation Buttons -->
            <div class="flex-1 overflow-y-auto p-3.5 space-y-3 bg-[var(--sp-bg)]">
              <div
                v-for="f in detail.findings || []"
                :key="f.finding_id"
                class="p-3.5 rounded-xl bg-white border border-[var(--sp-border)] space-y-2.5"
              >
                <div class="flex items-start justify-between gap-2">
                  <div class="min-w-0">
                    <div class="text-[13px] font-semibold text-[var(--sp-ink)] leading-snug">
                      <span class="sp-mono text-xs text-[var(--sp-brand)] mr-1.5">{{ f.item_code }}</span>
                      <span>{{ f.item_title }}</span>
                    </div>
                  </div>
                  <div class="flex items-center gap-1.5 shrink-0 flex-wrap justify-end">
                    <span class="sp-pill" :class="pillClass(f.final_verdict)">
                      {{ statusLabel(f.final_verdict) }}
                    </span>
                    <span class="sp-pill" :class="pillClass(f.citation_verification_status)">
                      {{ statusLabel(f.citation_verification_status) }}
                    </span>
                  </div>
                </div>

                <p class="text-xs text-[var(--sp-ink-muted)] m-0 leading-relaxed">{{ f.summary }}</p>

                <!-- OCR Visual Review Action (if flagged and unconfirmed) -->
                <div
                  v-if="f.citation_verification_status === 'needs_visual_review' && !f.visual_review_confirmed_by && detail.status === 'pending'"
                  class="flex items-center justify-between gap-2 px-2.5 py-2 rounded-lg bg-amber-50 border border-amber-200 text-xs text-amber-900"
                >
                  <span>该检查项含待核对 OCR 证据，确认原图前将保持“待复核”。</span>
                  <el-button size="small" type="warning" plain @click="openOcrConfirmModal(f)">
                    视觉核对 OCR
                  </el-button>
                </div>

                <!-- Accessible Clickable Citation Buttons -->
                <div v-if="f.citations && f.citations.length > 0" class="space-y-1.5">
                  <button
                    v-for="cit in f.citations"
                    :key="cit.citation_id"
                    type="button"
                    class="w-full text-left p-2.5 rounded-lg border cursor-pointer transition-all block"
                    :class="
                      activeCitationId === cit.citation_id
                        ? 'border-[var(--sp-brand)] bg-[var(--sp-brand-soft)]/70 shadow-xs'
                        : 'border-[var(--sp-border)] bg-[var(--sp-surface-subtle)] hover:border-slate-300 hover:bg-white'
                    "
                    @click="jumpToCitation(f, cit)"
                  >
                    <div class="flex items-center justify-between gap-2 text-[11px] mb-1">
                      <span class="font-medium text-[var(--sp-ink)] truncate">
                        {{ cit.original_filename }}
                        <span v-if="cit.anchor_json?.page" class="text-[var(--sp-brand)] ml-1 tabular-nums">
                          · 第 {{ cit.anchor_json.page }} 页
                        </span>
                      </span>
                      <span
                        class="shrink-0 font-medium"
                        :class="
                          activeCitationId === cit.citation_id
                            ? 'text-[var(--sp-brand)]'
                            : 'text-[var(--sp-ink-subtle)]'
                        "
                      >
                        {{ cit.redacted ? '已撤回' : '定位原文 →' }}
                      </span>
                    </div>
                    <div v-if="!cit.redacted" class="text-xs text-[var(--sp-ink-muted)] line-clamp-2 leading-relaxed">
                      “{{ cit.server_excerpt }}”
                    </div>
                  </button>
                </div>
              </div>
            </div>
          </template>
        </div>
      </template>

      <template #right>
        <PdfEvidenceViewer
          ref="pdfViewerRef"
          :document-id="activeDocId"
          :version-id="activeVersionId"
          :filename="activeFilename"
          :highlight-provenance="highlightProvenance"
          :highlight-label="highlightLabel"
          :highlight-key="highlightKey"
        />
      </template>
    </SplitPane>

    <!-- Cross-Pane Sticky Bottom Decision Dock (68px, NO default-selected Approve!) -->
    <footer
      v-if="detail"
      class="h-[68px] shrink-0 bg-white border-t border-[var(--sp-border)] px-5 flex items-center justify-between gap-4 shadow-[0_-2px_10px_rgba(15,23,42,0.04)]"
    >
      <div class="flex items-center gap-3 min-w-0">
        <span class="text-xs font-semibold text-[var(--sp-ink)] tabular-nums shrink-0">
          审批版本 #{{ detail.gate_revision }}
        </span>
        <span class="text-xs text-slate-300">|</span>
        <span
          v-if="detail.status === 'pending' && !detail.can_current_user_approve"
          class="text-xs text-[var(--sp-danger)] font-medium truncate"
        >
          {{ detail.sod_block_reason }}
        </span>
        <span
          v-else-if="detail.status === 'pending'"
          class="text-xs text-[var(--sp-ink-subtle)] hidden sm:inline truncate"
        >
          快捷键：J / K 切换引文 · 原文聚焦时 PageUp / PageDown 翻页
        </span>
        <span v-else-if="detail.decision" class="text-xs text-[var(--sp-success)] font-medium truncate">
          已由复核人提交「{{ statusLabel(String(detail.decision.decision)) }}」
          <template v-if="detail.decision.comment"> · {{ detail.decision.comment }}</template>
        </span>
        <span v-else class="text-xs text-[var(--sp-ink-subtle)]">
          当前审批包状态：{{ statusLabel(detail.status) }}
        </span>
      </div>

      <div v-if="detail.status === 'pending'" class="flex items-center gap-2.5 shrink-0">
        <el-button
          plain
          type="danger"
          :disabled="!detail.can_current_user_approve || submitting"
          @click="openDecisionConfirm('reject')"
        >
          驳回重审
        </el-button>
        <el-button
          type="primary"
          :disabled="!detail.can_current_user_approve || submitting"
          @click="openDecisionConfirm('approve')"
        >
          批准签发
        </el-button>
      </div>
    </footer>

    <!-- Explicit Decision Confirmation Modal (Prevents Accidental One-Click Sign-Off) -->
    <el-dialog
      v-model="confirmDialogOpen"
      :title="pendingDecision === 'approve' ? '确认批准并签发正式报告' : '确认驳回并触发重新评估'"
      width="480px"
    >
      <div v-if="detail" class="space-y-4">
        <div class="p-3 rounded-lg bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] text-xs space-y-1">
          <div class="font-medium text-[var(--sp-ink)]">
            {{ detail.project_title }} · 版本 #{{ detail.gate_revision }}
          </div>
          <div class="text-[var(--sp-ink-muted)] tabular-nums">
            确定性风险分：<strong>{{ detail.overall_score ?? '-' }}</strong>（{{ statusLabel(detail.risk_tier) }}）
          </div>
          <div class="text-[var(--sp-ink-subtle)] sp-mono">
            包摘要 SHA-256：{{ detail.content_digest_hex.slice(0, 16) }}…
          </div>
        </div>

        <el-form label-position="top">
          <el-form-item label="复核意见与签发说明">
            <el-input
              v-model="comment"
              type="textarea"
              :rows="3"
              :placeholder="
                pendingDecision === 'approve'
                  ? '输入复核确认依据（可选，例如：已逐项核对 ISO 证书原件与冲突说明）'
                  : '说明驳回原因与需补充核查的重点项...'
              "
            />
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <el-button @click="confirmDialogOpen = false" :disabled="submitting">取消</el-button>
        <el-button
          :type="pendingDecision === 'approve' ? 'primary' : 'danger'"
          :loading="submitting"
          @click="submitConfirmedDecision"
        >
          {{ pendingDecision === 'approve' ? '确认批准并签发' : '确认驳回重审' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- OCR Visual Review Confirmation Dialog -->
    <el-dialog v-model="ocrDialogOpen" title="OCR 原文视觉核对确认" width="540px">
      <div v-if="ocrTargetFinding && ocrTargetCitation" class="space-y-4">
        <div class="p-3 rounded-lg bg-amber-50 border border-amber-200 text-xs text-amber-900 space-y-1">
          <div class="font-semibold">
            {{ ocrTargetFinding.item_code }} · {{ ocrTargetFinding.item_title }}
          </div>
          <div>
            原文件：{{ ocrTargetCitation.original_filename }}
            <span v-if="ocrTargetCitation.anchor_json?.page">
              · 第 {{ ocrTargetCitation.anchor_json.page }} 页
            </span>
          </div>
        </div>

        <div class="p-3 rounded-lg bg-slate-50 border border-slate-200 text-xs">
          <div class="text-[11px] font-medium text-slate-500 mb-1">OCR 识别文本摘录（请对照右侧高亮原图核对）</div>
          <div class="text-slate-800 leading-relaxed whitespace-pre-wrap">{{ ocrTargetCitation.server_excerpt }}</div>
        </div>

        <el-form label-position="top">
          <div class="grid grid-cols-2 gap-3">
            <el-form-item label="核对后结论">
              <el-select v-model="ocrForm.confirmed_verdict" class="w-full">
                <el-option value="pass" label="通过 (pass)" />
                <el-option value="fail" label="不通过 (fail)" />
                <el-option value="partial" label="部分符合 (partial)" />
                <el-option value="needs_review" label="维持待复核" />
              </el-select>
            </el-form-item>
            <el-form-item label="风险级别">
              <el-select v-model="ocrForm.confirmed_severity" class="w-full">
                <el-option value="critical" label="极高 (critical)" />
                <el-option value="major" label="主要 (major)" />
                <el-option value="minor" label="次要 (minor)" />
                <el-option value="observation" label="观察项" />
              </el-select>
            </el-form-item>
          </div>
          <el-form-item label="视觉核对记录" required>
            <el-input
              v-model="ocrForm.notes"
              type="textarea"
              :rows="2"
              placeholder="例如：已核对原件印章与日期 2027-12-31，确认无 OCR 字符误识。"
            />
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <el-button @click="ocrDialogOpen = false" :disabled="ocrSubmitting">取消</el-button>
        <el-button type="primary" :loading="ocrSubmitting" @click="submitOcrVisualConfirm">
          提交视觉核对并更新审批包
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
