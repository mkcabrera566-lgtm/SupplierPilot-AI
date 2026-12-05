<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ApiError,
  apiFetch,
  subscribeJobStream,
  type ApprovalQueueItem,
  type AuditProjectDetail,
  type AuditProjectItem,
  type AuditRunSummary,
  type AuditTemplateItem,
  type DocumentDetailResponse,
  type DocumentItem,
  type UploadDocumentResponse,
} from '../api/client'
import { useAuthStore } from '../stores/auth'

interface ReviewerCandidate {
  user_id: string
  display_name: string
  role_label: string
}

interface OrchestrationFileSlot {
  slotId: string
  name: string
  size: number
  status: 'pending' | 'uploading' | 'parsing' | 'complete' | 'partial' | 'failed'
  progressPct: number
  stage: string
  documentId?: string
  versionId?: string
  jobId?: string
  linked?: boolean
  errorDetail?: string | null
}

type ReadinessMode = 'strict' | 'allow_degraded'

interface QuickAuditSession {
  operationId: string
  templateId: string
  targetName: string
  projectTitle: string
  reviewerUserId: string
  projectId?: string
  supplierId?: string
  launchIdempotencyKey: string
  launchReadinessMode?: ReadinessMode
  files: OrchestrationFileSlot[]
}

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const loading = ref(true)
const templates = ref<AuditTemplateItem[]>([])
const projects = ref<AuditProjectItem[]>([])
const documents = ref<DocumentItem[]>([])
const pendingApprovals = ref<ApprovalQueueItem[]>([])
const recentRuns = ref<(AuditRunSummary & { project_title: string; supplier_name: string })[]>([])
const reviewerCandidates = ref<ReviewerCandidate[]>([])

// One-Click Smart Audit Studio state
const selectedTemplateId = ref('')
const selectedReviewerId = ref('')
const targetName = ref('')
const projectTitle = ref('')
const droppedFiles = ref<File[]>([])
const isDragOver = ref(false)
const showRulePreview = ref(false)
const launching = ref(false)
const launchStage = ref('')
const launchProgress = ref(0)
const activeSession = ref<QuickAuditSession | null>(null)
const launchBlockedReason = ref('')
const activeJobCtrls = new Map<string, AbortController>()

const QUICK_BUDGET_USD = '25.000000'
const QUICK_BUDGET_TOKENS = 500000

const sessionStorageKey = computed(() =>
  auth.principal ? `sp_quick_audit:${auth.principal.tenant_id}:${auth.principal.user_id}` : '',
)

function persistSession(s: QuickAuditSession | null) {
  activeSession.value = s
  const k = sessionStorageKey.value
  if (!k) return
  try {
    if (s) {
      sessionStorage.setItem(k, JSON.stringify(s))
    } else {
      sessionStorage.removeItem(k)
    }
  } catch {
    // Ignore storage quota errors
  }
}

function restoreSession() {
  const k = sessionStorageKey.value
  if (!k) return
  try {
    const raw = sessionStorage.getItem(k)
    if (!raw) return
    const parsed = JSON.parse(raw) as QuickAuditSession & { runAttempt?: number }
    if (parsed && parsed.operationId) {
      const { runAttempt, ...saved } = parsed
      // Preserve the last key sent by wizards saved before launch keys were stored explicitly.
      saved.launchIdempotencyKey ||= `qa-${saved.operationId}-run-${runAttempt ?? 1}`
      if (runAttempt && saved.projectId) {
        saved.launchReadinessMode ??= runAttempt > 1 ? 'allow_degraded' : 'strict'
      }
      persistSession(saved)
      if (parsed.templateId) selectedTemplateId.value = parsed.templateId
      if (parsed.targetName) targetName.value = parsed.targetName
      if (parsed.projectTitle) projectTitle.value = parsed.projectTitle
      if (parsed.reviewerUserId) selectedReviewerId.value = parsed.reviewerUserId
    }
  } catch {
    // Ignore malformed saved state
  }
}

function clearJobStreams() {
  for (const ctrl of activeJobCtrls.values()) {
    ctrl.abort()
  }
  activeJobCtrls.clear()
}

function discardActiveSession() {
  clearJobStreams()
  launchBlockedReason.value = ''
  persistSession(null)
  ElMessage.info('已清理未完成的审查会话')
}

onBeforeUnmount(clearJobStreams)

const canStartAudit = computed(() =>
  ['tenant_admin', 'audit_manager', 'auditor'].includes(auth.principal?.role || ''),
)
const canViewApprovals = computed(() =>
  ['reviewer', 'audit_manager', 'tenant_admin'].includes(auth.principal?.role || ''),
)

interface ScenarioMeta {
  code: string
  tag: string
  accent: string
  bg: string
  desc: string
  placeholderTarget: string
  placeholderTitle: string
}

const SCENARIO_STYLE: Record<string, ScenarioMeta> = {
  'ISO-9001-QMS': {
    code: 'ISO-9001-QMS',
    tag: '供应链质量',
    accent: 'text-blue-700',
    bg: 'bg-blue-50 border-blue-200',
    desc: '核验 ISO 9001 证照有效期、生产范围一致性与跨文档日期冲突',
    placeholderTarget: '例如：鼎峰精密科技股份有限公司',
    placeholderTitle: '2026 年度供应商质量准入审查',
  },
  'CONTRACT-RISK': {
    code: 'CONTRACT-RISK',
    tag: '法务合同',
    accent: 'text-violet-700',
    bg: 'bg-violet-50 border-violet-200',
    desc: '扫描违约赔偿上限、付款验收条件、知识产权归属与单方解约陷阱',
    placeholderTarget: '例如：星河智造年度框架采购合同',
    placeholderTitle: '采购框架合同法务风控审查',
  },
  'TENDER-AUDIT': {
    code: 'TENDER-AUDIT',
    tag: '招投标风控',
    accent: 'text-amber-700',
    bg: 'bg-amber-50 border-amber-200',
    desc: '逐项核查 ★ 实质性条款响应、报价汇总一致性与签章防废标项',
    placeholderTarget: '例如：智慧园区弱电工程投标文件',
    placeholderTitle: '招投标文件合规与废标风险核查',
  },
  'EHS-ESG': {
    code: 'EHS-ESG',
    tag: '环保与安全',
    accent: 'text-emerald-700',
    bg: 'bg-emerald-50 border-emerald-200',
    desc: '审查 ISO 14001/45001、排污许可、危化品 MSDS 与消防安全合规',
    placeholderTarget: '例如：华东制造基地二期厂区',
    placeholderTitle: 'EHS 环保安全与 ESG 专项审查',
  },
}

