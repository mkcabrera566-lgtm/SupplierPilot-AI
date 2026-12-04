<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  apiFetch,
  subscribeRunStream,
  type AuditProjectItem,
  type AuditRunDetailResponse,
  type AuditRunSummary,
  type RunFindingItem,
  type RunStreamEvent,
} from '../api/client'

const router = useRouter()

const projects = ref<AuditProjectItem[]>([])
const selectedProjectId = ref('')
const runs = ref<AuditRunSummary[]>([])
const selectedRunId = ref('')
const runDetail = ref<AuditRunDetailResponse | null>(null)
const findings = ref<RunFindingItem[]>([])
const loadingRuns = ref(false)
const startingRun = ref(false)
const liveEvents = ref<RunStreamEvent[]>([])

let runStreamCtrl: AbortController | null = null

async function loadProjects() {
  projects.value = await apiFetch<AuditProjectItem[]>('/api/v1/projects')
  if (!selectedProjectId.value && projects.value.length > 0) {
    selectedProjectId.value = projects.value[0].id
  }
}

async function loadRuns() {
  if (!selectedProjectId.value) return
  loadingRuns.value = true
  try {
    runs.value = await apiFetch<AuditRunSummary[]>(
      `/api/v1/projects/${selectedProjectId.value}/runs`,
    )
    if (runs.value.length > 0 && !runs.value.some((r) => r.id === selectedRunId.value)) {
      selectedRunId.value = runs.value[0].id
    }
    if (selectedRunId.value) {
      await loadRunDetail(selectedRunId.value)
    } else {
      runDetail.value = null
      findings.value = []
    }
  } finally {
    loadingRuns.value = false
  }
}

async function loadRunDetail(runId: string) {
  selectedRunId.value = runId
  const [det, fnd] = await Promise.all([
    apiFetch<AuditRunDetailResponse>(`/api/v1/runs/${runId}`),
    apiFetch<RunFindingItem[]>(`/api/v1/runs/${runId}/findings`),
  ])
  runDetail.value = det
  findings.value = fnd
}

function connectStream(runId: string) {
  if (runStreamCtrl) runStreamCtrl.abort()
  liveEvents.value = []
  runStreamCtrl = subscribeRunStream(
    runId,
    async (ev) => {
      liveEvents.value.push(ev)
      if (['item_evaluated', 'approval_ready', 'run_completed'].includes(ev.event)) {
        await loadRuns()
      }
    },
    async () => {
      await loadRunDetail(runId)
    },
  )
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
    ElMessage.success('LangGraph 审计任务已提交，正在执行逐项证据核验与风险评分...')
    selectedRunId.value = created.id
    await loadRuns()
    connectStream(created.id)
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : 'Start run failed')
  } finally {
    startingRun.value = false
  }
}

function statusPillClass(status: string): string {
  if (status === 'completed' || status === 'pass' || status === 'verified') return 'sp-pill-success'
  if (status === 'awaiting_approval' || status === 'needs_review' || status === 'needs_visual_review' || status === 'partial') {
    return 'sp-pill-warning'
  }
  if (status === 'failed' || status === 'fail' || status === 'rejected' || status === 'critical') {
    return 'sp-pill-danger'
  }
  return 'sp-pill-info'
}

watch(selectedProjectId, () => {
  selectedRunId.value = ''
  void loadRuns()
})

onMounted(async () => {
  await loadProjects()
  if (selectedProjectId.value) {
    await loadRuns()
  }
})

onBeforeUnmount(() => {
  if (runStreamCtrl) runStreamCtrl.abort()
})
</script>

