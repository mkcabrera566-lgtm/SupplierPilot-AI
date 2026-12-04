<script setup lang="ts">
/**
 * Split-Screen HITL Approval Workbench with Person-Level SoD & Live PDF Citation Highlighting
 * (ADR-006, ADR-007, ADR-010, ADR-011).
 */
import { ElMessage } from 'element-plus'
import { onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import {
  apiFetch,
  type ApprovalDetailResponse,
  type ApprovalQueueItem,
} from '../api/client'
import PdfEvidenceViewer, { type PdfOverlayProvenance } from '../components/PdfEvidenceViewer.vue'

const route = useRoute()

const queue = ref<ApprovalQueueItem[]>([])
const selectedApprovalId = ref('')
const detail = ref<ApprovalDetailResponse | null>(null)
const loadingQueue = ref(false)
const loadingDetail = ref(false)
const submitting = ref(false)

const decisionType = ref<'approve' | 'reject'>('approve')
const comment = ref('')

// Right-pane live PDF.js viewer state
const activeDocId = ref<string | null>(null)
const activeVersionId = ref<string | null>(null)
const activeFilename = ref<string>('')
const highlightProvenance = ref<PdfOverlayProvenance | null>(null)
const highlightKey = ref(0)

async function loadQueue() {
  loadingQueue.value = true
  try {
    queue.value = await apiFetch<ApprovalQueueItem[]>('/api/v1/approvals')
    const qId = typeof route.query.approvalId === 'string' ? route.query.approvalId : ''
    if (qId && queue.value.some((a) => a.approval_id === qId)) {
      selectedApprovalId.value = qId
    } else if (!selectedApprovalId.value && queue.value.length > 0) {
      selectedApprovalId.value = queue.value[0].approval_id
    }
    if (selectedApprovalId.value) {
      await loadDetail(selectedApprovalId.value)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Failed to load approval queue')
  } finally {
    loadingQueue.value = false
  }
}

async function loadDetail(approvalId: string) {
  selectedApprovalId.value = approvalId
  loadingDetail.value = true
  try {
    detail.value = await apiFetch<ApprovalDetailResponse>(`/api/v1/approvals/${approvalId}`)
    // Automatically open first PDF citation in the right-hand evidence viewer
    const firstCit = detail.value.findings
      ?.flatMap((f) => f.citations || [])
      .find((c) => c.original_filename.toLowerCase().endsWith('.pdf'))
    if (firstCit) {
      jumpToCitation(firstCit)
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Failed to load approval detail')
  } finally {
    loadingDetail.value = false
  }
}

function jumpToCitation(
  cit: NonNullable<NonNullable<ApprovalDetailResponse['findings']>[number]['citations']>[number],
) {
  activeDocId.value = cit.document_id
  activeVersionId.value = cit.document_version_id
  activeFilename.value = cit.original_filename
  highlightProvenance.value = (cit.anchor_json as unknown as PdfOverlayProvenance) || null
  highlightKey.value += 1
}

async function submitDecision() {
  if (!detail.value) return
  submitting.value = true
  try {
    await apiFetch(`/api/v1/approvals/${detail.value.approval_id}/decision`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Idempotency-Key': `hitl-${detail.value.approval_id}-${Date.now()}`,
      },
      body: JSON.stringify({
        decision: decisionType.value,
        content_digest_hex: detail.value.content_digest_hex,
        comment: comment.value.trim(),
        edits: [],
      }),
    })
    ElMessage.success('审批决策已原子写入不可变账本，正在通过 Outbox 恢复 LangGraph 签发报告！')
    comment.value = ''
    await loadQueue()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Decision submission failed')
  } finally {
    submitting.value = false
  }
}

function pillClass(st: string | null | undefined): string {
  if (!st) return 'sp-pill-neutral'
  if (['pass', 'verified', 'decided', 'low'].includes(st)) return 'sp-pill-success'
  if (['pending', 'needs_review', 'needs_visual_review', 'partial', 'medium'].includes(st)) {
    return 'sp-pill-warning'
  }
  if (['fail', 'rejected', 'high', 'critical'].includes(st)) return 'sp-pill-danger'
  return 'sp-pill-info'
}

watch(
  () => route.query.approvalId,
  (val) => {
    if (typeof val === 'string' && val) {
      void loadDetail(val)
    }
  },
)

onMounted(loadQueue)
</script>

<template>
  <div class="flex flex-col h-[calc(100vh-56px)] bg-slate-50">
    <!-- Top Approval Context Bar -->
    <div class="px-5 py-3 bg-white border-b border-slate-200 flex flex-wrap items-center justify-between gap-3">
      <div class="flex items-center gap-3">
        <el-select
          v-model="selectedApprovalId"
          placeholder="选择待审 HITL 审批包"
          style="width: 340px"
          @change="(id: string) => loadDetail(id)"
        >
          <el-option
            v-for="item in queue"
            :key="item.approval_id"
            :label="`[${item.status}] ${item.project_title} · ${item.supplier_name} (rev ${item.gate_revision})`"
            :value="item.approval_id"
          />
        </el-select>
        <el-button plain :loading="loadingQueue" @click="loadQueue">刷新审批队列</el-button>
      </div>
      <div v-if="detail" class="flex items-center gap-2 text-xs text-slate-500">
        <span class="font-mono">Digest: {{ detail.content_digest_hex.slice(0, 12) }}…</span>
        <span class="sp-pill" :class="pillClass(detail.status)">{{ detail.status }}</span>
      </div>
    </div>

    <!-- Split-Screen Approval Workbench -->
    <div class="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-12 gap-4 p-4">
      <!-- Left Pane (6 cols): Findings, 4D Status, Citations & SoD Decision Panel -->
      <div class="lg:col-span-6 flex flex-col min-h-0 sp-card overflow-hidden" v-loading="loadingDetail">
        <div v-if="!detail" class="flex-1 flex items-center justify-center p-10 text-sm text-slate-400">
          当前暂无待人工审批的审计包（启动 Audit Run 后会自动挂起并进入此队列）。
        </div>

        <template v-else>
          <!-- Frozen Score & SoD Status Header -->
          <div class="p-4 border-b border-slate-200 bg-slate-50/70 space-y-2.5">
            <div class="flex items-center justify-between gap-3">
              <div>
                <div class="font-semibold text-sm text-slate-900">
                  {{ detail.project_title }} · {{ detail.supplier_name }}
                </div>
                <div class="text-xs text-slate-500">
                  Gate Revision #{{ detail.gate_revision }} · 确定性风险分
                  <strong class="text-slate-900 tabular-nums">{{ detail.overall_score ?? '-' }}</strong>
                  <span v-if="detail.risk_tier" class="sp-pill ml-1" :class="pillClass(detail.risk_tier)">
                    {{ detail.risk_tier }}
                  </span>
                </div>
              </div>
            </div>

            <!-- Person-Level SoD Guard Notice -->
            <div
              v-if="!detail.can_current_user_approve && detail.status === 'pending'"
              class="px-3 py-2 rounded-lg bg-rose-50 border border-rose-200 text-rose-700 text-xs font-medium"
            >
              人员级职责分离（SoD）拦截：{{ detail.sod_block_reason }}。请由独立复核员（如 reviewer@demo.local）登录审批。
            </div>

            <!-- Cross-Document Consistency Warnings -->
            <div
              v-if="detail.consistency_warnings && detail.consistency_warnings.length > 0"
              class="px-3 py-2 rounded-lg bg-amber-50 border border-amber-200 text-amber-800 text-xs space-y-1"
            >
              <div class="font-semibold">跨文档一致性冲突告警（{{ detail.consistency_warnings.length }}）</div>
              <div v-for="(w, idx) in detail.consistency_warnings" :key="idx" class="leading-snug">• {{ w }}</div>
            </div>
          </div>

          <!-- Findings & Clickable Citations -->
          <div class="flex-1 overflow-auto p-4 space-y-3">
            <div
              v-for="f in detail.findings || []"
              :key="f.finding_id"
              class="p-3.5 rounded-xl border border-slate-200 bg-white space-y-2"
            >
              <div class="flex items-center justify-between gap-2">
                <div class="text-sm font-semibold text-slate-900">
                  <span class="font-mono text-xs text-blue-700 mr-1">{{ f.item_code }}</span>
                  {{ f.item_title }}
                </div>
                <div class="flex gap-1.5">
                  <span class="sp-pill" :class="pillClass(f.final_verdict)">{{ f.final_verdict }}</span>
                  <span class="sp-pill" :class="pillClass(f.citation_verification_status)">
                    {{ f.citation_verification_status || 'unverified' }}
                  </span>
                </div>
              </div>

              <p class="text-xs text-slate-700 m-0 leading-relaxed">{{ f.summary }}</p>

              <div v-if="f.citations && f.citations.length > 0" class="space-y-1.5 pt-1">
                <div
                  v-for="cit in f.citations"
                  :key="cit.citation_id"
                  class="p-2.5 rounded-lg border border-slate-200 bg-slate-50 hover:border-blue-500 hover:bg-blue-50/40 cursor-pointer transition-colors text-xs"
                  @click="jumpToCitation(cit)"
                >
                  <div class="flex items-center justify-between text-[11px] text-slate-500 mb-1">
                    <span class="font-medium text-slate-700">
                      {{ cit.original_filename }}
                      <span v-if="cit.anchor_json?.page" class="text-blue-700 ml-1">
                        P.{{ cit.anchor_json.page }}
                      </span>
                    </span>
                    <span class="text-blue-700 font-medium">右侧原文高亮 →</span>
                  </div>
                  <div class="text-slate-600 line-clamp-2">“{{ cit.server_excerpt }}”</div>
                </div>
              </div>
            </div>
          </div>

          <!-- Atomic HITL Decision Form -->
          <div v-if="detail.status === 'pending'" class="p-4 border-t border-slate-200 bg-white space-y-3">
            <div class="flex items-center gap-2">
              <el-radio-group v-model="decisionType" size="small">
                <el-radio-button value="approve">批准签发 (Approve)</el-radio-button>
                <el-radio-button value="reject">驳回重审 (Reject)</el-radio-button>
              </el-radio-group>
            </div>
            <el-input
              v-model="comment"
              type="textarea"
              :rows="2"
              placeholder="输入人工复核意见与签发说明..."
            />
            <div class="flex justify-end">
              <el-button
                type="primary"
                :loading="submitting"
                :disabled="!detail.can_current_user_approve"
                @click="submitDecision"
              >
                提交不可变审批决策并签发报告
              </el-button>
            </div>
          </div>

          <div v-else-if="detail.decision" class="p-4 border-t border-slate-200 bg-emerald-50/60 text-xs text-emerald-800">
            已完成审批：<strong>{{ detail.decision.decision }}</strong>
            <span v-if="detail.decision.comment"> · 意见：{{ detail.decision.comment }}</span>
          </div>
        </template>
      </div>

      <!-- Right Pane (6 cols): Live Highlighted PDF Evidence Viewer -->
      <div class="lg:col-span-6 min-h-0 flex flex-col">
        <PdfEvidenceViewer
          :document-id="activeDocId"
          :version-id="activeVersionId"
          :filename="activeFilename"
          :highlight-provenance="highlightProvenance"
          :highlight-key="highlightKey"
        />
      </div>
    </div>
  </div>
</template>
