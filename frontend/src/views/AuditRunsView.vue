<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  apiFetch,
  downloadAuthenticatedBlob,
  subscribeRunStream,
  type AuditProjectItem,
  type AuditRunDetailResponse,
  type AuditRunSummary,
  type MemberItem,
  type ParsedStructureResponse,
  type ReportItemResponse,
  type RunFindingItem,
  type RunStreamEvent,
} from '../api/client'
import PdfEvidenceViewer, { type PdfOverlayProvenance } from '../components/PdfEvidenceViewer.vue'
import { useAuthStore } from '../stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()

const projects = ref<AuditProjectItem[]>([])
const selectedProjectId = ref('')
const runs = ref<AuditRunSummary[]>([])
const selectedRunId = ref('')
const runDetail = ref<AuditRunDetailResponse | null>(null)
const findings = ref<RunFindingItem[]>([])
type ConflictSource = NonNullable<AuditRunDetailResponse['certificate_conflicts']>[number]['evidence'][number]
const conflictSource = ref<ConflictSource | null>(null)
const conflictDialog = ref(false)
const sourceValue = ref<string | null>(null)
const sourceError = ref(false)

const plainWarnings = computed(() => {
  const structured = new Set(runDetail.value?.certificate_conflicts?.map((c) => c.message))
  return (runDetail.value?.consistency_warnings || []).filter((w) => !structured.has(w))
})

watch(selectedRunId, () => {
  conflictDialog.value = false
  conflictSource.value = null
})

function sourceLocation(source: ConflictSource) {
  if (source.kind === 'docx') return '正文第 ' + (Number(source.anchor?.paragraph_index) + 1) + ' 段'
  if (source.kind === 'pdf') return '第 ' + source.anchor?.page + ' 页'
  return source.sheet_name + '!' + source.cell
}

async function openConflictSource(source: ConflictSource) {
  conflictSource.value = source
  conflictDialog.value = true
  sourceValue.value = null
  sourceError.value = false
  if (source.kind === 'pdf') return
  try {
    const structure = await apiFetch<ParsedStructureResponse>(
      `/api/v1/documents/${source.document_id}/versions/${source.document_version_id}/parsed-structure`,
    )
    if (conflictSource.value !== source || !conflictDialog.value) return
    const docs = runDetail.value?.frozen_manifest?.documents as { version_id?: string; parse_id?: string }[] | undefined
    const frozen = docs?.find(d => d.version_id === source.document_version_id)
    if (!frozen?.parse_id || structure.parse_id !== frozen.parse_id) throw new Error('Parse changed')
    const rawDate = source.raw_date ?? source.expiry_date
    if (source.kind === 'docx') {
      const path = source.anchor?.structure_path
      const block = structure.chunks?.find(c => c.provenance.structure_path === path && c.provenance.chunk_role !== 'child')
      if (!path || !block?.content.includes(rawDate)) throw new Error('Paragraph unavailable')
      sourceValue.value = block.content
      return
    }
    if (!source.sheet_name || !source.cell) throw new Error('Missing cell')
    const match = /^([A-Z]+)([1-9]\d*)$/.exec(source.cell)
    if (!match) throw new Error('Invalid cell')
    const col = [...match[1]].reduce((acc, letter) => acc * 26 + letter.charCodeAt(0) - 64, 0) - 1
    const row = Number(match[2]) - 1
    const sheet = structure.tables?.find((t) => t.sheet_name === source.sheet_name)
    const cells = (sheet?.cells || []) as Array<{ row: number; col: number; text?: string }>
    const found = cells.find((c) => c.row === row && c.col === col)
    if (found?.text?.trim() !== rawDate) throw new Error('Cell could not be verified')
    sourceValue.value = found.text
  } catch {
    if (conflictSource.value === source && conflictDialog.value) sourceError.value = true
  }
}

const loadingRuns = ref(false)
const startingRun = ref(false)

const filterMode = ref<'all' | 'needs_review' | 'fail'>('all')
const expandedFindingIds = ref<Set<string>>(new Set())
const showTechMeta = ref(false)
const showTimeline = ref(true)
const showRawEvents = ref(false)

// SSE stream state with seq deduplication & clean abort-on-switch
const liveEvents = ref<RunStreamEvent[]>([])
const seenSeqs = new Set<number>()
const sseState = ref<'idle' | 'live' | 'reconnecting' | 'paused'>('idle')
let runStreamCtrl: AbortController | null = null
let refreshTimer: ReturnType<typeof setTimeout> | null = null

// Finding override modal state
const overrideDialogOpen = ref(false)
const overrideTarget = ref<RunFindingItem | null>(null)
const overrideForm = ref({
  final_verdict: 'pass' as 'pass' | 'fail' | 'partial' | 'needs_review',
  final_severity: 'major' as 'critical' | 'major' | 'minor' | 'observation',
  override_notes: '',
})
const overrideSubmitting = ref(false)

// M4.1 Report Center & CAPA creation state
const runReports = ref<ReportItemResponse[]>([])
const exportingFormat = ref<'' | 'json' | 'pdf' | 'xlsx'>('')
const tenantMembers = ref<MemberItem[]>([])
const capaDialogOpen = ref(false)
const capaSubmitting = ref(false)
const capaTargetFinding = ref<RunFindingItem | null>(null)
const capaForm = ref({
  title: '',
  description: '',
  severity: 'high' as 'low' | 'medium' | 'high' | 'critical',
  assignee_user_id: '',
  due_date: '',
})

const latestJsonReport = computed(
  () => runReports.value.find((r) => r.format === 'json') ?? null,
)
const latestPdfReport = computed(
  () => runReports.value.find((r) => r.format === 'pdf') ?? null,
)
const latestXlsxReport = computed(
  () => runReports.value.find((r) => r.format === 'xlsx') ?? null,
)