<template>
  <div class="space-y-5">
    <!-- Control Header -->
    <div class="sp-card p-5 flex flex-wrap items-center justify-between gap-4">
      <div>
        <h2 class="text-base font-semibold text-slate-900 m-0">
          LangGraph 确定性审计引擎 / Audit Runs
        </h2>
        <p class="text-xs text-slate-500 mt-1 mb-0">
          版本锁定状态图 · 逐项持久化容错 · 原子预算账本 · 服务端原文引文防幻觉校验 · 强制人工审批门禁
        </p>
      </div>
      <div class="flex items-center gap-2.5 flex-wrap">
        <el-select v-model="selectedProjectId" placeholder="选择审计项目" style="width: 260px">
          <el-option
            v-for="p in projects"
            :key="p.id"
            :label="`${p.title} (${p.supplier_name})`"
            :value="p.id"
          />
        </el-select>
        <el-button plain @click="loadRuns">刷新</el-button>
        <el-button
          type="primary"
          :loading="startingRun"
          :disabled="!selectedProjectId"
          @click="startRun"
        >
          启动 AI 合规审计 Run
        </el-button>
      </div>
    </div>

    <div class="grid grid-cols-1 lg:grid-cols-12 gap-4">
      <!-- Left: Run History List -->
      <div class="lg:col-span-4 sp-card p-4 space-y-2.5" v-loading="loadingRuns">
        <div class="text-xs font-semibold uppercase tracking-wider text-slate-500 mb-2">
          项目审计批次 ({{ runs.length }})
        </div>
        <div v-if="runs.length === 0" class="text-xs text-slate-400 py-10 text-center">
          尚未启动过审计 Run，点击右上角「启动 AI 合规审计 Run」。
        </div>
        <div
          v-for="r in runs"
          :key="r.id"
          class="p-3.5 rounded-xl border cursor-pointer transition-all"
          :class="
            selectedRunId === r.id
              ? 'border-blue-600 bg-blue-50/40 ring-1 ring-blue-600/20'
              : 'border-slate-200 bg-white hover:border-slate-300'
          "
          @click="loadRunDetail(r.id)"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="sp-pill" :class="statusPillClass(r.status)">{{ r.status }}</span>
            <span class="text-xs font-mono text-slate-400">{{ r.graph_version }}</span>
          </div>
          <div class="mt-2 flex items-center justify-between text-xs text-slate-600">
            <span class="tabular-nums">
              评分:
              <strong class="text-slate-900">{{ r.overall_score ?? '-' }}</strong>
              <span v-if="r.risk_tier" class="ml-1 uppercase text-[11px]">({{ r.risk_tier }})</span>
            </span>
            <span class="tabular-nums text-slate-400">
              ${{ r.settled_usd }} · {{ r.settled_tokens }} tok
            </span>
          </div>
        </div>
      </div>

      <!-- Right: Selected Run 4D Evaluation & Findings Detail -->
      <div class="lg:col-span-8 space-y-4">
        <div v-if="!runDetail" class="sp-card p-12 text-center text-sm text-slate-400">
          请选择一个审计 Run 查看四维正交评估状态、确定性风险评分与引文详情。
        </div>

        <template v-else>
          <!-- Run Summary Banner -->
          <div class="sp-card p-5 flex flex-wrap items-center justify-between gap-4">
            <div class="space-y-1">
              <div class="flex items-center gap-2">
                <span class="sp-pill" :class="statusPillClass(runDetail.status)">
                  {{ runDetail.status }}
                </span>
                <span class="text-xs font-mono text-slate-500">
                  {{ runDetail.graph_version }} · {{ runDetail.rules_version }} · rev {{ runDetail.evaluation_revision }}
                </span>
              </div>
              <div class="text-xs text-slate-500 tabular-nums">
                预算结算: ${{ runDetail.settled_usd }}（预留 ${{ runDetail.reserved_usd }}）·
                Tokens: {{ runDetail.settled_tokens }}
              </div>
            </div>

            <div class="flex items-center gap-3">
              <div class="text-right">
                <div class="text-xs text-slate-400">确定性合规总分</div>
                <div class="text-2xl font-bold tabular-nums text-slate-900">
                  {{ runDetail.overall_score ?? '-' }}
                  <span
                    v-if="runDetail.risk_tier"
                    class="sp-pill ml-1 align-middle"
                    :class="statusPillClass(runDetail.risk_tier)"
                  >
                    {{ runDetail.risk_tier }}
                  </span>
                </div>
              </div>
              <el-button
                v-if="runDetail.pending_approval_id"
                type="primary"
                @click="router.push({ path: '/approvals', query: { approvalId: runDetail.pending_approval_id } })"
              >
                前往分屏 HITL 审批 →
              </el-button>
            </div>
          </div>

          <!-- Live Durable SSE Event Feed -->
          <div v-if="liveEvents.length > 0" class="sp-card p-4 bg-slate-950 text-slate-200 text-xs font-mono space-y-1">
            <div class="text-slate-400 mb-1">Durable SSE Stream (Last-Event-ID):</div>
            <div v-for="(ev, idx) in liveEvents.slice(-6)" :key="idx">
              #{{ ev.seq ?? '-' }} [{{ ev.event }}] {{ ev.item_code || ev.node || ev.status || '' }}
              <span v-if="ev.business_verdict"> -> {{ ev.business_verdict }} ({{ ev.citation_verification_status }})</span>
            </div>
          </div>

          <!-- Findings + 4D Status Cards -->
          <div class="sp-card p-5 space-y-3">
            <div class="flex items-center justify-between">
              <h3 class="text-sm font-semibold text-slate-900 m-0">
                检查项评估与服务端权威引文 ({{ findings.length }})
              </h3>
            </div>
            <div
              v-for="f in findings"
              :key="f.finding_id"
              class="p-4 rounded-xl border border-slate-200 bg-slate-50/50 space-y-2"
            >
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="font-semibold text-sm text-slate-900">
                  <span class="font-mono text-xs text-blue-700 mr-1.5">{{ f.item_code }}</span>
                  {{ f.item_title }}
                </div>
                <div class="flex flex-wrap gap-1.5">
                  <span class="sp-pill" :class="statusPillClass(f.final_verdict)">
                    结论: {{ f.final_verdict }}
                  </span>
                  <span
                    v-if="f.citation_verification_status"
                    class="sp-pill"
                    :class="statusPillClass(f.citation_verification_status)"
                  >
                    引文: {{ f.citation_verification_status }}
                  </span>
                  <span v-if="f.retrieval_status" class="sp-pill sp-pill-neutral">
                    检索: {{ f.retrieval_status }}
                  </span>
                </div>
              </div>
              <p class="text-xs text-slate-700 m-0 leading-relaxed">{{ f.summary }}</p>

              <div v-if="f.citations && f.citations.length > 0" class="pt-2 space-y-1.5">
                <div
                  v-for="cit in f.citations"
                  :key="cit.citation_id"
                  class="p-2.5 rounded-lg bg-white border border-slate-200 text-xs"
                >
                  <div class="flex items-center justify-between text-[11px] text-slate-500 mb-1">
                    <span>
                      {{ cit.original_filename }}
                      <span v-if="cit.anchor_json?.page" class="text-blue-700 ml-1">
                        P.{{ cit.anchor_json.page }}
                      </span>
                      · {{ cit.citation_kind }}
                    </span>
                    <span class="sp-pill" :class="statusPillClass(cit.verification_status)">
                      {{ cit.verification_status }}
                    </span>
                  </div>
                  <div class="text-slate-700 italic">“{{ cit.server_excerpt }}”</div>
                </div>
              </div>
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>