function metaFor(tpl: AuditTemplateItem): ScenarioMeta {
  const key = tpl.standard_code || ''
  return (
    SCENARIO_STYLE[key] || {
      code: key || 'CUSTOM',
      tag: '自定义规则',
      accent: 'text-slate-700',
      bg: 'bg-slate-50 border-slate-200',
      desc: `包含 ${tpl.items.length} 条自定义企业合规检查项`,
      placeholderTarget: '输入审查对象或合作方名称',
      placeholderTitle: `${tpl.name} · 专项审查`,
    }
  )
}

const selectedTemplate = computed(
  () => templates.value.find((t) => t.id === selectedTemplateId.value) ?? templates.value[0] ?? null,
)

const riskBreakdown = computed(() => {
  let low = 0
  let medium = 0
  let high = 0
  for (const r of recentRuns.value) {
    if (r.risk_tier === 'low') low++
    else if (r.risk_tier === 'high' || r.risk_tier === 'critical') high++
    else medium++
  }
  const total = Math.max(1, low + medium + high)
  return {
    low,
    medium,
    high,
    lowPct: Math.round((low / total) * 100),
    medPct: Math.round((medium / total) * 100),
    highPct: Math.round((high / total) * 100),
  }
})

const indexedRate = computed(() => {
  if (documents.value.length === 0) return 100
  const ok = documents.value.filter((d) =>
    ['complete', 'partial'].includes(d.latest_version?.latest_parse_status || ''),
  ).length
  return Math.round((ok / documents.value.length) * 100)
})

function onDropFiles(ev: DragEvent) {
  isDragOver.value = false
  const list = Array.from(ev.dataTransfer?.files || [])
  appendFiles(list)
}

function onPickFiles(ev: Event) {
  const input = ev.target as HTMLInputElement
  const list = Array.from(input.files || [])
  appendFiles(list)
  input.value = ''
}

function appendFiles(files: File[]) {
  const allowed = ['.pdf', '.docx', '.xlsx', '.xls']
  for (const f of files) {
    const low = f.name.toLowerCase()
    if (!allowed.some((ext) => low.endsWith(ext))) {
      ElMessage.warning(`暂不支持「${f.name}」，请上传 PDF / Word / Excel`)
      continue
    }
    if (!droppedFiles.value.some((x) => x.name === f.name && x.size === f.size)) {
      droppedFiles.value.push(f)
    }
  }
}

function removeFile(idx: number) {
  droppedFiles.value.splice(idx, 1)
}

function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
  return `${Math.max(1, Math.round(bytes / 1024))} KB`
}

function syncSlotFromDocDetail(slot: OrchestrationFileSlot, det: DocumentDetailResponse): boolean {
  const ver = (det.versions || []).find((v) => v.id === slot.versionId) || det.versions?.[0]
  const st = ver?.latest_parse_status || ver?.latest_job_status || ''
  if (st === 'complete') {
    slot.status = 'complete'
    slot.progressPct = 100
    slot.stage = '解析与索引完成'
    slot.errorDetail = null
    return true
  }
  if (st === 'partial') {
    slot.status = 'partial'
    slot.progressPct = 100
    slot.stage = '部分解析完成（含告警）'
    return true
  }
  if (st === 'failed' || st === 'cancelled') {
    slot.status = 'failed'
    slot.stage = '解析失败'
    slot.errorDetail = slot.errorDetail || '文档解析未通过，请重试或检查源文件'
    return true
  }
  return false
}

async function waitSlotParsed(slot: OrchestrationFileSlot, timeoutMs = 90000): Promise<void> {
  if (slot.status === 'complete' || slot.status === 'partial' || slot.status === 'failed') {
    return
  }
  if (!slot.documentId || !slot.versionId) return

  // Check current persisted state first via targeted document detail (avoids /documents LIMIT 100)
  try {
    const det = await apiFetch<DocumentDetailResponse>(`/api/v1/documents/${slot.documentId}`)
    if (syncSlotFromDocDetail(slot, det)) {
      persistSession(activeSession.value)
      return
    }
  } catch {
    // Continue to SSE wait
  }

  await new Promise<void>((resolve) => {
    let settled = false
    const done = () => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      const c = activeJobCtrls.get(slot.slotId)
      if (c) {
        c.abort()
        activeJobCtrls.delete(slot.slotId)
      }
      persistSession(activeSession.value)
      resolve()
    }

    const timer = setTimeout(async () => {
      try {
        const det = await apiFetch<DocumentDetailResponse>(`/api/v1/documents/${slot.documentId}`)
        if (!syncSlotFromDocDetail(slot, det)) {
          slot.stage = '解析耗时较长，可稍后点击继续或重新检查'
          slot.errorDetail = '等待超时（后台可能仍在执行 OCR）'
        }
      } catch {
        slot.errorDetail = '等待超时'
      }
      done()
    }, timeoutMs)

    if (slot.jobId) {
      const ctrl = subscribeJobStream(
        slot.jobId,
        async (ev) => {
          slot.progressPct = Math.max(slot.progressPct, Number(ev.progress_pct || 0))
          slot.stage = ev.stage || ev.status || '解析中'
          if (ev.status === 'completed' || ev.status === 'failed' || ev.status === 'cancelled') {
            if (ev.error_detail) slot.errorDetail = ev.error_detail
            try {
              const det = await apiFetch<DocumentDetailResponse>(`/api/v1/documents/${slot.documentId}`)
              syncSlotFromDocDetail(slot, det)
            } catch {
              slot.status = ev.status === 'completed' ? 'complete' : 'failed'
            }
            done()
          } else {
            persistSession(activeSession.value)
          }
        },
        async () => {
          try {
            const det = await apiFetch<DocumentDetailResponse>(`/api/v1/documents/${slot.documentId}`)
            if (syncSlotFromDocDetail(slot, det)) {
              done()
            }
          } catch {
            // Keep waiting until timeout
          }
        },
      )
      activeJobCtrls.set(slot.slotId, ctrl)
    } else {
      // Fallback targeted poll when no jobId available
      const poll = async () => {
        while (!settled) {
          await new Promise((r) => setTimeout(r, 1500))
          if (settled) break
          try {
            const det = await apiFetch<DocumentDetailResponse>(`/api/v1/documents/${slot.documentId}`)
            if (syncSlotFromDocDetail(slot, det)) {
              done()
              break
            }
          } catch {
            // retry
          }
        }
      }
      void poll()
    }
  })
}