const filteredFindings = computed(() => {
  if (filterMode.value === 'needs_review') {
    return findings.value.filter(
      (f) => f.final_verdict === 'needs_review' || f.citation_verification_status === 'needs_visual_review',
    )
  }
  if (filterMode.value === 'fail') {
    return findings.value.filter((f) => f.final_verdict === 'fail')
  }
  return findings.value
})

const needsReviewCount = computed(
  () =>
    findings.value.filter(
      (f) => f.final_verdict === 'needs_review' || f.citation_verification_status === 'needs_visual_review',
    ).length,
)

const failCount = computed(() => findings.value.filter((f) => f.final_verdict === 'fail').length)

// 5-Stage Business LangGraph Stepper derived strictly from server state
interface StepItem {
  key: string
  label: string
  sublabel: string
  state: 'done' | 'active' | 'warning' | 'pending'
}

const pipelineSteps = computed<StepItem[]>(() => {
  const d = runDetail.value
  if (!d) return []
  const st = d.status
  const evalDoneCount = (d.evaluations || []).filter((e) => e.status === 'completed').length
  const evalTotal = ((d.frozen_manifest as { checklist_items?: unknown[] })?.checklist_items || []).length || evalDoneCount
  const warnCount = (d.consistency_warnings || []).length

  const s1: StepItem['state'] = st === 'queued' ? 'active' : 'done'
  const s2: StepItem['state'] =
    st === 'queued' ? 'pending' : st === 'running' && evalDoneCount < evalTotal ? 'active' : 'done'
  const s3: StepItem['state'] =
    st === 'queued' || (st === 'running' && evalDoneCount < evalTotal)
      ? 'pending'
      : warnCount > 0
        ? 'warning'
        : st === 'running'
          ? 'active'
          : 'done'
  const s4: StepItem['state'] =
    st === 'completed'
      ? 'done'
      : st === 'awaiting_approval' || st === 'resuming'
        ? 'active'
        : 'pending'
  const s5: StepItem['state'] =
    st === 'completed' ? 'done' : st === 'resuming' ? 'active' : 'pending'

  return [
    { key: 'prep', label: '准备清单', sublabel: `${evalTotal} 项检查`, state: s1 },
    { key: 'eval', label: '检查项评估', sublabel: `${evalDoneCount}/${evalTotal}`, state: s2 },
    {
      key: 'score',
      label: '一致性与评分',
      sublabel: warnCount > 0 ? `${warnCount} 项冲突` : d.overall_score ? `${d.overall_score} 分` : '待计算',
      state: s3,
    },
    {
      key: 'hitl',
      label: '人工复核',
      sublabel: st === 'awaiting_approval' ? '等待人工复核' : st === 'completed' ? '已签批' : '待触发',
      state: s4,
    },
    {
      key: 'report',
      label: '正式报告',
      sublabel: d.report_ids && d.report_ids.length > 0 ? '已签发归档' : '未签发',
      state: s5,
    },
  ]
})

function zhLabel(val: string | null | undefined): string {
  const map: Record<string, string> = {
    queued: '排队中',
    running: '评估中',
    awaiting_approval: '待人工复核',
    resuming: '签发报告中',
    completed: '已完成',
    failed: '执行失败',
    cancelled: '已取消',
    migration_required: '需版本迁移',
    complete: '完整',
    degraded: '覆盖降级',
    verified: '已核验',
    rejected: '已驳回',
    needs_visual_review: '待视觉核对',
    coverage_attested: '已声明覆盖',
    coverage_incomplete: '未声明完整',
    pass: '通过',
    fail: '不通过',
    partial: '部分符合',
    needs_review: '待复核',
    low: '低风险',
    medium: '中风险',
    high: '高风险',
    critical: '极高风险',
  }
  return val ? map[val] || val : '未评估'
}

function pillClass(val: string | null | undefined): string {
  if (!val) return 'sp-pill-neutral'
  if (['completed', 'pass', 'verified', 'complete', 'coverage_attested', 'low'].includes(val)) {
    return 'sp-pill-success'
  }
  if (['awaiting_approval', 'needs_review', 'needs_visual_review', 'partial', 'degraded', 'medium'].includes(val)) {
    return 'sp-pill-warning'
  }
  if (['failed', 'fail', 'rejected', 'high', 'critical'].includes(val)) {
    return 'sp-pill-danger'
  }
  return 'sp-pill-info'
}

function humanizeEvent(ev: RunStreamEvent): string {
  if (ev.event === 'run_snapshot') return `任务状态更新：${zhLabel(ev.status)}`
  if (ev.event === 'node_started') return `进入执行节点：${ev.node || '处理中'}`
  if (ev.event === 'item_evaluated') {
    return `已评估 ${ev.item_code || '检查项'} → ${zhLabel(ev.business_verdict)}（${zhLabel(ev.citation_verification_status)}）`
  }
  if (ev.event === 'consistency_checked') return '已完成跨文档一致性校验'
  if (ev.event === 'approval_ready') return '审批包已冻结生成，等待独立复核人审批'
  if (ev.event === 'reevaluation_scheduled') return '审批被驳回，已自动排期新一轮评估'
  if (ev.event === 'run_completed') return '正式审计报告已签发归档'
  return `${ev.event} ${ev.status || ''}`.trim()
}

function disconnectStream() {
  if (runStreamCtrl) {
    runStreamCtrl.abort()
    runStreamCtrl = null
  }
  if (refreshTimer) {
    clearTimeout(refreshTimer)
    refreshTimer = null
  }
  sseState.value = 'idle'
}

function scheduleMergedRefresh(runId: string) {
  if (refreshTimer) return
  refreshTimer = setTimeout(async () => {
    refreshTimer = null
    if (selectedRunId.value === runId) {
      await loadRunDetail(runId, false)
      await loadRunsListOnly()
    }
  }, 450)
}

