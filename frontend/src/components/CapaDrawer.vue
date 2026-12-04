<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  apiFetch,
  type AuditProjectDetail,
  type CapaActionItem,
  type CapaDetailResponse,
} from '../api/client'

const props = defineProps<{
  modelValue: boolean
  projectId: string
  projectTitle: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()

const router = useRouter()
const visible = computed({
  get: () => props.modelValue,
  set: (v: boolean) => emit('update:modelValue', v),
})

const loading = ref(false)
const statusFilter = ref<'all' | 'open' | 'submitted' | 'rejected' | 'closed'>('all')
const capas = ref<CapaActionItem[]>([])
const selectedCapaId = ref('')
const detail = ref<CapaDetailResponse | null>(null)
const detailLoading = ref(false)
const projectDocs = ref<AuditProjectDetail['linked_documents']>([])

// Submit evidence modal
const submitDialogOpen = ref(false)
const submitLoading = ref(false)
const submitForm = ref({
  summary: '',
  evidence_version_ids: [] as string[],
})

// Independent review modal
const reviewDialogOpen = ref(false)
const reviewLoading = ref(false)
const reviewForm = ref({
  decision: 'approve' as 'approve' | 'reject',
  comment: '',
})

const filteredCapas = computed(() => {
  if (statusFilter.value === 'all') return capas.value
  return capas.value.filter((c) => c.status === statusFilter.value)
})

function statusLabel(st: string): string {
  const map: Record<string, string> = {
    open: '待整改',
    submitted: '待独立复核',
    rejected: '已退回重改',
    closed: '已关闭',
    pending: '待复核',
    approved: '已通过',
  }
  return map[st] ?? st
}

function statusPill(st: string): string {
  if (st === 'closed' || st === 'approved') return 'sp-pill-success'
  if (st === 'submitted' || st === 'pending') return 'sp-pill-info'
  if (st === 'rejected') return 'sp-pill-danger'
  return 'sp-pill-warning'
}

function severityLabel(sev: string): string {
  const map: Record<string, string> = {
    critical: '极高',
    high: '高',
    medium: '中',
    low: '低',
  }
  return map[sev] ?? sev
}

function severityPill(sev: string): string {
  if (sev === 'critical' || sev === 'high') return 'sp-pill-danger'
  if (sev === 'medium') return 'sp-pill-warning'
  return 'sp-pill-neutral'
}

function formatDateTime(iso?: string | null): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

async function loadAll() {
  if (!props.projectId) return
  loading.value = true
  try {
    const [items, projDet] = await Promise.all([
      apiFetch<CapaActionItem[]>(`/api/v1/projects/${props.projectId}/capa`),
      apiFetch<AuditProjectDetail>(`/api/v1/projects/${props.projectId}`),
    ])
    capas.value = items
    projectDocs.value = projDet.linked_documents || []
    if (items.length > 0) {
      const targetId = items.some((c) => c.id === selectedCapaId.value)
        ? selectedCapaId.value
        : items[0].id
      await loadDetail(targetId)
    } else {
      selectedCapaId.value = ''
      detail.value = null
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '加载 CAPA 整改清单失败')
  } finally {
    loading.value = false
  }
}

async function loadDetail(capaId: string) {
  selectedCapaId.value = capaId
  detailLoading.value = true
  try {
    detail.value = await apiFetch<CapaDetailResponse>(`/api/v1/capa/${capaId}`)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '加载整改详情失败')
  } finally {
    detailLoading.value = false
  }
}

function openSubmitModal() {
  submitForm.value = { summary: '', evidence_version_ids: [] }
  submitDialogOpen.value = true
}

async function confirmSubmitEvidence() {
  if (!detail.value || submitForm.value.summary.trim().length < 3) {
    ElMessage.warning('请填写整改措施与佐证说明（至少 3 个字）')
    return
  }
  submitLoading.value = true
  try {
    detail.value = await apiFetch<CapaDetailResponse>(
      `/api/v1/capa/${detail.value.id}/submissions`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          summary: submitForm.value.summary.trim(),
          evidence_version_ids: submitForm.value.evidence_version_ids,
        }),
      },
    )
    submitDialogOpen.value = false
    ElMessage.success('整改佐证已提交，等待独立复核人审核关闭')
    await loadAll()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '提交整改佐证失败')
  } finally {
    submitLoading.value = false
  }
}

