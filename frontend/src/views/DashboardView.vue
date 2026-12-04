<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  apiFetch,
  type ApprovalQueueItem,
  type AuditProjectDetail,
  type AuditProjectItem,
  type AuditRunSummary,
  type AuditTemplateItem,
  type DocumentItem,
  type UploadDocumentResponse,
} from '../api/client'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

const loading = ref(true)
const templates = ref<AuditTemplateItem[]>([])
const projects = ref<AuditProjectItem[]>([])
const documents = ref<DocumentItem[]>([])
const pendingApprovals = ref<ApprovalQueueItem[]>([])
const recentRuns = ref<(AuditRunSummary & { project_title: string; supplier_name: string })[]>([])

// One-Click Smart Audit Studio state
const selectedTemplateId = ref('')
const targetName = ref('')
const projectTitle = ref('')
const droppedFiles = ref<File[]>([])
const isDragOver = ref(false)
const showRulePreview = ref(false)
const launching = ref(false)
const launchStage = ref('')
const launchProgress = ref(0)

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

async function waitDocumentParsed(docId: string, timeoutMs = 45000): Promise<void> {
  const started = Date.now()
  while (Date.now() - started < timeoutMs) {
    const docs = await apiFetch<DocumentItem[]>('/api/v1/documents')
    const hit = docs.find((d) => d.id === docId)
    const st = hit?.latest_version?.latest_parse_status || hit?.latest_version?.latest_job_status
    if (st === 'complete' || st === 'partial' || st === 'failed') {
      return
    }
    await new Promise((r) => setTimeout(r, 1200))
  }
}