function connectStream(runId: string) {
  disconnectStream()
  liveEvents.value = []
  seenSeqs.clear()
  sseState.value = 'live'

  runStreamCtrl = subscribeRunStream(
    runId,
    (ev) => {
      if (typeof ev.seq === 'number') {
        if (seenSeqs.has(ev.seq)) return
        seenSeqs.add(ev.seq)
      }
      liveEvents.value.unshift(ev)
      if (['item_evaluated', 'consistency_checked', 'approval_ready', 'run_completed', 'reevaluation_scheduled'].includes(ev.event)) {
        scheduleMergedRefresh(runId)
      }
      if (['approval_ready', 'run_completed'].includes(ev.event)) {
        sseState.value = 'paused'
      }
    },
    async () => {
      sseState.value = 'reconnecting'
      await loadRunDetail(runId, false)
    },
  )
}

async function loadProjects() {
  projects.value = await apiFetch<AuditProjectItem[]>('/api/v1/projects')
  const qProj = typeof route.query.projectId === 'string' ? route.query.projectId : ''
  if (qProj && projects.value.some((p) => p.id === qProj)) {
    selectedProjectId.value = qProj
  } else if (!selectedProjectId.value && projects.value.length > 0) {
    selectedProjectId.value = projects.value[0].id
  }
}

async function loadRunsListOnly() {
  if (!selectedProjectId.value) return
  runs.value = await apiFetch<AuditRunSummary[]>(
    `/api/v1/projects/${selectedProjectId.value}/runs`,
  )
}

let runsLoadEpoch = 0
let runDetailEpoch = 0

async function loadRuns() {
  if (!selectedProjectId.value) return
  const epoch = ++runsLoadEpoch
  loadingRuns.value = true
  disconnectStream()
  try {
    const list = await apiFetch<AuditRunSummary[]>(
      `/api/v1/projects/${selectedProjectId.value}/runs`,
    )
    if (epoch !== runsLoadEpoch) return
    runs.value = list
    const qRun = typeof route.query.runId === 'string' ? route.query.runId : ''
    if (qRun && runs.value.some((r) => r.id === qRun)) {
      selectedRunId.value = qRun
    } else if (runs.value.length > 0 && !runs.value.some((r) => r.id === selectedRunId.value)) {
      selectedRunId.value = runs.value[0].id
    } else if (runs.value.length === 0) {
      selectedRunId.value = ''
    }
    if (selectedRunId.value) {
      await loadRunDetail(selectedRunId.value, true)
    } else {
      disconnectStream()
      runDetail.value = null
      findings.value = []
      runReports.value = []
    }
  } finally {
    if (epoch === runsLoadEpoch) {
      loadingRuns.value = false
    }
  }
}

async function loadRunDetail(runId: string, attachStream = true) {
  const epoch = ++runDetailEpoch
  selectedRunId.value = runId
  const [det, fnd] = await Promise.all([
    apiFetch<AuditRunDetailResponse>(`/api/v1/runs/${runId}`),
    apiFetch<RunFindingItem[]>(`/api/v1/runs/${runId}/findings`),
  ])
  if (epoch !== runDetailEpoch) return
  runDetail.value = det
  findings.value = fnd
  if (det.status === 'completed') {
    try {
      const reps = await apiFetch<ReportItemResponse[]>(`/api/v1/runs/${runId}/reports`)
      if (epoch !== runDetailEpoch) return
      runReports.value = reps
    } catch {
      if (epoch === runDetailEpoch) runReports.value = []
    }
  } else {
    runReports.value = []
  }

  if (attachStream) {
    if (['queued', 'running', 'resuming'].includes(det.status)) {
      connectStream(runId)
    } else {
      disconnectStream()
      sseState.value = 'paused'
    }
  }
}

async function exportAndDownloadReport(fmt: 'json' | 'pdf' | 'xlsx') {
  if (!runDetail.value) return
  exportingFormat.value = fmt
  try {
    let target = runReports.value.find((r) => r.format === fmt) ?? null
    if (!target && fmt !== 'json') {
      target = await apiFetch<ReportItemResponse>(
        `/api/v1/runs/${runDetail.value.id}/reports/exports`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ format: fmt }),
        },
      )
      runReports.value = await apiFetch<ReportItemResponse[]>(
        `/api/v1/runs/${runDetail.value.id}/reports`,
      )
    }
    if (!target) {
      ElMessage.warning('暂无可下载的已签发报告')
      return
    }
    await downloadAuthenticatedBlob(
      `/api/v1/reports/${target.id}/download`,
      target.filename || `audit_report_rev${target.report_revision}.${fmt}`,
    )
    ElMessage.success(`已导出并下载 ${fmt.toUpperCase()} 正式审计报告`)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : `导出 ${fmt.toUpperCase()} 报告失败`)
  } finally {
    exportingFormat.value = ''
  }
}

async function openCreateCapa(f: RunFindingItem) {
  if (!latestJsonReport.value || !runDetail.value) {
    ElMessage.warning('请等待正式审计报告签发后再发起 CAPA 整改')
    return
  }
  capaTargetFinding.value = f
  try {
    const cands = await apiFetch<Array<{ user_id: string; display_name: string; role_label: string }>>(
      `/api/v1/projects/${runDetail.value.project_id}/member-candidates`,
    )
    tenantMembers.value = cands.map((c) => ({
      user_id: c.user_id,
      display_name: c.display_name,
      email: c.role_label,
      role: 'auditor',
      status: 'active',
      authz_version: 1,
    }))
  } catch {
    tenantMembers.value = []
  }
  const defaultDue = new Date(Date.now() + 14 * 86400 * 1000).toISOString().slice(0, 10)
  capaForm.value = {
    title: `[${f.item_code}] ${f.item_title} 整改项`,
    description: f.summary || '',
    severity: f.final_severity === 'critical' ? 'critical' : f.final_severity === 'major' ? 'high' : 'medium',
    assignee_user_id: auth.principal?.user_id || '',
    due_date: defaultDue,
  }
  capaDialogOpen.value = true
}