function openReviewModal(decision: 'approve' | 'reject') {
  reviewForm.value = { decision, comment: '' }
  reviewDialogOpen.value = true
}

async function confirmReview() {
  if (!detail.value || reviewForm.value.comment.trim().length < 2) {
    ElMessage.warning('请填写复核意见')
    return
  }
  reviewLoading.value = true
  try {
    detail.value = await apiFetch<CapaDetailResponse>(
      `/api/v1/capa/${detail.value.id}/review`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          decision: reviewForm.value.decision,
          comment: reviewForm.value.comment.trim(),
        }),
      },
    )
    reviewDialogOpen.value = false
    ElMessage.success(
      reviewForm.value.decision === 'approve' ? '整改项已独立复核关闭' : '整改项已退回要求补充佐证',
    )
    await loadAll()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '复核操作失败')
  } finally {
    reviewLoading.value = false
  }
}

function openEvidenceInWorkbench(docId: string, versionId: string, filename: string) {
  visible.value = false
  void router.push({
    path: '/workbench',
    query: { projectId: props.projectId, docId, versionId, filename },
  })
}

watch(
  () => [props.modelValue, props.projectId],
  ([open, pid]) => {
    if (open && pid) {
      void loadAll()
    }
  },
)
</script>

<template>
  <el-drawer
    v-model="visible"
    :title="`CAPA 整改闭环 · ${projectTitle}`"
    size="780px"
    destroy-on-close
  >
    <div class="space-y-4" v-loading="loading">
      <!-- Top Filter Bar -->
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200 text-xs font-medium">
          <button
            v-for="tab in [
              { key: 'all', label: `全部 (${capas.length})` },
              { key: 'submitted', label: `待复核 (${capas.filter((c) => c.status === 'submitted').length})` },
              { key: 'open', label: `待整改 (${capas.filter((c) => c.status === 'open').length})` },
              { key: 'closed', label: `已关闭 (${capas.filter((c) => c.status === 'closed').length})` },
            ]"
            :key="tab.key"
            type="button"
            class="px-2.5 py-1 rounded-md border-0 cursor-pointer transition-colors"
            :class="
              statusFilter === tab.key
                ? 'bg-white text-[var(--sp-ink)] shadow-xs'
                : 'bg-transparent text-[var(--sp-ink-muted)]'
            "
            @click="statusFilter = tab.key as typeof statusFilter"
          >
            {{ tab.label }}
          </button>
        </div>
        <el-button size="small" plain @click="loadAll">刷新</el-button>
      </div>

      <div
        v-if="filteredCapas.length === 0"
        class="sp-card py-12 px-6 text-center text-xs text-[var(--sp-ink-muted)] space-y-1.5"
      >
        <div class="font-medium text-[var(--sp-ink)]">当前项目暂无匹配的 CAPA 整改单</div>
        <div>请在已签发的「审计任务」详情页展开不通过或待复核检查项，点击「发起 CAPA 整改」。</div>
      </div>

      <div v-else class="grid grid-cols-1 md:grid-cols-12 gap-3 items-start">
        <!-- Left CAPA List -->
        <div class="md:col-span-5 space-y-2 max-h-[calc(100vh-170px)] overflow-y-auto pr-0.5">
          <button
            v-for="item in filteredCapas"
            :key="item.id"
            type="button"
            class="w-full text-left p-3 rounded-xl border cursor-pointer transition-all"
            :class="
              item.id === selectedCapaId
                ? 'bg-[var(--sp-brand-soft)]/55 border-[var(--sp-brand)]'
                : 'bg-white border-[var(--sp-border)] hover:border-slate-300'
            "
            @click="loadDetail(item.id)"
          >
            <div class="flex items-center justify-between gap-2 mb-1">
              <span class="sp-mono text-[11px] font-semibold text-[var(--sp-brand)]">
                {{ item.checklist_code || 'CAPA' }}
              </span>
              <span class="sp-pill" :class="statusPill(item.status)">
                {{ statusLabel(item.status) }}
              </span>
            </div>
            <div class="text-[13px] font-medium text-[var(--sp-ink)] line-clamp-2">
              {{ item.title }}
            </div>
            <div class="mt-2 flex items-center justify-between text-[11px] text-[var(--sp-ink-subtle)]">
              <span class="sp-pill" :class="severityPill(item.severity)">
                {{ severityLabel(item.severity) }}风险
              </span>
              <span class="tabular-nums">截止 {{ item.due_date || '未指定' }}</span>
            </div>
          </button>
        </div>

        <!-- Right CAPA Detail & Submission Timeline -->
        <div class="md:col-span-7 sp-card p-4 space-y-4" v-loading="detailLoading">
          <template v-if="detail">
            <div class="space-y-2 pb-3 border-b border-[var(--sp-border)]">
              <div class="flex items-start justify-between gap-2">
                <div>
                  <div class="flex items-center gap-2">
                    <span class="sp-mono text-xs font-semibold text-[var(--sp-brand)]">
                      {{ detail.checklist_code }}
                    </span>
                    <span class="sp-pill" :class="statusPill(detail.status)">
                      {{ statusLabel(detail.status) }}
                    </span>
                    <span class="sp-pill" :class="severityPill(detail.severity)">
                      {{ severityLabel(detail.severity) }}风险
                    </span>
                  </div>
                  <h3 class="text-sm font-semibold text-[var(--sp-ink)] mt-1.5 mb-0">
                    {{ detail.title }}
                  </h3>
                </div>
              </div>
              <p v-if="detail.description" class="text-xs text-[var(--sp-ink-muted)] m-0 leading-relaxed">
                {{ detail.description }}
              </p>
              <div class="text-[11px] text-[var(--sp-ink-subtle)] flex flex-wrap gap-3 pt-1">
                <span>截止日期：<strong class="text-[var(--sp-ink)]">{{ detail.due_date || '未指定' }}</strong></span>
                <span class="sp-mono">责任人：{{ detail.assignee_user_id.slice(0, 8) }}…</span>
              </div>
            </div>

            <!-- Action Bar -->
            <div class="space-y-2">
              <div
                v-if="detail.status === 'submitted' && detail.sod_block_reason"
                class="px-3 py-2 rounded-lg bg-[var(--sp-warning-bg)] border border-[var(--sp-warning-border)] text-xs text-[var(--sp-warning)]"
              >
                {{ detail.sod_block_reason }}
              </div>
              <div class="flex flex-wrap gap-2">
                <el-button
                  v-if="detail.status === 'open' || detail.status === 'rejected'"
                  type="primary"
                  size="small"
                  @click="openSubmitModal"
                >
                  提交整改佐证
                </el-button>
                <template v-if="detail.status === 'submitted'">
                  <el-button
                    type="success"
                    size="small"
                    :disabled="!detail.can_current_user_close"
                    @click="openReviewModal('approve')"
                  >
                    独立复核关闭
                  </el-button>
                  <el-button
                    type="danger"
                    plain
                    size="small"
                    :disabled="!detail.can_current_user_close"
                    @click="openReviewModal('reject')"
                  >
                    退回重改
                  </el-button>
                </template>
              </div>
            </div>

            <!-- Append-Only Submission History -->
            <div class="space-y-2.5">
              <div class="text-xs font-semibold text-[var(--sp-ink)]">
                整改提交与冻结佐证记录（{{ (detail.submissions || []).length }}）
              </div>
              <div
                v-if="(detail.submissions || []).length === 0"
                class="p-4 rounded-lg bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] text-xs text-[var(--sp-ink-subtle)] text-center"
              >
                尚未提交整改佐证
              </div>
              <div
                v-for="sub in detail.submissions || []"
                :key="sub.id"
                class="p-3 rounded-lg bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] space-y-2 text-xs"
              >
                <div class="flex items-center justify-between gap-2">
                  <span class="font-semibold text-[var(--sp-ink)]">
                    第 {{ sub.submission_number }} 次提交
                  </span>
                  <div class="flex items-center gap-2">
                    <span class="sp-pill" :class="statusPill(sub.review_status)">
                      {{ statusLabel(sub.review_status) }}
                    </span>
                    <span class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">
                      {{ formatDateTime(sub.created_at) }}
                    </span>
                  </div>
                </div>
                <p class="text-[var(--sp-ink-muted)] m-0 leading-relaxed">{{ sub.summary }}</p>

                <!-- Frozen Evidence Chips -->
                <div v-if="(sub.evidence || []).length > 0" class="flex flex-wrap gap-1.5 pt-1">
                  <button
                    v-for="ev in sub.evidence || []"
                    :key="ev.document_version_id"
                    type="button"
                    class="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-white border border-[var(--sp-border)] text-[11px] text-[var(--sp-brand)] hover:border-[var(--sp-brand)] cursor-pointer"
                    @click="openEvidenceInWorkbench(ev.document_id, ev.document_version_id, ev.original_filename)"
                  >
                    <span>{{ ev.original_filename }}</span>
                    <span class="text-[var(--sp-ink-subtle)]">v{{ ev.version_number }}</span>
                  </button>
                </div>

                <div
                  v-if="sub.review_comment"
                  class="pt-2 border-t border-slate-200 text-[11px] text-[var(--sp-ink-muted)]"
                >
                  <strong>复核意见：</strong>{{ sub.review_comment }}
                </div>
              </div>
            </div>
          </template>
        </div>
      </div>
    </div>

    <!-- Submit Remediation Evidence Dialog -->
    <el-dialog v-model="submitDialogOpen" title="提交整改佐证（冻结文档版本）" width="500px" append-to-body>
      <el-form label-position="top">
        <el-form-item label="整改措施与完成说明" required>
          <el-input
            v-model="submitForm.summary"
            type="textarea"
            :rows="3"
            placeholder="简述根因分析、已落地的纠正措施与预防机制…"
          />
        </el-form-item>
        <el-form-item label="关联项目佐证文档（关闭时至少需绑定 1 份不可变版本）">
          <el-select
            v-model="submitForm.evidence_version_ids"
            multiple
            class="w-full"
            placeholder="选择已上传至本项目的证据文档版本"
          >
            <el-option
              v-for="doc in projectDocs"
              :key="doc.document_version_id"
              :label="`${doc.original_filename} (v${doc.version_number})`"
              :value="doc.document_version_id"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="submitDialogOpen = false" :disabled="submitLoading">取消</el-button>
        <el-button type="primary" :loading="submitLoading" @click="confirmSubmitEvidence">
          提交复核
        </el-button>
      </template>
    </el-dialog>

    <!-- Independent CAPA Review Dialog -->
    <el-dialog
      v-model="reviewDialogOpen"
      :title="reviewForm.decision === 'approve' ? '独立复核关闭 CAPA' : '退回整改项'"
      width="460px"
      append-to-body
    >
      <el-form label-position="top">
        <el-form-item label="复核结论意见" required>
          <el-input
            v-model="reviewForm.comment"
            type="textarea"
            :rows="3"
            :placeholder="
              reviewForm.decision === 'approve'
                ? '确认冻结佐证充分有效，同意关闭本次整改…'
                : '说明缺失材料或需要补充验证的要点…'
            "
          />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="reviewDialogOpen = false" :disabled="reviewLoading">取消</el-button>
        <el-button
          :type="reviewForm.decision === 'approve' ? 'success' : 'danger'"
          :loading="reviewLoading"
          @click="confirmReview"
        >
          {{ reviewForm.decision === 'approve' ? '确认关闭' : '确认退回' }}
        </el-button>
      </template>
    </el-dialog>
  </el-drawer>
</template>