async function launchOneClickAudit() {
  if (!selectedTemplate.value) {
    ElMessage.warning('请先选择一个合规审查场景')
    return
  }
  if (droppedFiles.value.length === 0) {
    ElMessage.warning('请先拖入或选择至少 1 份待审查的 PDF / Word / Excel 文件')
    return
  }

  const meta = metaFor(selectedTemplate.value)
  const finalTarget =
    targetName.value.trim() ||
    droppedFiles.value[0].name.replace(/\.(pdf|docx|xlsx|xls)$/i, '').slice(0, 40) ||
    '未命名审查对象'
  const finalTitle =
    projectTitle.value.trim() ||
    `${finalTarget} · ${selectedTemplate.value.name}`

  launching.value = true
  launchProgress.value = 12
  launchStage.value = '正在创建审查项目并绑定合规规则清单…'

  try {
    // 1. One-step project + target + checklist + reviewer membership setup
    const proj = await apiFetch<AuditProjectDetail>('/api/v1/projects/quick-setup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        target_name: finalTarget,
        project_title: finalTitle,
        template_id: selectedTemplate.value.id,
        category: meta.tag,
      }),
    })

    // 2. Upload all dropped files and attach to project automatically
    const uploadedDocIds: string[] = []
    const total = droppedFiles.value.length
    for (let i = 0; i < total; i++) {
      const f = droppedFiles.value[i]
      launchStage.value = `正在上传并关联文件 (${i + 1}/${total})：${f.name}`
      launchProgress.value = 20 + Math.round(((i + 0.5) / total) * 35)
      const fd = new FormData()
      fd.append('file', f)
      fd.append('title', f.name)
      fd.append('supplier_id', proj.supplier_id)
      const up = await apiFetch<UploadDocumentResponse>('/api/v1/documents/upload', {
        method: 'POST',
        headers: { 'Idempotency-Key': `quick-up-${Date.now()}-${i}-${f.name}` },
        body: fd,
      })
      uploadedDocIds.push(up.document_id)
      await apiFetch(`/api/v1/projects/${proj.id}/documents/${up.version_id}`, {
        method: 'POST',
      })
    }

    // 3. Wait briefly for background parser & OCR to index text + coordinates
    launchStage.value = '正在执行文档解析、扫描件 OCR 与三路证据索引…'
    launchProgress.value = 68
    await Promise.all(uploadedDocIds.map((did) => waitDocumentParsed(did)))

    // 4. Kick off LangGraph Audit Run immediately!
    launchStage.value = '正在启动 AI 逐条合规审查与跨文档冲突检测…'
    launchProgress.value = 88
    const run = await apiFetch<AuditRunSummary>(`/api/v1/projects/${proj.id}/runs`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Idempotency-Key': `quick-run-${Date.now()}-${proj.id}`,
      },
      body: JSON.stringify({ budget_cap_usd: '25.000000', budget_cap_tokens: 500000 }),
    })

    launchProgress.value = 100
    droppedFiles.value = []
    targetName.value = ''
    projectTitle.value = ''
    ElMessage.success('智能合规审查已启动，正在实时生成体检结果！')
    await router.push({ path: '/runs', query: { projectId: proj.id, runId: run.id } })
  } catch (err) {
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
    // Ensure the 4 rich Chinese enterprise playbooks exist for this tenant
    let tpls = await apiFetch<AuditTemplateItem[]>('/api/v1/templates')
    const hasPresets = tpls.some((t) =>
      ['ISO-9001-QMS', 'CONTRACT-RISK', 'TENDER-AUDIT', 'EHS-ESG'].includes(t.standard_code || ''),
    )
    if (!hasPresets && canStartAudit.value) {
      try {
        tpls = await apiFetch<AuditTemplateItem[]>('/api/v1/templates/bootstrap-presets', {
          method: 'POST',
        })
      } catch {
        // Non-fatal
      }
    }
    templates.value = tpls
    if (!selectedTemplateId.value && tpls.length > 0) {
      const preferred =
        tpls.find((t) => t.standard_code === 'ISO-9001-QMS') ||
        tpls.find((t) => t.standard_code === 'CONTRACT-RISK') ||
        tpls[0]
      selectedTemplateId.value = preferred.id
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
    <!-- HERO: One-Click Multi-Scenario Smart Compliance Audit Studio -->
    <section
      class="relative rounded-2xl border border-[#D8E2F4] bg-gradient-to-br from-[#FFFFFF] via-[#F7FAFF] to-[#EEF4FF] p-6 shadow-xs overflow-hidden"
    >
      <div
        class="pointer-events-none absolute -top-24 -right-24 w-72 h-72 rounded-full bg-[radial-gradient(circle,rgba(36,84,214,0.12),transparent_70%)]"
      ></div>

      <div class="relative z-10 space-y-5">
        <!-- Title + Quick Nav Pills -->
        <div class="flex flex-wrap items-end justify-between gap-3">
          <div>
            <div class="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-[var(--sp-brand-soft)] text-[var(--sp-brand)] text-[11px] font-semibold mb-2">
              <span>多场景文档合规审查引擎</span>
              <span>·</span>
              <span>原文坐标溯源 &amp; 反幻觉校验</span>
            </div>
            <h1 class="text-xl sm:text-2xl font-bold tracking-tight text-[var(--sp-ink)] m-0">
              拖入合同、标书或证照，30 秒启动智能合规体检
            </h1>
            <p class="text-[13px] text-[var(--sp-ink-muted)] mt-1 mb-0">
              无需逐页建档与繁琐关联——选定行业审查规则，拖入多份 PDF / Word / Excel，自动完成解析、跨文档矛盾抓错与原文高亮。
            </p>
          </div>
          <div class="flex items-center gap-2">
            <el-button plain size="small" @click="router.push('/templates')">
              管理审查规则库 ({{ templates.length }})
            </el-button>
            <el-button plain size="small" @click="router.push('/workbench')">
              AI 证据快问
            </el-button>
          </div>
        </div>

        <!-- Step 1: 4 Scenario Playbook Cards -->
        <div v-if="canStartAudit" class="space-y-4">
          <div class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
            <button
              v-for="tpl in templates.slice(0, 4)"
              :key="tpl.id"
              type="button"
              class="text-left p-4 rounded-xl border transition-all cursor-pointer bg-white"
              :class="
                selectedTemplate?.id === tpl.id
                  ? 'border-[var(--sp-brand)] ring-2 ring-blue-100 shadow-sm'
                  : 'border-[var(--sp-border)] hover:border-blue-300'
              "
              @click="selectedTemplateId = tpl.id"
            >
              <div class="flex items-center justify-between gap-2 mb-2">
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
              <p class="text-[11.5px] text-[var(--sp-ink-muted)] mt-1.5 mb-0 line-clamp-2 leading-relaxed">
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
            <span class="text-[11px] text-[var(--sp-ink-subtle)]">
              支持自动跨文档日期冲突检测与扫描件 OCR 视觉复核
            </span>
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
          <div class="grid grid-cols-1 lg:grid-cols-12 gap-4 items-stretch">
            <!-- Dropzone -->
            <div
              class="lg:col-span-7 rounded-xl border-2 border-dashed p-5 transition-colors flex flex-col justify-center bg-white/90"
              :class="
                isDragOver
                  ? 'border-[var(--sp-brand)] bg-blue-50/50'
                  : 'border-slate-300 hover:border-blue-400'
              "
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
                <label class="cursor-pointer">
                  <input
                    type="file"
                    multiple
                    accept=".pdf,.docx,.xlsx,.xls"
                    class="hidden"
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
                  <span class="font-medium truncate max-w-[190px]">{{ f.name }}</span>
                  <span class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">{{ formatBytes(f.size) }}</span>
                  <button
                    type="button"
                    class="ml-0.5 text-slate-400 hover:text-red-600 border-0 bg-transparent cursor-pointer p-0"
                    @click="removeFile(idx)"
                  >
                    ×
                  </button>
                </div>
              </div>
            </div>

            <!-- Target & Launch Card -->
            <div class="lg:col-span-5 rounded-xl bg-white border border-[var(--sp-border)] p-4 flex flex-col justify-between gap-3">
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
                :disabled="droppedFiles.length === 0"
                @click="launchOneClickAudit"
              >
                开始智能合规审查（{{ droppedFiles.length }} 份文件） →
              </el-button>
            </div>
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
          <div class="px-5 py-3.5 border-b border-[var(--sp-border)] flex items-center justify-between">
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
          <div class="px-5 py-3.5 border-b border-[var(--sp-border)] flex items-center justify-between">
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
              class="px-5 py-3.5 flex items-center justify-between gap-3 hover:bg-slate-50/70 cursor-pointer transition-colors"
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
              <div class="flex items-center gap-2 shrink-0">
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

          <div class="grid grid-cols-3 gap-2.5">
            <div
              class="p-3 rounded-xl bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] cursor-pointer hover:border-blue-300 transition-colors"
              @click="router.push('/assets')"
            >
              <div class="text-lg font-bold text-[var(--sp-ink)] tabular-nums">{{ projects.length }}</div>
              <div class="text-[11px] text-[var(--sp-ink-muted)] mt-0.5">审查项目</div>
            </div>
            <div
              class="p-3 rounded-xl bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] cursor-pointer hover:border-blue-300 transition-colors"
              @click="router.push('/assets?tab=documents')"
            >
              <div class="text-lg font-bold text-[var(--sp-ink)] tabular-nums">{{ documents.length }}</div>
              <div class="text-[11px] text-[var(--sp-ink-muted)] mt-0.5">归档证据</div>
            </div>
            <div
              class="p-3 rounded-xl bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] cursor-pointer hover:border-blue-300 transition-colors"
              @click="router.push('/templates')"
            >
              <div class="text-lg font-bold text-[var(--sp-ink)] tabular-nums">{{ templates.length }}</div>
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