async function submitCreateCapa() {
  if (!runDetail.value || !capaTargetFinding.value || !latestJsonReport.value) return
  if (!capaForm.value.title.trim() || !capaForm.value.assignee_user_id.trim()) {
    ElMessage.warning('请填写整改标题与责任人')
    return
  }
  capaSubmitting.value = true
  try {
    const created = await apiFetch<{ id: string }>(`/api/v1/projects/${runDetail.value.project_id}/capa`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        run_id: runDetail.value.id,
        report_id: latestJsonReport.value.id,
        finding_id: capaTargetFinding.value.finding_id,
        title: capaForm.value.title.trim(),
        description: capaForm.value.description.trim(),
        severity: capaForm.value.severity,
        assignee_user_id: capaForm.value.assignee_user_id.trim(),
        due_date: capaForm.value.due_date || null,
      }),
    })
    capaDialogOpen.value = false
    ElMessage.success('CAPA 整改单已创建，正在跳转至该项目整改闭环抽屉')
    await router.push({
      path: '/assets',
      query: { tab: 'projects', projectId: runDetail.value.project_id, capaId: created.id },
    })
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '发起 CAPA 整改失败')
  } finally {
    capaSubmitting.value = false
  }
}

async function startRun() {
  if (!selectedProjectId.value) return
  startingRun.value = true
  try {
    const created = await apiFetch<AuditRunSummary>(
      `/api/v1/projects/${selectedProjectId.value}/runs`,
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Idempotency-Key': `ui-run-${Date.now()}`,
        },
        body: JSON.stringify({ budget_cap_usd: '25.000000', budget_cap_tokens: 500000 }),
      },
    )
    ElMessage.success('审计任务已提交，正在逐项检索证据并核验…')
    selectedRunId.value = created.id
    await loadRunsListOnly()
    await loadRunDetail(created.id, true)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '发起审计任务失败')
  } finally {
    startingRun.value = false
  }
}

function toggleExpand(findingId: string) {
  const next = new Set(expandedFindingIds.value)
  if (next.has(findingId)) next.delete(findingId)
  else next.add(findingId)
  expandedFindingIds.value = next
}

function openOverride(f: RunFindingItem) {
  overrideTarget.value = f
  overrideForm.value = {
    final_verdict: f.final_verdict as 'pass' | 'fail' | 'partial' | 'needs_review',
    final_severity: f.final_severity as 'critical' | 'major' | 'minor' | 'observation',
    override_notes: f.override_notes || '',
  }
  overrideDialogOpen.value = true
}

