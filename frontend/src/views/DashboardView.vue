<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  apiFetch,
  type ApprovalQueueItem,
  type AuditProjectItem,
  type AuditRunSummary,
  type DocumentItem,
  type SupplierItem,
} from '../api/client'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

const loading = ref(true)
const suppliers = ref<SupplierItem[]>([])
const projects = ref<AuditProjectItem[]>([])
const documents = ref<DocumentItem[]>([])
const pendingApprovals = ref<ApprovalQueueItem[]>([])
const approvalsError = ref(false)
const recentRuns = ref<(AuditRunSummary & { project_title: string; supplier_name: string })[]>([])

const canViewApprovals = computed(() =>
  ['reviewer', 'audit_manager', 'tenant_admin'].includes(auth.principal?.role || ''),
)

const indexedCount = computed(
  () =>
    documents.value.filter((d) =>
      ['complete', 'partial'].includes(d.latest_version?.latest_parse_status || ''),
    ).length,
)

const abnormalDocs = computed(() =>
  documents.value.filter((d) => {
    const st = d.latest_version?.latest_parse_status || d.latest_version?.latest_job_status
    return st && !['complete', 'completed'].includes(st)
  }),
)

function statusLabel(st: string | null | undefined): string {
  const map: Record<string, string> = {
    queued: '排队中',
    running: '评估中',
    awaiting_approval: '待人工复核',
    resuming: '签发中',
    completed: '已完成',
    failed: '失败',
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
  if (['awaiting_approval', 'medium', 'partial'].includes(st)) return 'sp-pill-warning'
  if (['failed', 'high', 'critical'].includes(st)) return 'sp-pill-danger'
  return 'sp-pill-info'
}

async function loadAll() {
  loading.value = true
  approvalsError.value = false
  try {
    const [sups, projs, docs] = await Promise.all([
      apiFetch<SupplierItem[]>('/api/v1/suppliers'),
      apiFetch<AuditProjectItem[]>('/api/v1/projects'),
      apiFetch<DocumentItem[]>('/api/v1/documents'),
    ])
    suppliers.value = sups
    projects.value = projs
    documents.value = docs

    // Load pending approvals independently so failures show explicit "暂不可用" rather than fake 0
    if (canViewApprovals.value) {
      try {
        pendingApprovals.value = await apiFetch<ApprovalQueueItem[]>('/api/v1/approvals?status=pending')
      } catch {
        approvalsError.value = true
        pendingApprovals.value = []
      }
    }

    // Load recent runs across up to 4 most recent projects
    const runResults = await Promise.all(
      projs.slice(0, 4).map(async (p) => {
        try {
          const rs = await apiFetch<AuditRunSummary[]>(`/api/v1/projects/${p.id}/runs`)
          return rs.slice(0, 3).map((r) => ({ ...r, project_title: p.title, supplier_name: p.supplier_name }))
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
  <div class="space-y-5" v-loading="loading">
    <!-- Action-First 7:5 Main Workspace Grid -->
    <div class="grid grid-cols-1 lg:grid-cols-12 gap-5">
      <!-- Left 7 Cols: 待我处理 (Pending HITL Approvals & Actionable Queue) -->
      <section class="lg:col-span-7 sp-card flex flex-col overflow-hidden">
        <div class="px-5 py-4 border-b border-[var(--sp-border)] flex items-center justify-between">
          <div class="flex items-center gap-2">
            <h2 class="text-[15px] font-semibold text-[var(--sp-ink)] m-0">待我处理</h2>
            <span
              v-if="canViewApprovals && !approvalsError"
              class="sp-pill tabular-nums"
              :class="pendingApprovals.length > 0 ? 'sp-pill-warning' : 'sp-pill-neutral'"
            >
              {{ pendingApprovals.length }} 项待审批
            </span>
          </div>
          <el-button size="small" text type="primary" @click="router.push('/approvals')">
            全部审批 →
          </el-button>
        </div>

        <!-- Explicit Error Fallback (never misleads as 0!) -->
        <div v-if="approvalsError" class="p-8 text-center space-y-2">
          <div class="text-sm font-medium text-[var(--sp-danger)]">待审批队列暂不可用</div>
          <el-button size="small" plain @click="loadAll">重试</el-button>
        </div>

        <div v-else-if="!canViewApprovals" class="p-8 text-center space-y-2.5">
          <div class="text-sm font-medium text-[var(--sp-ink)]">当前角色为作业与核查视角</div>
          <p class="text-xs text-[var(--sp-ink-subtle)] m-0">
            可在「审计任务」发起或跟进合规评估，完成后自动流转至独立复核员审批。
          </p>
          <el-button size="small" type="primary" @click="router.push('/runs')">前往审计任务</el-button>
        </div>

        <div v-else-if="pendingApprovals.length === 0" class="p-10 text-center space-y-2.5">
          <div class="text-sm font-medium text-[var(--sp-ink)]">当前没有积压的待审批包</div>
          <p class="text-xs text-[var(--sp-ink-subtle)] m-0">
            所有已发起的审计任务均已处理完毕，可前往发起新一轮供应商合规审计。
          </p>
          <el-button size="small" type="primary" plain @click="router.push('/runs')">
            发起审计任务
          </el-button>
        </div>

        <div v-else class="divide-y divide-[var(--sp-border)]">
          <div
            v-for="item in pendingApprovals"
            :key="item.approval_id"
            class="px-5 py-3.5 flex items-center justify-between gap-4 hover:bg-slate-50/80 transition-colors"
          >
            <div class="min-w-0 space-y-1">
              <div class="flex items-center gap-2">
                <span class="text-sm font-semibold text-[var(--sp-ink)] truncate">
                  {{ item.project_title }}
                </span>
                <span class="text-xs text-[var(--sp-ink-subtle)] tabular-nums shrink-0">
                  版本 #{{ item.gate_revision }}
                </span>
              </div>
              <div class="flex items-center gap-2 text-xs text-[var(--sp-ink-muted)] flex-wrap">
                <span>{{ item.supplier_name }}</span>
                <span>·</span>
                <span class="tabular-nums">风险分 {{ item.overall_score ?? '—' }}</span>
                <span v-if="item.risk_tier" class="sp-pill" :class="pillClass(item.risk_tier)">
                  {{ statusLabel(item.risk_tier) }}
                </span>
                <span v-if="!item.can_current_user_approve" class="sp-pill sp-pill-danger">
                  需独立复核人审批
                </span>
              </div>
            </div>
            <el-button
              size="small"
              :type="item.can_current_user_approve ? 'primary' : 'default'"
              :plain="!item.can_current_user_approve"
              @click="router.push({ path: '/approvals', query: { approvalId: item.approval_id } })"
            >
              {{ item.can_current_user_approve ? '进入审批' : '查看详情' }}
            </el-button>
          </div>
        </div>
      </section>

      <!-- Right 5 Cols: 运行动态与文档异常 -->
      <section class="lg:col-span-5 space-y-5">
        <!-- Recent Audit Runs -->
        <div class="sp-card overflow-hidden">
          <div class="px-5 py-3.5 border-b border-[var(--sp-border)] flex items-center justify-between">
            <h2 class="text-[15px] font-semibold text-[var(--sp-ink)] m-0">近期审计动态</h2>
            <el-button size="small" text type="primary" @click="router.push('/runs')">查看全部</el-button>
          </div>

          <div v-if="recentRuns.length === 0" class="p-8 text-center text-xs text-[var(--sp-ink-subtle)]">
            尚无审计执行记录。
          </div>

          <div v-else class="divide-y divide-[var(--sp-border)]">
            <div
              v-for="r in recentRuns"
              :key="r.id"
              class="px-5 py-3 flex items-center justify-between gap-3 hover:bg-slate-50/80 cursor-pointer transition-colors"
              @click="router.push({ path: '/runs', query: { projectId: r.project_id, runId: r.id } })"
            >
              <div class="min-w-0">
                <div class="text-[13px] font-medium text-[var(--sp-ink)] truncate">{{ r.project_title }}</div>
                <div class="text-xs text-[var(--sp-ink-subtle)] truncate mt-0.5">
                  {{ r.supplier_name }} · 评分 {{ r.overall_score ?? '—' }}
                </div>
              </div>
              <span class="sp-pill shrink-0" :class="pillClass(r.status)">
                {{ statusLabel(r.status) }}
              </span>
            </div>
          </div>
        </div>

        <!-- Document Parsing Exceptions (only prominent when issues exist) -->
        <div class="sp-card overflow-hidden">
          <div class="px-5 py-3.5 border-b border-[var(--sp-border)] flex items-center justify-between">
            <h2 class="text-[15px] font-semibold text-[var(--sp-ink)] m-0">文档解析状态</h2>
            <el-button size="small" text type="primary" @click="router.push('/documents')">文档库</el-button>
          </div>
          <div v-if="abnormalDocs.length === 0" class="px-5 py-4 text-xs text-[var(--sp-success)] flex items-center gap-2">
            <span class="sp-dot bg-[var(--sp-success)]"></span>
            <span>全部 {{ documents.length }} 份证据文档均已完成解析与索引，无异常项。</span>
          </div>
          <div v-else class="divide-y divide-[var(--sp-border)]">
            <div
              v-for="d in abnormalDocs.slice(0, 4)"
              :key="d.id"
              class="px-5 py-3 flex items-center justify-between gap-2 text-xs"
            >
              <span class="font-medium text-[var(--sp-ink)] truncate">{{ d.title }}</span>
              <span class="sp-pill sp-pill-warning shrink-0">
                {{ d.latest_version?.latest_parse_status || d.latest_version?.latest_job_status }}
              </span>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- Compact Workspace Asset Summary Strip (Secondary to Action Queue) -->
    <section class="grid grid-cols-2 lg:grid-cols-4 gap-4">
      <div
        class="sp-card-interactive px-4 py-3.5 cursor-pointer"
        @click="router.push('/projects')"
      >
        <div class="text-xs text-[var(--sp-ink-subtle)]">审计项目</div>
        <div class="text-2xl font-bold text-[var(--sp-ink)] mt-1 tabular-nums">{{ projects.length }}</div>
      </div>

      <div
        class="sp-card-interactive px-4 py-3.5 cursor-pointer"
        @click="router.push('/suppliers')"
      >
        <div class="text-xs text-[var(--sp-ink-subtle)]">供应商档案</div>
        <div class="text-2xl font-bold text-[var(--sp-ink)] mt-1 tabular-nums">{{ suppliers.length }}</div>
      </div>

      <div
        class="sp-card-interactive px-4 py-3.5 cursor-pointer"
        @click="router.push('/documents')"
      >
        <div class="text-xs text-[var(--sp-ink-subtle)]">已归档证据文档</div>
        <div class="text-2xl font-bold text-[var(--sp-ink)] mt-1 tabular-nums">{{ documents.length }}</div>
      </div>

      <div
        class="sp-card-interactive px-4 py-3.5 cursor-pointer"
        @click="router.push('/workbench')"
      >
        <div class="flex items-center justify-between text-xs text-[var(--sp-ink-subtle)]">
          <span>可检索覆盖率</span>
          <span class="tabular-nums text-[var(--sp-success)] font-medium">
            {{ documents.length > 0 ? Math.round((indexedCount / documents.length) * 100) : 0 }}%
          </span>
        </div>
        <div class="text-2xl font-bold text-[var(--sp-ink)] mt-1 tabular-nums">
          {{ indexedCount }}
          <span class="text-sm font-normal text-[var(--sp-ink-subtle)]">/ {{ documents.length }}</span>
        </div>
        <div class="h-1.5 w-full rounded-full bg-slate-100 mt-2 overflow-hidden">
          <div
            class="h-full rounded-full bg-[var(--sp-success)] transition-all"
            :style="{ width: `${documents.length > 0 ? (indexedCount / documents.length) * 100 : 0}%` }"
          ></div>
        </div>
      </div>
    </section>
  </div>
</template>