async function retrySlotReparse(slot: OrchestrationFileSlot) {
  if (!slot.documentId || !slot.versionId) return
  try {
    const res = await apiFetch<{ job_id: string }>(
      `/api/v1/documents/${slot.documentId}/versions/${slot.versionId}/reparse`,
      { method: 'POST' },
    )
    slot.jobId = res.job_id
    slot.status = 'parsing'
    slot.progressPct = 10
    slot.stage = '已重新排队解析…'
    slot.errorDetail = null
    launchBlockedReason.value = ''
    persistSession(activeSession.value)
    await waitSlotParsed(slot)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '重新解析失败')
  }
}

async function launchOneClickAudit(readinessMode: ReadinessMode = 'strict') {
  if (launching.value) return
  if (!selectedTemplate.value) {
    ElMessage.warning('请先选择一个合规审查场景')
    return
  }
  const resumingExisting = Boolean(activeSession.value?.projectId)
  if (!resumingExisting && droppedFiles.value.length === 0) {
    ElMessage.warning('请先拖入或选择至少 1 份待审查的 PDF / Word / Excel 文件')
    return
  }

  const meta = metaFor(selectedTemplate.value)
  const finalTarget =
    targetName.value.trim() ||
    activeSession.value?.targetName ||
    droppedFiles.value[0]?.name.replace(/\.(pdf|docx|xlsx|xls)$/i, '').slice(0, 40) ||
    '未命名审查对象'
  const finalTitle =
    projectTitle.value.trim() ||
    activeSession.value?.projectTitle ||
    `${finalTarget} · ${selectedTemplate.value.name}`

  let sess: QuickAuditSession
  if (activeSession.value) {
    sess = activeSession.value
  } else {
    const opId =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(16).slice(2, 10)}`
    sess = {
      operationId: opId,
      templateId: selectedTemplate.value.id,
      targetName: finalTarget,
      projectTitle: finalTitle,
      reviewerUserId: selectedReviewerId.value,
      launchIdempotencyKey: `qa-${opId}-run-1`,
      files: droppedFiles.value.map((f, idx) => ({
        slotId: `f${idx}`,
        name: f.name,
        size: f.size,
        status: 'pending',
        progressPct: 0,
        stage: '等待上传',
      })),
    }
    persistSession(sess)
  }

  launching.value = true
  launchBlockedReason.value = ''
  launchProgress.value = 12
  launchStage.value = sess.projectId
    ? '正在恢复审查会话并检查已上传文件状态…'
    : '正在创建审查项目并绑定合规规则清单…'

  try {
    // 1. Create project once (reused on resume/retry)
    if (!sess.projectId) {
      const proj = await apiFetch<AuditProjectDetail>('/api/v1/projects/quick-setup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          target_name: sess.targetName,
          project_title: sess.projectTitle,
          template_id: sess.templateId,
          reviewer_user_id: sess.reviewerUserId || null,
          category: meta.tag,
        }),
      })
      sess.projectId = proj.id
      sess.supplierId = proj.supplier_id
      persistSession(sess)
    }

    // 2. Upload any pending files using stable deterministic Idempotency-Key
    const total = Math.max(1, sess.files.length)
    for (let i = 0; i < sess.files.length; i++) {
      const slot = sess.files[i]
      if (!slot.versionId) {
        const localFile = droppedFiles.value.find((f) => f.name === slot.name && f.size === slot.size)
        if (!localFile) {
          slot.status = 'failed'
          slot.errorDetail = '页面刷新后需重新选择未上传的本地文件'
          persistSession(sess)
          continue
        }
        slot.status = 'uploading'
        slot.stage = '正在上传原件…'
        launchStage.value = `正在上传并关联文件 (${i + 1}/${total})：${slot.name}`
        launchProgress.value = 20 + Math.round(((i + 0.5) / total) * 30)
        const fd = new FormData()
        fd.append('file', localFile)
        fd.append('title', localFile.name)
        if (sess.supplierId) fd.append('supplier_id', sess.supplierId)
        const up = await apiFetch<UploadDocumentResponse>('/api/v1/documents/upload', {
          method: 'POST',
          headers: { 'Idempotency-Key': `qa-${sess.operationId}-up-${slot.slotId}` },
          body: fd,
        })
        slot.documentId = up.document_id
        slot.versionId = up.version_id
        slot.jobId = up.job_id || undefined
        slot.status = 'parsing'
        slot.progressPct = 15
        slot.stage = '已入队解析…'
        persistSession(sess)
      }
      if (slot.versionId && !slot.linked) {
        await apiFetch(`/api/v1/projects/${sess.projectId}/documents/${slot.versionId}`, {
          method: 'POST',
        })
        slot.linked = true
        persistSession(sess)
      }
    }

    // 3. Track per-file parse/OCR progress via Job SSE + targeted document detail
    launchStage.value = '正在逐文件监听解析、扫描件 OCR 与三路索引进度…'
    launchProgress.value = 62
    if (!sess.launchReadinessMode) {
      await Promise.all(sess.files.map((slot) => waitSlotParsed(slot)))
    }

    const notComplete = sess.files.filter((s) => s.status !== 'complete')
    const usable = sess.files.filter((s) => s.status === 'complete' || s.status === 'partial')
    if (!sess.launchReadinessMode && readinessMode === 'strict' && notComplete.length > 0) {
      launchBlockedReason.value =
        usable.length > 0
          ? `${notComplete.length} 份文件未完全就绪（可重试单文件解析，或明确确认仅用已就绪部分降级启动）。`
          : '所有文件解析均未就绪或已失败，请点击单文件「重新解析」后再启动审查。'
      ElMessage.warning(launchBlockedReason.value)
      return
    }

    // 4. Kick off LangGraph Audit Run with stable deterministic Idempotency-Key
    launchStage.value = '正在启动 AI 逐条合规审查与跨文档冲突检测…'
    launchProgress.value = 88
    sess.launchReadinessMode ??= readinessMode
    persistSession(sess)
    const run = await apiFetch<AuditRunSummary>(`/api/v1/projects/${sess.projectId}/runs`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Idempotency-Key': sess.launchIdempotencyKey,
      },
      body: JSON.stringify({
        budget_cap_usd: QUICK_BUDGET_USD,
        budget_cap_tokens: QUICK_BUDGET_TOKENS,
        readiness_mode: sess.launchReadinessMode,
      }),
    })

    const targetProjectId = sess.projectId
    launchProgress.value = 100
    droppedFiles.value = []
    targetName.value = ''
    projectTitle.value = ''
    launchBlockedReason.value = ''
    persistSession(null)
    ElMessage.success('智能合规审查已启动，正在实时生成体检结果！')
    await router.push({ path: '/runs', query: { projectId: targetProjectId, runId: run.id } })
  } catch (err) {
    if (err instanceof ApiError && err.code === 'EVIDENCE_NOT_READY') {
      delete sess.launchReadinessMode
      persistSession(sess)
      launchBlockedReason.value = err.message
    }
    ElMessage.error(err instanceof Error ? err.message : '一键启动审查失败')
  } finally {
    launching.value = false
    launchStage.value = ''
    launchProgress.value = 0
  }
}

function statusLabel(st: string | null | undefined): string {
  const map: Record<string, string> = {
    queued: '排队中',
    running: 'AI 审查中',
    awaiting_approval: '待双屏复核',
    resuming: '签发报告中',
    completed: '已签发归档',
    failed: '执行失败',
    low: '低风险',
    medium: '中风险',
    high: '高风险',
    critical: '极高风险',
  }
  return st ? map[st] || st : '—'
}

function pillClass(st: string | null | undefined): string {
  if (!st) return 'sp-pill-neutral'
  if (['completed', 'low'].includes(st)) return 'sp-pill-success'
  if (['awaiting_approval', 'medium'].includes(st)) return 'sp-pill-warning'
  if (['failed', 'high', 'critical'].includes(st)) return 'sp-pill-danger'
  return 'sp-pill-info'
}

async function loadAll() {
  loading.value = true
  try {
    restoreSession()
    // Ensure all 4 built-in enterprise compliance playbooks exist for this tenant
    let tpls = await apiFetch<AuditTemplateItem[]>('/api/v1/templates')
    const requiredCodes = ['ISO-9001-QMS', 'CONTRACT-RISK', 'TENDER-AUDIT', 'EHS-ESG']
    const existingCodes = new Set(tpls.map((t) => t.standard_code || ''))
    const missingAnyPreset = requiredCodes.some((c) => !existingCodes.has(c))
    if (missingAnyPreset && canStartAudit.value) {
      try {
        tpls = await apiFetch<AuditTemplateItem[]>('/api/v1/templates/bootstrap-presets', {
          method: 'POST',
        })
      } catch {
        // Non-fatal
      }
    }
    templates.value = tpls

    // Prioritize URL query.templateId (from TemplatesView) unless an active in-progress session owns it
    const qTpl = typeof route.query.templateId === 'string' ? route.query.templateId : ''
    if (qTpl && !activeSession.value?.projectId && tpls.some((t) => t.id === qTpl)) {
      selectedTemplateId.value = qTpl
    } else if ((!selectedTemplateId.value || !tpls.some((t) => t.id === selectedTemplateId.value)) && tpls.length > 0) {
      const preferred =
        tpls.find((t) => t.standard_code === 'ISO-9001-QMS') ||
        tpls.find((t) => t.standard_code === 'CONTRACT-RISK') ||
        tpls[0]
      selectedTemplateId.value = preferred.id
    }

    if (canStartAudit.value) {
      try {
        reviewerCandidates.value = await apiFetch<ReviewerCandidate[]>(
          '/api/v1/projects/reviewer-candidates',
        )
      } catch {
        reviewerCandidates.value = []
      }
    }

    const [projs, docs] = await Promise.all([
      apiFetch<AuditProjectItem[]>('/api/v1/projects'),
      apiFetch<DocumentItem[]>('/api/v1/documents'),
    ])
    projects.value = projs
    documents.value = docs

    if (canViewApprovals.value) {
      try {
        pendingApprovals.value = await apiFetch<ApprovalQueueItem[]>('/api/v1/approvals?status=pending')
      } catch {
        pendingApprovals.value = []
      }
    }

    const runResults = await Promise.all(
      projs.slice(0, 5).map(async (p) => {
        try {
          const rs = await apiFetch<AuditRunSummary[]>(`/api/v1/projects/${p.id}/runs`)
          return rs.slice(0, 2).map((r) => ({
            ...r,
            project_title: p.title,
            supplier_name: p.supplier_name,
          }))
        } catch {
          return []
        }
      }),
    )
    recentRuns.value = runResults
      .flat()
      .sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''))
      .slice(0, 6)
  } finally {
    loading.value = false
  }
}

onMounted(loadAll)
</script>

<template>
  <div class="space-y-6" v-loading="loading">
    <section class="space-y-4">
      <header class="sp-page-header">
        <div>
          <h1>智能合规审查台</h1>
          <p>选择审查场景，上传合同、标书或证照，启动带原文引证的合规审查。</p>
        </div>
        <div class="sp-actions">
          <el-button plain size="small" @click="router.push('/templates')">
            管理审查规则库 ({{ templates.length }})
          </el-button>
          <el-button plain size="small" @click="router.push('/workbench')">
            AI 证据快问
          </el-button>
        </div>
      </header>

      <div v-if="canStartAudit" class="sp-card sp-launchpad">
        <ol class="sp-launch-steps" aria-label="审查流程">
          <li :aria-current="!launching && !activeSession?.projectId && !droppedFiles.length ? 'step' : undefined">
            <span>1</span> 配置场景
          </li>
          <li :aria-current="(launching ? launchProgress < 88 : activeSession?.projectId || droppedFiles.length) ? 'step' : undefined">
            <span>2</span> 上传与解析
          </li>
          <li :aria-current="launching && launchProgress >= 88 ? 'step' : undefined">
            <span>3</span> 启动审查
          </li>
        </ol>

        <div class="sp-scenario-grid">
          <button
            v-for="tpl in templates.slice(0, 4)"
            :key="tpl.id"
            type="button"
            class="sp-card-interactive sp-scenario"
            :aria-pressed="selectedTemplate?.id === tpl.id"
            @click="selectedTemplateId = tpl.id"
          >
            <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
              <span
                class="inline-flex items-center px-2 py-0.5 rounded-md text-[11px] font-semibold border"
                :class="[metaFor(tpl).bg, metaFor(tpl).accent]"
              >
                {{ metaFor(tpl).tag }}
              </span>
              <span class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">
                {{ tpl.items.length }} 项规则
              </span>
            </div>
            <div class="text-[13.5px] font-semibold text-[var(--sp-ink)] leading-snug">
              {{ tpl.name }}
            </div>
            <p class="text-xs text-[var(--sp-ink-muted)] mt-1.5 mb-0 leading-relaxed">
              {{ metaFor(tpl).desc }}
            </p>
          </button>
        </div>

        <!-- Optional Inline Checklist Preview -->
        <div v-if="selectedTemplate" class="flex items-center justify-between text-xs">
          <button
            type="button"
            class="text-[var(--sp-brand)] hover:underline border-0 bg-transparent cursor-pointer p-0 font-medium"
            @click="showRulePreview = !showRulePreview"
          >
            {{ showRulePreview ? '收起本次审查条款 ▴' : `查看「${selectedTemplate.name}」的 ${selectedTemplate.items.length} 条具体检查项 ▾` }}
          </button>

        </div>

        <div
          v-if="showRulePreview && selectedTemplate"
          class="p-3.5 rounded-xl bg-white/90 border border-[var(--sp-border)] grid grid-cols-1 md:grid-cols-2 gap-2.5"
        >
          <div
            v-for="item in selectedTemplate.items"
            :key="item.item_code"
            class="p-2.5 rounded-lg bg-[var(--sp-surface-subtle)] border border-slate-100 text-xs"
          >
            <div class="flex items-center gap-2 font-semibold text-[var(--sp-ink)]">
              <span class="sp-mono text-[11px] text-[var(--sp-brand)]">{{ item.item_code }}</span>
              <span class="truncate">{{ item.title }}</span>
            </div>
            <div class="text-[11px] text-[var(--sp-ink-muted)] mt-1 leading-relaxed">
              {{ item.requirement_text }}
            </div>
          </div>
        </div>

        <!-- Step 2: Drag & Drop Upload + Target Name + Launch CTA -->
        <div class="sp-launch-grid">
          <div class="sp-upload-column">
            <div
              class="sp-dropzone"
              :class="{ 'is-drag-over': isDragOver }"
              @dragover.prevent="isDragOver = true"
              @dragleave.prevent="isDragOver = false"
              @drop.prevent="onDropFiles"
            >
              <div class="flex flex-wrap items-center justify-between gap-3">
                <div class="flex items-center gap-3">
                  <div class="w-10 h-10 rounded-xl bg-[var(--sp-brand-soft)] text-[var(--sp-brand)] flex items-center justify-center shrink-0">
                    <svg class="w-5 h-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">
                      <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                      <polyline points="17 8 12 3 7 8" />
                      <line x1="12" y1="3" x2="12" y2="15" />
                    </svg>
                  </div>
                  <div>
                    <div class="text-[13.5px] font-semibold text-[var(--sp-ink)]">
                      将待审查文件拖放到此处（支持批量上传）
                    </div>
                    <div class="text-xs text-[var(--sp-ink-subtle)] mt-0.5">
                      支持 PDF（含扫描件离线 OCR）、Word (.docx)、Excel (.xlsx/.xls)
                    </div>
                  </div>
                </div>
                <label class="sp-file-picker">
                  <input
                    type="file"
                    multiple
                    accept=".pdf,.docx,.xlsx,.xls"
                    class="sr-only"
                    @change="onPickFiles"
                  />
                  <el-button size="small" plain tag="span">选择文件</el-button>
                </label>
              </div>

              <!-- Selected Files Chips -->
              <div v-if="droppedFiles.length > 0" class="flex flex-wrap gap-2 mt-3.5 pt-3 border-t border-slate-100">
                <div
                  v-for="(f, idx) in droppedFiles"
                  :key="`${f.name}-${f.size}`"
                  class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] text-xs text-[var(--sp-ink)]"
                >
                  <span class="font-medium truncate max-w-[min(190px,32vw)]">{{ f.name }}</span>
                  <span class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">{{ formatBytes(f.size) }}</span>
                  <button
                    type="button"
                    class="ml-0.5 text-slate-500 hover:text-red-600 border-0 bg-transparent cursor-pointer p-0"
                    :aria-label="`移除 ${f.name}`"
                    @click="removeFile(idx)"
                  >
                    ×
                  </button>
                </div>
              </div>
            </div>

            <!-- Active / Recoverable Session Per-File Status Panel -->
            <div
              v-if="activeSession && activeSession.files.length > 0"
              class="p-3 rounded-lg bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] space-y-2"
            >
              <div class="flex items-center justify-between text-xs">
                <span class="font-semibold text-[var(--sp-ink)]">
                  当前编排会话（{{ activeSession.projectId ? '可断点续跑' : '准备中' }}）
                </span>
                <button
                  type="button"
                  class="text-[11px] text-slate-500 hover:text-red-600 border-0 bg-transparent cursor-pointer p-0"
                  :disabled="launching"
                  @click="discardActiveSession"
                >
                  放弃并重建
                </button>
              </div>
              <div class="space-y-1.5">
                <div
                  v-for="slot in activeSession.files"
                  :key="slot.slotId"
                  class="sp-file-status"
                >
                  <div class="min-w-0">
                    <div class="font-semibold text-[var(--sp-ink)] truncate" :title="slot.name">{{ slot.name }}</div>
                    <div class="text-[var(--sp-ink-muted)]">{{ slot.stage }}</div>
                    <div v-if="slot.errorDetail" class="text-[var(--sp-danger)] break-words">{{ slot.errorDetail }}</div>
                  </div>
                  <div class="sp-actions justify-end">
                    <span
                      class="sp-pill text-[10px]"
                      :class="
                        slot.status === 'complete'
                          ? 'sp-pill-success'
                          : slot.status === 'failed'
                            ? 'sp-pill-danger'
                            : slot.status === 'partial'
                              ? 'sp-pill-warning'
                              : slot.status === 'pending'
                                ? 'sp-pill-neutral'
                                : 'sp-pill-info'
                      "
                    >
                      {{ { pending: '等待上传', uploading: '上传中', parsing: '解析中', complete: '已完成', partial: '部分完成', failed: '失败' }[slot.status] }}
                    </span>
                    <el-button
                      v-if="slot.status === 'failed' && slot.documentId && slot.versionId"
                      size="small"
                      text
                      type="primary"
                      :disabled="launching"
                      @click="retrySlotReparse(slot)"
                    >
                      重新解析
                    </el-button>
                  </div>
                  <el-progress
                    v-if="slot.status !== 'pending' && slot.status !== 'failed'"
                    class="col-span-full"
                    :aria-label="`${slot.name} 解析进度`"
                    :percentage="Math.min(100, Math.max(0, slot.progressPct || 0))"
                    :status="slot.status === 'complete' ? 'success' : slot.status === 'partial' ? 'warning' : undefined"
                    :stroke-width="4"
                  />
                </div>
              </div>
              <div
                v-if="launchBlockedReason"
                class="sp-notice sp-notice-warning space-y-1.5"
              >
                <div>{{ launchBlockedReason }}</div>
                <div class="flex flex-wrap gap-2">
                  <el-button
                    v-if="activeSession.files.some((s) => s.status === 'complete' || s.status === 'partial')"
                    size="small"
                    type="warning"
                    plain
                    :disabled="launching"
                    @click="launchOneClickAudit('allow_degraded')"
                  >
                    确认忽略失败文件，降级启动审查
                  </el-button>
                </div>
              </div>
            </div>
          </div>

          <!-- Target & Launch Card -->
          <div class="sp-launch-controls">
            <div class="space-y-2.5">
              <div>
                <label class="block text-[11.5px] font-medium text-[var(--sp-ink-muted)] mb-1">
                  审查对象 / 合作方（选填，默认取文件名）
                </label>
                <el-input
                  v-model="targetName"
                  size="default"
                  :placeholder="selectedTemplate ? metaFor(selectedTemplate).placeholderTarget : '输入对象名称'"
                />
              </div>
              <div>
                <label class="block text-[11.5px] font-medium text-[var(--sp-ink-muted)] mb-1">
                  本次审查标题（选填）
                </label>
                <el-input
                  v-model="projectTitle"
                  size="default"
                  :placeholder="selectedTemplate ? metaFor(selectedTemplate).placeholderTitle : '输入本次审查标题'"
                />
              </div>
              <div>
                <label class="block text-[11.5px] font-medium text-[var(--sp-ink-muted)] mb-1">
                  指定独立复核人（选填，遵循最小权限原则）
                </label>
                <el-select
                  v-model="selectedReviewerId"
                  clearable
                  filterable
                  class="w-full"
                  placeholder="默认仅自己可见；可显式指定 1 位复核员"
                >
                  <el-option
                    v-for="cand in reviewerCandidates"
                    :key="cand.user_id"
                    :label="`${cand.display_name}（${cand.role_label}）`"
                    :value="cand.user_id"
                  />
                </el-select>
              </div>
              <div class="sp-notice">
                <div class="font-semibold">单次预算上限 · $25.00 / 500,000 tokens</div>
                <div>{{ activeSession?.projectId ? '已保存当前会话，可继续审查。' : '文件解析完成后启动审查，费用计入租户月度预算。' }}</div>
              </div>
            </div>

            <div v-if="launching" class="space-y-1.5 pt-1">
              <div class="text-xs font-medium text-[var(--sp-brand)]">{{ launchStage }}</div>
              <el-progress :percentage="launchProgress" :stroke-width="6" :show-text="false" />
            </div>

            <el-button
              v-else
              type="primary"
              size="large"
              class="w-full"
              :disabled="droppedFiles.length === 0 && !activeSession?.projectId"
              @click="launchOneClickAudit('strict')"
            >
              {{ activeSession?.projectId ? '继续当前智能合规审查 →' : `开始智能合规审查（${droppedFiles.length} 份文件） →` }}
            </el-button>
          </div>
        </div>
      </div>
    </section>

    <!-- LOWER GRID: Executive Risk Pulse + Pending Approvals + Recent Audits -->
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-5">
      <!-- Left 7 Cols: 待复核审批 + 近期智能审查体检 -->
      <div class="lg:col-span-7 space-y-5">
        <!-- Pending Approvals Banner Card (only prominent when items exist or user is reviewer) -->
        <section v-if="canViewApprovals" class="sp-card overflow-hidden">
          <div class="px-4 py-3.5 border-b border-[var(--sp-border)] flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2">
              <h2 class="text-sm font-semibold text-[var(--sp-ink)] m-0">待我双屏复核审批</h2>
              <span
                class="sp-pill tabular-nums"
                :class="pendingApprovals.length > 0 ? 'sp-pill-warning' : 'sp-pill-success'"
              >
                {{ pendingApprovals.length }} 项待处理
              </span>
            </div>
            <el-button text size="small" @click="router.push('/approvals')">进入审批中心 →</el-button>
          </div>

          <div v-if="pendingApprovals.length === 0" class="px-5 py-6 text-xs text-[var(--sp-ink-muted)] flex items-center justify-between">
            <span>当前没有积压的待签批审查任务。</span>
            <span class="text-[var(--sp-success)] font-medium">队列已清空</span>
          </div>

          <div v-else class="divide-y divide-[var(--sp-border)]">
            <div
              v-for="ap in pendingApprovals.slice(0, 4)"
              :key="ap.approval_id"
              class="px-5 py-3.5 flex flex-wrap items-center justify-between gap-3 hover:bg-slate-50/70 transition-colors"
            >
              <div class="min-w-0 space-y-1">
                <div class="flex items-center gap-2">
                  <span class="text-[13.5px] font-semibold text-[var(--sp-ink)] truncate">
                    {{ ap.project_title }}
                  </span>
                  <span class="sp-pill" :class="pillClass(ap.risk_tier)">
                    {{ statusLabel(ap.risk_tier) }}
                  </span>
                </div>
                <div class="text-xs text-[var(--sp-ink-muted)] flex items-center gap-2">
                  <span>{{ ap.supplier_name }}</span>
                  <span>·</span>
                  <span class="tabular-nums">风险评分 {{ ap.overall_score ?? '-' }}</span>
                  <span
                    v-if="!ap.can_current_user_approve"
                    class="text-amber-700 font-medium"
                  >
                    · 需独立复核员签批（职责分离）
                  </span>
                </div>
              </div>
              <el-button
                size="small"
                type="primary"
                plain
                @click="router.push({ path: '/approvals', query: { approvalId: ap.approval_id } })"
              >
                打开双屏核验
              </el-button>
            </div>
          </div>
        </section>

        <!-- Recent Compliance Runs -->
        <section class="sp-card overflow-hidden">
          <div class="px-4 py-3.5 border-b border-[var(--sp-border)] flex flex-wrap items-center justify-between gap-2">
            <h2 class="text-sm font-semibold text-[var(--sp-ink)] m-0">近期智能审查记录</h2>
            <el-button text size="small" @click="router.push('/runs')">查看全部任务 →</el-button>
          </div>

          <div v-if="recentRuns.length === 0" class="px-5 py-10 text-center text-xs text-[var(--sp-ink-muted)]">
            暂无审查记录，直接在上方拖入文件即可开始首次智能合规审查。
          </div>

          <div v-else class="divide-y divide-[var(--sp-border)]">
            <div
              v-for="run in recentRuns"
              :key="run.id"
              class="px-4 py-3.5 flex flex-wrap items-center justify-between gap-3 hover:bg-slate-50/70 cursor-pointer transition-colors"
              @click="router.push({ path: '/runs', query: { projectId: run.project_id, runId: run.id } })"
            >
              <div class="min-w-0">
                <div class="text-[13.5px] font-medium text-[var(--sp-ink)] truncate">
                  {{ run.project_title }}
                </div>
                <div class="text-xs text-[var(--sp-ink-subtle)] mt-0.5 flex items-center gap-2">
                  <span>{{ run.supplier_name }}</span>
                  <span>·</span>
                  <span class="tabular-nums">综合评分 {{ run.overall_score ?? '计算中' }}</span>
                </div>
              </div>
              <div class="flex flex-wrap items-center gap-2">
                <span v-if="run.risk_tier" class="sp-pill" :class="pillClass(run.risk_tier)">
                  {{ statusLabel(run.risk_tier) }}
                </span>
                <span class="sp-pill" :class="pillClass(run.status)">
                  {{ statusLabel(run.status) }}
                </span>
              </div>
            </div>
          </div>
        </section>
      </div>

      <!-- Right 5 Cols: Visual Risk Intelligence & Workspace Pulse -->
      <div class="lg:col-span-5 space-y-5">
        <!-- Risk Distribution Card -->
        <section class="sp-card p-5 space-y-4">
          <div class="flex items-center justify-between">
            <h2 class="text-sm font-semibold text-[var(--sp-ink)] m-0">审查风险态势分布</h2>
            <span class="text-xs text-[var(--sp-ink-subtle)] tabular-nums">
              近 {{ recentRuns.length }} 次任务
            </span>
          </div>

          <!-- Clean Stacked Visual Risk Bar -->
          <div class="h-3 rounded-full bg-slate-100 overflow-hidden flex">
            <div
              class="bg-emerald-500 transition-all"
              :style="{ width: `${riskBreakdown.lowPct}%` }"
            ></div>
            <div
              class="bg-amber-400 transition-all"
              :style="{ width: `${riskBreakdown.medPct}%` }"
            ></div>
            <div
              class="bg-red-500 transition-all"
              :style="{ width: `${riskBreakdown.highPct}%` }"
            ></div>
          </div>

          <div class="grid grid-cols-3 gap-2 text-center">
            <div class="p-2.5 rounded-xl bg-emerald-50/70 border border-emerald-100">
              <div class="text-lg font-bold text-emerald-700 tabular-nums">{{ riskBreakdown.low }}</div>
              <div class="text-[11px] text-emerald-800/80">低风险通过</div>
            </div>
            <div class="p-2.5 rounded-xl bg-amber-50/70 border border-amber-100">
              <div class="text-lg font-bold text-amber-700 tabular-nums">{{ riskBreakdown.medium }}</div>
              <div class="text-[11px] text-amber-800/80">中风险待复核</div>
            </div>
            <div class="p-2.5 rounded-xl bg-red-50/70 border border-red-100">
              <div class="text-lg font-bold text-red-700 tabular-nums">{{ riskBreakdown.high }}</div>
              <div class="text-[11px] text-red-800/80">高风险预警</div>
            </div>
          </div>
        </section>

        <!-- Compact Workspace Health & Quick Capabilities -->
        <section class="sp-card p-5 space-y-4">
          <h2 class="text-sm font-semibold text-[var(--sp-ink)] m-0">知识与证据资产概览</h2>

          <div class="grid grid-cols-2 sm:grid-cols-3 gap-2.5">
            <div
              class="sp-kpi cursor-pointer hover:border-blue-300 transition-colors"
              @click="router.push('/assets')"
            >
              <div class="sp-kpi-value">{{ projects.length }}</div>
              <div class="text-[11px] text-[var(--sp-ink-muted)] mt-0.5">审查项目</div>
            </div>
            <div
              class="sp-kpi cursor-pointer hover:border-blue-300 transition-colors"
              @click="router.push('/assets?tab=documents')"
            >
              <div class="sp-kpi-value">{{ documents.length }}</div>
              <div class="text-[11px] text-[var(--sp-ink-muted)] mt-0.5">归档证据</div>
            </div>
            <div
              class="sp-kpi cursor-pointer hover:border-blue-300 transition-colors"
              @click="router.push('/templates')"
            >
              <div class="sp-kpi-value">{{ templates.length }}</div>
              <div class="text-[11px] text-[var(--sp-ink-muted)] mt-0.5">规则模板</div>
            </div>
          </div>

          <div class="space-y-1.5 pt-1">
            <div class="flex items-center justify-between text-xs">
              <span class="text-[var(--sp-ink-muted)]">证据解析与向量索引覆盖率</span>
              <span class="font-semibold text-[var(--sp-ink)] tabular-nums">{{ indexedRate }}%</span>
            </div>
            <el-progress :percentage="indexedRate" :stroke-width="6" :show-text="false" />
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.sp-launchpad {
  display: grid;
  gap: 16px;
  padding: clamp(13px, 2vw, 22px);
  container-type: inline-size;
}

.sp-launch-steps {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 5px;
  margin: 0;
  padding: 4px;
  list-style: none;
  border: 1px solid var(--sp-border);
  border-radius: 10px;
  background: var(--sp-surface-subtle);
}

.sp-launch-steps li {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 5px;
  border: 1px solid transparent;
  border-radius: 6px;
  color: var(--sp-ink-muted);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.25;
}

.sp-launch-steps li > span {
  display: grid;
  flex: none;
  place-items: center;
  width: 19px;
  height: 19px;
  border: 1px solid var(--sp-border);
  border-radius: 50%;
  color: var(--sp-ink-muted);
  font-size: 11px;
}

.sp-launch-steps li[aria-current="step"] {
  border-color: var(--sp-brand-border);
  background: var(--sp-brand-soft);
  color: var(--sp-brand-hover);
}

.sp-launch-steps li[aria-current="step"] > span {
  border-color: var(--sp-brand);
  background: var(--sp-brand);
  color: white;
}

.sp-scenario-grid,
.sp-launch-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 12px;
}

.sp-launch-grid { align-items: start; }

.sp-upload-column {
  display: grid;
  gap: 12px;
  min-width: 0;
}

.sp-scenario {
  padding: 14px;
  color: inherit;
  font: inherit;
  text-align: start;
  cursor: pointer;
}

.sp-scenario:hover {
  transform: translateY(-2px);
}

.sp-dropzone {
  display: flex;
  flex-direction: column;
  justify-content: center;
  min-width: 0;
  min-height: clamp(150px, 16vw, 200px);
  padding: clamp(14px, 2.2vw, 24px);
  border: 1px dashed #94a3b8;
  border-radius: var(--sp-radius-card);
  background: var(--sp-surface-subtle);
  transition: background-color var(--sp-transition), border-color var(--sp-transition);
}

.sp-dropzone:hover,
.sp-dropzone.is-drag-over {
  border-color: var(--sp-brand);
  background: var(--sp-brand-soft);
}

.sp-file-picker { cursor: pointer; }
.sp-file-picker:focus-within {
  outline: 2px solid var(--sp-brand);
  outline-offset: 2px;
  border-radius: var(--sp-radius-control);
}

.sp-launch-controls {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
  padding: 14px;
  border: 1px solid var(--sp-border);
  border-radius: var(--sp-radius-card);
  background: var(--sp-surface);
}

.sp-file-status {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
  gap: 5px 8px;
  padding: 8px;
  border: 1px solid var(--sp-border);
  border-radius: var(--sp-radius-control);
  background: var(--sp-surface);
  font-size: 12px;
}

@container (min-width: 470px) {
  .sp-scenario-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}

@container (min-width: 760px) {
  .sp-scenario-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .sp-launch-grid { grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); }
}
</style>