async function submitOverride() {
  if (!runDetail.value || !overrideTarget.value) return
  if (!overrideForm.value.override_notes.trim()) {
    ElMessage.warning('请填写人工覆写说明')
    return
  }
  overrideSubmitting.value = true
  try {
    await apiFetch(`/api/v1/runs/${runDetail.value.id}/findings/${overrideTarget.value.finding_id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        final_verdict: overrideForm.value.final_verdict,
        final_severity: overrideForm.value.final_severity,
        override_notes: overrideForm.value.override_notes.trim(),
      }),
    })
    overrideDialogOpen.value = false
    ElMessage.success('检查项结论已更新并重算风险总分')
    await loadRunDetail(runDetail.value.id, false)
    await loadRunsListOnly()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '人工覆写失败')
  } finally {
    overrideSubmitting.value = false
  }
}

watch(selectedProjectId, () => {
  selectedRunId.value = ''
  disconnectStream()
  void loadRuns()
})

onMounted(async () => {
  await loadProjects()
  if (selectedProjectId.value) {
    await loadRuns()
  }
})

onBeforeUnmount(disconnectStream)
</script>

<template>
  <div class="space-y-4">
    <header class="sp-page-header">
      <div>
        <h1>审查任务与报告</h1>
        <p>跟踪审查批次、核对证据与风险，并下载签发报告。</p>
      </div>
      <div class="sp-actions">
        <el-button plain @click="loadRuns">刷新</el-button>
        <el-button
          type="primary"
          :loading="startingRun"
          :disabled="!selectedProjectId"
          @click="startRun"
        >
          发起审计任务
        </el-button>
      </div>
    </header>

    <div class="sp-card p-3 sp-actions">
      <el-select v-model="selectedProjectId" placeholder="选择审计项目" class="sp-context-select sp-context-select-wide">
        <el-option
          v-for="p in projects"
          :key="p.id"
          :label="`${p.title} · ${p.supplier_name}`"
          :value="p.id"
        />
      </el-select>
      <span
        v-if="selectedRunId"
        class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs border"
        :class="
          sseState === 'live'
            ? 'bg-emerald-50 border-emerald-200 text-emerald-700'
            : sseState === 'reconnecting'
              ? 'bg-amber-50 border-amber-200 text-amber-800'
              : 'bg-slate-100 border-slate-200 text-slate-600'
        "
      >
        <span
          class="w-1.5 h-1.5 rounded-full"
          :class="
            sseState === 'live'
              ? 'bg-emerald-500 animate-pulse'
              : sseState === 'reconnecting'
                ? 'bg-amber-500'
                : 'bg-slate-400'
          "
        ></span>
        {{ sseState === 'live' ? '实时同步中' : sseState === 'reconnecting' ? '正在重连' : '已同步快照' }}
      </span>
    </div>

    <!-- 256px Run History List + Flexible Detail Workspace -->
    <div class="flex flex-col lg:flex-row gap-4 items-start">
      <!-- Left: Compact 256px Run History -->
      <aside class="w-full lg:w-[260px] shrink-0 sp-card p-3 space-y-2" v-loading="loadingRuns">
        <div class="px-1.5 py-1 flex items-center justify-between text-xs font-semibold text-[var(--sp-ink-muted)]">
          <span>审计批次</span>
          <span class="tabular-nums text-[var(--sp-ink-subtle)]">{{ runs.length }}</span>
        </div>

        <div v-if="runs.length === 0" class="py-10 px-3 text-center text-xs text-[var(--sp-ink-subtle)]">
          当前项目暂无审计任务，点击右上角发起。
        </div>

        <button
          v-for="r in runs"
          :key="r.id"
          type="button"
          class="sp-card-interactive w-full text-left p-3 cursor-pointer block"
          :aria-pressed="selectedRunId === r.id"
          @click="loadRunDetail(r.id, true)"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="sp-pill" :class="pillClass(r.status)">{{ zhLabel(r.status) }}</span>
            <span class="text-[11px] tabular-nums text-[var(--sp-ink-subtle)]">
              轮次 #{{ r.evaluation_revision }}
            </span>
          </div>
          <div class="mt-2 flex items-baseline justify-between">
            <span class="text-xs text-[var(--sp-ink-muted)]">
              风险分
              <strong class="text-sm text-[var(--sp-ink)] tabular-nums ml-1">
                {{ r.overall_score ?? '—' }}
              </strong>
            </span>
            <span v-if="r.risk_tier" class="text-[11px] font-medium text-[var(--sp-ink-subtle)]">
              {{ zhLabel(r.risk_tier) }}
            </span>
          </div>
        </button>
      </aside>

      <!-- Right: Pipeline Stepper + 4D Verification Matrix + Collapsible Timeline -->
      <div class="flex-1 min-w-0 w-full space-y-4">
        <div v-if="!runDetail" class="sp-empty">
          请选择左侧审计批次查看执行进度、四维核验矩阵与引文证据。
        </div>

        <template v-else>
          <!-- Top Pipeline Stepper Card -->
          <div class="sp-card p-5 space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <div class="flex items-center gap-3">
                <span class="sp-pill" :class="pillClass(runDetail.status)">
                  {{ zhLabel(runDetail.status) }}
                </span>
                <span class="text-sm font-semibold text-[var(--sp-ink)] tabular-nums">
                  合规总分 {{ runDetail.overall_score ?? '—' }}
                </span>
                <span v-if="runDetail.risk_tier" class="sp-pill" :class="pillClass(runDetail.risk_tier)">
                  {{ zhLabel(runDetail.risk_tier) }}
                </span>
              </div>

              <div class="flex items-center gap-2">
                <el-button size="small" text @click="showTechMeta = !showTechMeta">
                  {{ showTechMeta ? '收起预算与版本' : '预算与版本详情' }}
                </el-button>
                <el-button size="small" plain @click="showTimeline = !showTimeline">
                  {{ showTimeline ? '隐藏时间线' : '展开时间线' }}
                </el-button>
                <el-button
                  v-if="runDetail.pending_approval_id"
                  size="small"
                  type="primary"
                  @click="router.push({ path: '/approvals', query: { approvalId: runDetail.pending_approval_id } })"
                >
                  进入分屏审批 →
                </el-button>
              </div>
            </div>

            <!-- 5-Stage Visual Stepper -->
            <div class="grid grid-cols-2 sm:grid-cols-5 gap-2 pt-1">
              <div
                v-for="(step, idx) in pipelineSteps"
                :key="step.key"
                class="relative flex items-center gap-2.5 p-2.5 rounded-lg border transition-colors"
                :class="
                  step.state === 'active'
                    ? 'border-[var(--sp-brand)] bg-[var(--sp-brand-soft)]/60'
                    : step.state === 'warning'
                      ? 'border-amber-300 bg-amber-50/70'
                      : step.state === 'done'
                        ? 'border-emerald-200 bg-emerald-50/40'
                        : 'border-[var(--sp-border)] bg-[var(--sp-surface-subtle)]'
                "
              >
                <span
                  class="w-6 h-6 rounded-full flex items-center justify-center text-xs font-semibold shrink-0 tabular-nums"
                  :class="
                    step.state === 'done'
                      ? 'bg-[var(--sp-success)] text-white'
                      : step.state === 'warning'
                        ? 'bg-amber-500 text-white'
                        : step.state === 'active'
                          ? 'bg-[var(--sp-brand)] text-white ring-4 ring-blue-100'
                          : 'bg-slate-200 text-slate-500'
                  "
                >
                  {{ step.state === 'done' ? '✓' : step.state === 'warning' ? '!' : idx + 1 }}
                </span>
                <div class="min-w-0">
                  <div class="text-xs font-semibold text-[var(--sp-ink)] truncate">{{ step.label }}</div>
                  <div class="text-[11px] text-[var(--sp-ink-muted)] truncate tabular-nums">
                    {{ step.sublabel }}
                  </div>
                </div>
              </div>
            </div>

            <!-- Published Immutable Audit Report Center (M4.1) -->
            <div
              v-if="runDetail.status === 'completed' && latestJsonReport"
              class="px-4 py-3 rounded-xl bg-emerald-50/70 border border-emerald-200 flex flex-wrap items-center justify-between gap-3"
            >
              <div class="space-y-0.5 min-w-0">
                <div class="flex items-center gap-2 text-xs font-semibold text-emerald-900">
                  <span>正式审计报告已不可变签发</span>
                  <span class="sp-pill sp-pill-success tabular-nums">
                    Rev.{{ latestJsonReport.report_revision }}
                  </span>
                </div>
                <div class="text-[11px] text-emerald-800/80 sp-mono truncate">
                  SHA-256: {{ latestJsonReport.content_sha256_hex.slice(0, 24) }}…
                </div>
              </div>
              <div class="flex flex-wrap items-center gap-2">
                <el-button
                  size="small"
                  type="primary"
                  :loading="exportingFormat === 'pdf'"
                  @click="exportAndDownloadReport('pdf')"
                >
                  {{ latestPdfReport ? '下载中文 PDF' : '生成并下载 PDF' }}
                </el-button>
                <el-button
                  size="small"
                  plain
                  :loading="exportingFormat === 'xlsx'"
                  @click="exportAndDownloadReport('xlsx')"
                >
                  {{ latestXlsxReport ? '下载 Excel' : '生成并下载 Excel' }}
                </el-button>
                <el-button
                  size="small"
                  text
                  :loading="exportingFormat === 'json'"
                  @click="exportAndDownloadReport('json')"
                >
                  JSON 原件
                </el-button>
              </div>
            </div>

            <!-- Cross-Document Consistency Alert (if any) -->
            <div
              v-if="runDetail.consistency_warnings && runDetail.consistency_warnings.length > 0"
              class="sp-notice sp-notice-warning space-y-1"
            >
              <div class="font-semibold">
                跨文档一致性校验发现 {{ runDetail.consistency_warnings.length }} 项冲突
              </div>
              <div v-for="conflict in runDetail.certificate_conflicts" :key="conflict.certificate_id" class="mt-2">
                <div class="font-medium">证书 {{ conflict.certificate_id }}：到期日不一致</div>
                <div class="mt-2 grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                  <button
                    v-for="source in conflict.evidence"
                    :key="[source.document_version_id, source.expiry_date].join('/')"
                    type="button"
                    class="min-w-0 rounded-lg border border-amber-200 bg-white p-3 text-left text-slate-800 hover:border-teal-600 focus-visible:outline-teal-600"
                    @click="openConflictSource(source)"
                  >
                    <span class="block truncate text-xs" :title="source.original_filename">{{ source.original_filename }}</span>
                    <strong class="my-1 block text-lg tabular-nums">{{ source.expiry_date }}</strong>
                    <span class="text-xs text-teal-800">{{ sourceLocation(source) }} · 查看原文 ↗</span>
                  </button>
                </div>
              </div>
              <div v-for="(w, i) in plainWarnings" :key="i">• {{ w }}</div>
            </div>

            <!-- Collapsible Technical & Budget Metadata -->
            <div
              v-if="showTechMeta"
              class="grid grid-cols-2 xl:grid-cols-4 gap-2 text-xs"
            >
              <div class="sp-kpi">
                <div class="text-[var(--sp-ink-subtle)]">已结算 / 预占预算</div>
                <div class="font-medium text-[var(--sp-ink)] tabular-nums mt-0.5">
                  ${{ runDetail.settled_usd }} / ${{ runDetail.reserved_usd }}
                </div>
              </div>
              <div class="sp-kpi">
                <div class="text-[var(--sp-ink-subtle)]">累计消耗 Token</div>
                <div class="font-medium text-[var(--sp-ink)] tabular-nums mt-0.5">
                  {{ runDetail.settled_tokens.toLocaleString() }}
                </div>
              </div>
              <div class="sp-kpi">
                <div class="text-[var(--sp-ink-subtle)]">状态图与规则版本</div>
                <div class="font-medium text-[var(--sp-ink)] sp-mono mt-0.5">
                  {{ runDetail.graph_version }} · {{ runDetail.rules_version }}
                </div>
              </div>
              <div class="sp-kpi">
                <div class="text-[var(--sp-ink-subtle)]">已签发报告</div>
                <div class="font-medium text-[var(--sp-ink)] sp-mono mt-0.5 truncate">
                  {{ runDetail.report_ids?.length ? `${runDetail.report_ids[0].slice(0, 12)}…` : '尚未签发' }}
                </div>
              </div>
            </div>
          </div>

          <!-- Lower Split: 4D Orthogonal Matrix + Collapsible Readable Timeline -->
          <div class="grid grid-cols-1 xl:grid-cols-12 gap-4 items-start">
            <!-- 4D Verification Matrix -->
            <div
              class="sp-card overflow-hidden"
              :class="showTimeline ? 'xl:col-span-8' : 'xl:col-span-12'"
            >
              <div class="px-4 py-3 border-b border-[var(--sp-border)] flex flex-wrap items-center justify-between gap-2">
                <h3 class="text-sm font-semibold text-[var(--sp-ink)] m-0">
                  检查项四维核验矩阵（{{ filteredFindings.length }}）
                </h3>
                <div class="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200 text-xs font-medium">
                  <button
                    type="button"
                    class="px-2.5 py-1 rounded-md border-0 cursor-pointer transition-colors"
                    :class="filterMode === 'all' ? 'bg-white text-[var(--sp-ink)] shadow-xs' : 'bg-transparent text-[var(--sp-ink-muted)]'"
                    @click="filterMode = 'all'"
                  >
                    全部 ({{ findings.length }})
                  </button>
                  <button
                    type="button"
                    class="px-2.5 py-1 rounded-md border-0 cursor-pointer transition-colors"
                    :class="filterMode === 'needs_review' ? 'bg-white text-[var(--sp-ink)] shadow-xs' : 'bg-transparent text-[var(--sp-ink-muted)]'"
                    @click="filterMode = 'needs_review'"
                  >
                    待复核 ({{ needsReviewCount }})
                  </button>
                  <button
                    type="button"
                    class="px-2.5 py-1 rounded-md border-0 cursor-pointer transition-colors"
                    :class="filterMode === 'fail' ? 'bg-white text-[var(--sp-ink)] shadow-xs' : 'bg-transparent text-[var(--sp-ink-muted)]'"
                    @click="filterMode = 'fail'"
                  >
                    不通过 ({{ failCount }})
                  </button>
                </div>
              </div>

              <!-- Matrix Header Row -->
              <div
                class="hidden sm:grid grid-cols-12 gap-2 px-4 py-2 bg-[var(--sp-surface-subtle)] border-b border-[var(--sp-border)] text-[11px] font-semibold text-[var(--sp-ink-subtle)]"
              >
                <div class="col-span-4">检查项</div>
                <div class="col-span-2">检索状态</div>
                <div class="col-span-2">引文核验</div>
                <div class="col-span-2">证据覆盖</div>
                <div class="col-span-2 text-right">最终结论</div>
              </div>

              <div v-if="filteredFindings.length === 0" class="py-12 text-center text-xs text-[var(--sp-ink-subtle)]">
                当前筛选条件下无检查项。
              </div>

              <div class="divide-y divide-[var(--sp-border)]">
                <div v-for="f in filteredFindings" :key="f.finding_id" class="bg-white">
                  <!-- Compact 4D Matrix Row -->
                  <div
                    class="grid grid-cols-1 sm:grid-cols-12 gap-2 px-4 py-3 items-center hover:bg-slate-50/70 cursor-pointer transition-colors"
                    @click="toggleExpand(f.finding_id)"
                  >
                    <div class="sm:col-span-4 min-w-0">
                      <div class="text-[13px] font-medium text-[var(--sp-ink)] truncate">
                        <span class="sp-mono text-xs text-[var(--sp-brand)] mr-1.5">{{ f.item_code }}</span>
                        {{ f.item_title }}
                      </div>
                    </div>
                    <div class="sm:col-span-2">
                      <span class="sp-pill" :class="pillClass(f.retrieval_status)">
                        {{ zhLabel(f.retrieval_status) }}
                      </span>
                    </div>
                    <div class="sm:col-span-2">
                      <span class="sp-pill" :class="pillClass(f.citation_verification_status)">
                        {{ zhLabel(f.citation_verification_status) }}
                      </span>
                    </div>
                    <div class="sm:col-span-2">
                      <span class="sp-pill" :class="pillClass(f.evidence_coverage_status)">
                        {{ zhLabel(f.evidence_coverage_status) }}
                      </span>
                    </div>
                    <div class="sm:col-span-2 flex items-center justify-end gap-1.5">
                      <span class="sp-pill" :class="pillClass(f.final_verdict)">
                        {{ zhLabel(f.final_verdict) }}
                      </span>
                    </div>
                  </div>

                  <!-- Expanded Finding Summary, Server Citations & Override Button -->
                  <div
                    v-if="expandedFindingIds.has(f.finding_id)"
                    class="px-4 pb-4 pt-2 bg-[var(--sp-surface-subtle)] border-t border-slate-100 space-y-2.5"
                  >
                    <div class="flex items-start justify-between gap-3">
                      <p class="text-xs text-[var(--sp-ink-muted)] m-0 leading-relaxed">{{ f.summary }}</p>
                      <div class="flex items-center gap-1.5 shrink-0">
                        <el-button
                          v-if="['running', 'awaiting_approval'].includes(runDetail.status)"
                          size="small"
                          plain
                          @click.stop="openOverride(f)"
                        >
                          人工覆写
                        </el-button>
                        <el-button
                          v-if="runDetail.status === 'completed' && latestJsonReport"
                          size="small"
                          type="warning"
                          plain
                          @click.stop="openCreateCapa(f)"
                        >
                          发起 CAPA 整改
                        </el-button>
                      </div>
                    </div>

                    <div v-if="f.citations && f.citations.length > 0" class="space-y-1.5">
                      <div
                        v-for="cit in f.citations"
                        :key="cit.citation_id"
                        class="p-2.5 rounded-lg bg-white border border-[var(--sp-border)] text-xs"
                      >
                        <div class="flex items-center justify-between text-[11px] text-[var(--sp-ink-subtle)] mb-1">
                          <span class="font-medium text-[var(--sp-ink)]">
                            {{ cit.original_filename }}
                            <span v-if="cit.anchor_json?.page" class="text-[var(--sp-brand)] ml-1 tabular-nums">
                              · 第 {{ cit.anchor_json.page }} 页
                            </span>
                          </span>
                          <span class="sp-pill" :class="pillClass(cit.verification_status)">
                            {{ zhLabel(cit.verification_status) }}
                          </span>
                        </div>
                        <div v-if="!cit.redacted" class="text-[var(--sp-ink-muted)] leading-relaxed">
                          “{{ cit.server_excerpt }}”
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <!-- Collapsible Human-Readable SSE Timeline -->
            <div v-if="showTimeline" class="xl:col-span-4 sp-card p-4 space-y-3">
              <div class="flex items-center justify-between">
                <h3 class="text-sm font-semibold text-[var(--sp-ink)] m-0">执行动态</h3>
                <button
                  type="button"
                  class="text-[11px] text-[var(--sp-ink-subtle)] hover:text-[var(--sp-ink)] border-0 bg-transparent cursor-pointer"
                  @click="showRawEvents = !showRawEvents"
                >
                  {{ showRawEvents ? '业务视图' : '原始事件' }}
                </button>
              </div>

              <div v-if="liveEvents.length === 0" class="py-8 text-center text-xs text-[var(--sp-ink-subtle)]">
                {{
                  ['queued', 'running', 'resuming'].includes(runDetail.status)
                    ? '正在等待实时事件推送…'
                    : `已完成至事件序号 #${runDetail.snapshot_seq ?? 0}`
                }}
              </div>

              <div v-else class="space-y-2.5 max-h-[380px] overflow-y-auto pr-1">
                <div
                  v-for="(ev, idx) in liveEvents.slice(0, 25)"
                  :key="ev.seq ?? idx"
                  class="flex items-start gap-2.5 text-xs"
                >
                  <span
                    class="w-2 h-2 rounded-full mt-1.5 shrink-0"
                    :class="
                      ev.event === 'approval_ready' || ev.event === 'run_completed'
                        ? 'bg-[var(--sp-brand)]'
                        : ev.event === 'consistency_checked'
                          ? 'bg-amber-500'
                          : 'bg-[var(--sp-success)]'
                    "
                  ></span>
                  <div class="min-w-0 flex-1">
                    <div class="text-[var(--sp-ink)] leading-snug">
                      <span class="sp-mono text-[11px] text-[var(--sp-ink-subtle)] mr-1">#{{ ev.seq ?? '-' }}</span>
                      <span>{{ humanizeEvent(ev) }}</span>
                    </div>
                    <pre
                      v-if="showRawEvents"
                      class="mt-1 p-1.5 rounded bg-slate-50 border border-slate-200 text-[10px] text-slate-600 sp-mono overflow-x-auto m-0"
                    >{{ JSON.stringify(ev) }}</pre>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </template>
      </div>
    </div>

    <!-- Finding Override Modal -->
    <el-dialog v-model="overrideDialogOpen" title="人工覆写检查项结论" width="480px">
      <div v-if="overrideTarget" class="space-y-3">
        <div class="text-xs text-[var(--sp-ink-muted)]">
          <span class="sp-mono text-[var(--sp-brand)] mr-1">{{ overrideTarget.item_code }}</span>
          {{ overrideTarget.item_title }}
        </div>
        <el-form label-position="top">
          <div class="grid grid-cols-2 gap-3">
            <el-form-item label="最终结论">
              <el-select v-model="overrideForm.final_verdict" class="w-full">
                <el-option value="pass" label="通过" />
                <el-option value="fail" label="不通过" />
                <el-option value="partial" label="部分符合" />
                <el-option value="needs_review" label="待复核" />
              </el-select>
            </el-form-item>
            <el-form-item label="风险级别">
              <el-select v-model="overrideForm.final_severity" class="w-full">
                <el-option value="critical" label="极高" />
                <el-option value="major" label="主要" />
                <el-option value="minor" label="次要" />
                <el-option value="observation" label="观察项" />
              </el-select>
            </el-form-item>
          </div>
          <el-form-item label="覆写依据说明" required>
            <el-input
              v-model="overrideForm.override_notes"
              type="textarea"
              :rows="3"
              placeholder="说明人工修订理由，该操作将自动记录至职责分离历史并生成新审批版本…"
            />
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <el-button @click="overrideDialogOpen = false" :disabled="overrideSubmitting">取消</el-button>
        <el-button type="primary" :loading="overrideSubmitting" @click="submitOverride">
          确认覆写
        </el-button>
      </template>
    </el-dialog>

    <!-- Create CAPA Modal (M4.1) -->
    <el-dialog v-model="capaDialogOpen" title="发起 CAPA 整改单" width="500px">
      <el-form label-position="top">
        <el-form-item label="整改标题" required>
          <el-input v-model="capaForm.title" />
        </el-form-item>
        <div class="grid grid-cols-2 gap-3">
          <el-form-item label="严重程度">
            <el-select v-model="capaForm.severity" class="w-full">
              <el-option value="critical" label="极高风险" />
              <el-option value="high" label="高风险" />
              <el-option value="medium" label="中风险" />
              <el-option value="low" label="低风险" />
            </el-select>
          </el-form-item>
          <el-form-item label="整改截止日期">
            <el-input v-model="capaForm.due_date" type="date" />
          </el-form-item>
        </div>
        <el-form-item label="整改责任人" required>
          <el-select
            v-if="tenantMembers.length > 0"
            v-model="capaForm.assignee_user_id"
            class="w-full"
            placeholder="选择租户成员"
          >
            <el-option
              v-for="m in tenantMembers"
              :key="m.user_id"
              :label="`${m.display_name} (${m.email})`"
              :value="m.user_id"
            />
          </el-select>
          <el-input
            v-else
            v-model="capaForm.assignee_user_id"
            placeholder="责任人用户 ID（默认为当前登录用户）"
          />
        </el-form-item>
        <el-form-item label="问题描述与整改要求">
          <el-input v-model="capaForm.description" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="capaDialogOpen = false" :disabled="capaSubmitting">取消</el-button>
        <el-button type="primary" :loading="capaSubmitting" @click="submitCreateCapa">
          创建整改单
        </el-button>
      </template>
    </el-dialog>
  </div>
  <el-dialog v-model="conflictDialog" title="冲突证据原文" width="min(94vw, 920px)" destroy-on-close>
    <template v-if="conflictSource?.kind === 'pdf'">
      <div style="height: 66vh">
        <PdfEvidenceViewer
          :document-id="conflictSource.document_id"
          :version-id="conflictSource.document_version_id"
          :filename="conflictSource.original_filename"
          :highlight-provenance="conflictSource.anchor as PdfOverlayProvenance"
          :highlight-label="`证书到期日 · ${conflictSource.expiry_date}`"
        />
      </div>
    </template>
    <template v-else-if="conflictSource">
      <div class="font-medium">{{ conflictSource.original_filename }}</div>
      <div v-if="conflictSource.kind === 'docx'">正文第 {{ Number(conflictSource.anchor?.paragraph_index) + 1 }} 段</div>
      <div v-else>{{ conflictSource.sheet_name }}!{{ conflictSource.cell }}</div>
      <div v-if="sourceError" role="alert">原文无法核实。请检查解析版本是否变化、证据位置和访问权限。</div>
      <div v-else-if="sourceValue !== null" class="sp-notice sp-notice-warning mt-2">{{ sourceValue }}</div>
      <div v-else>正在读取原文…</div>
    </template>
  </el-dialog>
</template>
