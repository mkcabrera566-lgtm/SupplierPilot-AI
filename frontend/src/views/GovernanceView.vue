<script setup lang="ts">
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'
import {
  apiFetch,
  downloadAuthenticatedBlob,
  type ApiKeyItem,
  type AuditEventItem,
  type AuditProjectItem,
  type CreateApiKeyResponse,
  type EgressPolicyResponse,
  type LlmUsageRow,
  type TenantBudgetResponse,
} from '../api/client'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const isAdmin = computed(() => auth.principal?.role === 'tenant_admin')
const activeTab = ref<'budget' | 'egress' | 'apikeys' | 'audit'>('budget')

const loading = ref(false)
const budget = ref<TenantBudgetResponse | null>(null)
const usageRows = ref<LlmUsageRow[]>([])
const egress = ref<EgressPolicyResponse | null>(null)
const apiKeys = ref<ApiKeyItem[]>([])
const auditEvents = ref<AuditEventItem[]>([])
const projects = ref<AuditProjectItem[]>([])
const auditFilterPrefix = ref('')

// Budget update dialog
const budgetDialogOpen = ref(false)
const budgetSaving = ref(false)
const budgetForm = ref({ cap_usd: '100.000000', cap_tokens: 5000000 })

// Reconcile unknown dialog
const reconcileDialogOpen = ref(false)
const reconcileSaving = ref(false)
const reconcileTargetId = ref('')
const reconcileForm = ref({ actual_input_tokens: 0, actual_output_tokens: 0, note: '' })

// Egress policy form
const egressSaving = ref(false)
const egressForm = ref({
  data_egress_policy: 'private_network_only' as 'private_network_only' | 'allow_configured',
  allowed_providers: ['local_deterministic', 'openai_compatible'] as string[],
  default_provider: 'local_deterministic',
  default_model_version: 'sp-audit-rules-v1',
  compat_base_url: '',
  compat_api_key: '',
  openai_api_key: '',
  google_api_key: '',
  anthropic_api_key: '',
})

// API Key create dialog
const keyDialogOpen = ref(false)
const keySaving = ref(false)
const newlyCreatedKey = ref<CreateApiKeyResponse | null>(null)
const keyForm = ref({
  name: '',
  project_id: '',
  scopes: ['runs:read', 'reports:meta:read'] as Array<'runs:read' | 'reports:meta:read'>,
  expires_in_days: 30,
})

const usdProgress = computed(() => {
  if (!budget.value) return 0
  const cap = Number(budget.value.cap_usd || 0)
  if (cap <= 0) return 100
  const used = Number(budget.value.settled_usd || 0) + Number(budget.value.reserved_usd || 0)
  return Math.min(100, Math.round((used / cap) * 100))
})

const tokenProgress = computed(() => {
  if (!budget.value) return 0
  const cap = Number(budget.value.cap_tokens || 0)
  if (cap <= 0) return 100
  const used = Number(budget.value.settled_tokens || 0) + Number(budget.value.reserved_tokens || 0)
  return Math.min(100, Math.round((used / cap) * 100))
})

function formatDateTime(iso?: string | null): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

async function loadAll() {
  loading.value = true
  try {
    const [b, u, e, evs, projs] = await Promise.all([
      apiFetch<TenantBudgetResponse>('/api/v1/governance/budget'),
      apiFetch<LlmUsageRow[]>('/api/v1/governance/llm-usage'),
      apiFetch<EgressPolicyResponse>('/api/v1/governance/egress-policy'),
      apiFetch<AuditEventItem[]>(
        auditFilterPrefix.value
          ? `/api/v1/governance/audit-events?action_prefix=${encodeURIComponent(auditFilterPrefix.value)}`
          : '/api/v1/governance/audit-events',
      ),
      apiFetch<AuditProjectItem[]>('/api/v1/projects'),
    ])
    budget.value = b
    usageRows.value = u
    egress.value = e
    auditEvents.value = evs
    projects.value = projs

    egressForm.value = {
      data_egress_policy: e.data_egress_policy,
      allowed_providers: [...(e.allowed_providers || [])],
      default_provider: e.default_provider || 'local_deterministic',
      default_model_version: e.default_model_version || 'sp-audit-rules-v1',
      compat_base_url: String(
        (e.configured_endpoints?.openai_compatible as { base_url?: string } | undefined)?.base_url || '',
      ),
      compat_api_key: '',
      openai_api_key: '',
      google_api_key: '',
      anthropic_api_key: '',
    }

    if (isAdmin.value) {
      apiKeys.value = await apiFetch<ApiKeyItem[]>('/api/v1/iam/api-keys')
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '加载系统治理数据失败')
  } finally {
    loading.value = false
  }
}

function openBudgetDialog() {
  if (!budget.value) return
  budgetForm.value = {
    cap_usd: String(budget.value.cap_usd),
    cap_tokens: Number(budget.value.cap_tokens),
  }
  budgetDialogOpen.value = true
}

async function saveBudgetCap() {
  budgetSaving.value = true
  try {
    budget.value = await apiFetch<TenantBudgetResponse>('/api/v1/governance/budget', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        cap_usd: budgetForm.value.cap_usd,
        cap_tokens: Number(budgetForm.value.cap_tokens),
      }),
    })
    budgetDialogOpen.value = false
    ElMessage.success('月度预算限额已更新')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '更新预算失败')
  } finally {
    budgetSaving.value = false
  }
}

function openReconcile(attemptId: string) {
  reconcileTargetId.value = attemptId
  reconcileForm.value = { actual_input_tokens: 0, actual_output_tokens: 0, note: '' }
  reconcileDialogOpen.value = true
}

async function confirmReconcile() {
  if (!reconcileTargetId.value || reconcileForm.value.note.trim().length < 2) {
    ElMessage.warning('请填写核销审计说明')
    return
  }
  reconcileSaving.value = true
  try {
    await apiFetch(`/api/v1/governance/reconcile-unknown/${reconcileTargetId.value}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        actual_input_tokens: Number(reconcileForm.value.actual_input_tokens),
        actual_output_tokens: Number(reconcileForm.value.actual_output_tokens),
        note: reconcileForm.value.note.trim(),
      }),
    })
    reconcileDialogOpen.value = false
    ElMessage.success('未知预占已核销结算')
    await loadAll()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '核销失败')
  } finally {
    reconcileSaving.value = false
  }
}

async function saveEgressPolicy() {
  egressSaving.value = true
  try {
    const provider_base_urls: Record<string, string> = {}
    const provider_api_keys: Record<string, string> = {}
    if (egressForm.value.compat_base_url.trim()) {
      provider_base_urls.openai_compatible = egressForm.value.compat_base_url.trim()
    }
    if (egressForm.value.compat_api_key.trim()) {
      provider_api_keys.openai_compatible = egressForm.value.compat_api_key.trim()
    }
    if (egressForm.value.openai_api_key.trim()) {
      provider_api_keys.openai = egressForm.value.openai_api_key.trim()
    }
    if (egressForm.value.google_api_key.trim()) {
      provider_api_keys.google = egressForm.value.google_api_key.trim()
    }
    if (egressForm.value.anthropic_api_key.trim()) {
      provider_api_keys.anthropic = egressForm.value.anthropic_api_key.trim()
    }

    egress.value = await apiFetch<EgressPolicyResponse>('/api/v1/governance/egress-policy', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        data_egress_policy: egressForm.value.data_egress_policy,
        allowed_providers: egressForm.value.allowed_providers,
        default_provider: egressForm.value.default_provider,
        default_model_version: egressForm.value.default_model_version,
        provider_base_urls,
        provider_api_keys,
      }),
    })
    egressForm.value.compat_api_key = ''
    egressForm.value.openai_api_key = ''
    egressForm.value.google_api_key = ''
    egressForm.value.anthropic_api_key = ''
    ElMessage.success('模型路由与出口策略已加密保存，后续新发起的审计任务将自动冻结该配置')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '保存策略失败')
  } finally {
    egressSaving.value = false
  }
}

function openCreateKeyDialog() {
  keyForm.value = {
    name: '',
    project_id: projects.value[0]?.id || '',
    scopes: ['runs:read', 'reports:meta:read'],
    expires_in_days: 30,
  }
  keyDialogOpen.value = true
}

async function submitCreateApiKey() {
  if (!keyForm.value.name.trim() || !keyForm.value.project_id || keyForm.value.scopes.length === 0) {
    ElMessage.warning('请填写密钥名称、绑定项目并勾选至少一个只读权限')
    return
  }
  keySaving.value = true
  try {
    const created = await apiFetch<CreateApiKeyResponse>('/api/v1/iam/api-keys', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: keyForm.value.name.trim(),
        project_id: keyForm.value.project_id,
        scopes: keyForm.value.scopes,
        expires_in_days: Number(keyForm.value.expires_in_days),
      }),
    })
    newlyCreatedKey.value = created
    keyDialogOpen.value = false
    ElMessage.success('只读 API Key 已创建，请立即妥善保存明文密钥（仅展示一次）')
    await loadAll()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '创建 API Key 失败')
  } finally {
    keySaving.value = false
  }
}

async function confirmRevokeKey(item: ApiKeyItem) {
  try {
    await ElMessageBox.confirm(
      `确认立即吊销密钥「${item.name}」（${item.public_id}）？吊销后所有使用该密钥的新请求将立刻返回 401。`,
      '吊销只读 API Key',
      { type: 'warning', confirmButtonText: '确认吊销', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await apiFetch(`/api/v1/iam/api-keys/${item.id}/revoke`, { method: 'POST' })
    ElMessage.success('API Key 已吊销')
    await loadAll()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '吊销 API Key 失败')
  }
}

async function copySecret(secret: string) {
  try {
    await navigator.clipboard.writeText(secret)
    ElMessage.success('已复制到剪贴板')
  } catch {
    ElMessage.info('请手动选中上方密钥进行复制')
  }
}

async function exportAuditLog() {
  try {
    await downloadAuthenticatedBlob(
      '/api/v1/governance/audit-events/export',
      'supplierpilot_audit_events.jsonl',
    )
    ElMessage.success('已导出不可变 JSONL 审计日志（附带 X-Export-SHA256 校验头）')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '导出审计日志失败')
  }
}

onMounted(loadAll)
</script>

<template>
  <div class="space-y-4" v-loading="loading">
    <header class="sp-page-header">
      <div>
        <h2>系统治理与安全审计</h2>
        <p>查看模型开支，管理出口策略和只读密钥，追踪审计事件。</p>
      </div>
      <el-button plain @click="loadAll">刷新数据</el-button>
    </header>

    <!-- Clean Segmented Tab Bar -->
    <div class="sp-segmented">
      <button
        v-for="tab in [
          { key: 'budget', label: '预算与模型账本' },
          { key: 'egress', label: '模型路由与出口策略' },
          { key: 'apikeys', label: '只读 API Keys' },
          { key: 'audit', label: '不可变审计日志' },
        ]"
        :key="tab.key"
        type="button"
        :aria-pressed="activeTab === tab.key"
        @click="activeTab = tab.key as typeof activeTab"
      >
        {{ tab.label }}
      </button>
    </div>

    <!-- Tab 1: Budget & LLM Usage Ledger -->
    <div v-if="activeTab === 'budget'" class="space-y-4">
      <div v-if="budget" class="grid grid-cols-1 md:grid-cols-3 gap-4">
        <div class="sp-kpi space-y-2.5">
          <div class="flex items-center justify-between text-xs text-[var(--sp-ink-muted)]">
            <span>当月金额预算（{{ budget.billing_period }}）</span>
            <span class="sp-pill" :class="budget.overage_frozen ? 'sp-pill-danger' : 'sp-pill-success'">
              {{ budget.overage_frozen ? '已超额冻结' : '正常放行' }}
            </span>
          </div>
          <div class="sp-kpi-value">
            ${{ budget.settled_usd }}
            <span class="text-xs font-normal text-[var(--sp-ink-subtle)]">/ ${{ budget.cap_usd }}</span>
          </div>
          <el-progress :percentage="usdProgress" :stroke-width="6" :show-text="false" />
          <div class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">
            当前在途预占：${{ budget.reserved_usd }}
          </div>
        </div>

        <div class="sp-kpi space-y-2.5">
          <div class="text-xs text-[var(--sp-ink-muted)]">当月 Token 配额</div>
          <div class="sp-kpi-value">
            {{ budget.settled_tokens.toLocaleString() }}
            <span class="text-xs font-normal text-[var(--sp-ink-subtle)]">
              / {{ budget.cap_tokens.toLocaleString() }}
            </span>
          </div>
          <el-progress :percentage="tokenProgress" :stroke-width="6" :show-text="false" />
          <div class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">
            当前在途预占：{{ budget.reserved_tokens.toLocaleString() }} tokens
          </div>
        </div>

        <div class="sp-kpi flex flex-col justify-between">
          <div>
            <div class="text-xs text-[var(--sp-ink-muted)]">待核销未知预占（Unknown）</div>
            <div
              class="sp-kpi-value mt-1"
              :class="{ 'sp-kpi-value-warning': (budget.unknown_count || 0) > 0 }"
            >
              {{ budget.unknown_count || 0 }}
            </div>
            <p class="text-[11px] text-[var(--sp-ink-subtle)] mt-1 mb-0">
              网络超时或上游漏返用量时系统保留最坏预占，防止资金穿透。
            </p>
          </div>
          <div class="pt-3">
            <el-button v-if="isAdmin" size="small" type="primary" plain @click="openBudgetDialog">
              调整月度预算上限
            </el-button>
          </div>
        </div>
      </div>

      <div class="sp-card overflow-hidden">
        <div class="px-4 py-3 border-b border-[var(--sp-border)] text-sm font-semibold text-[var(--sp-ink)]">
          模型调用原子账本明细（最近 200 条）
        </div>
        <el-table :data="usageRows" stripe>
          <el-table-column label="时间" width="160">
            <template #default="{ row }">
              <span class="tabular-nums text-xs text-[var(--sp-ink-subtle)]">
                {{ formatDateTime(row.created_at) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="引擎 / 模型版本" min-width="210">
            <template #default="{ row }">
              <div class="font-medium text-xs text-[var(--sp-ink)]">{{ row.provider }}</div>
              <div class="text-[11px] sp-mono text-[var(--sp-ink-subtle)]">{{ row.model_version }}</div>
            </template>
          </el-table-column>
          <el-table-column label="预占 / 结算金额 (USD)" width="175" align="right">
            <template #default="{ row }">
              <span class="tabular-nums text-xs">
                ${{ row.reserved_usd }} → <strong>${{ row.settled_usd ?? '-' }}</strong>
              </span>
            </template>
          </el-table-column>
          <el-table-column label="结算 Token" width="120" align="right">
            <template #default="{ row }">
              <span class="tabular-nums text-xs text-[var(--sp-ink-muted)]">
                {{ (row.settled_tokens ?? row.reserved_tokens).toLocaleString() }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="账本状态" width="130">
            <template #default="{ row }">
              <span
                class="sp-pill"
                :class="
                  row.status === 'settled'
                    ? 'sp-pill-success'
                    : row.status === 'unknown'
                      ? 'sp-pill-warning'
                      : 'sp-pill-neutral'
                "
              >
                {{ row.status }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="110" align="right">
            <template #default="{ row }">
              <el-button
                v-if="isAdmin && row.status === 'unknown'"
                size="small"
                type="warning"
                plain
                @click="openReconcile(row.attempt_id)"
              >
                人工核销
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <!-- Tab 2: Egress Policy & Model Routing -->
    <div v-if="activeTab === 'egress'" class="sp-card p-5 max-w-3xl space-y-4">
      <div>
        <h3 class="text-sm font-semibold text-[var(--sp-ink)] m-0">默认审计模型与网络出口策略</h3>
        <p class="text-xs text-[var(--sp-ink-muted)] mt-1 mb-0">
          私有化默认走零外网确定性规则引擎；如需接入外部兼容大模型（DeepSeek / Qwen / OpenAI / Gemini），请将出口策略切换为「允许已配置端点」并填写加密凭据。
        </p>
      </div>

      <el-form label-position="top">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <el-form-item label="网络出口策略">
            <el-select v-model="egressForm.data_egress_policy" class="w-full" :disabled="!isAdmin">
              <el-option value="private_network_only" label="仅内网 / 私有端点（Private Only）" />
              <el-option value="allow_configured" label="允许管理员配置的外部模型端点" />
            </el-select>
          </el-form-item>
          <el-form-item label="允许的模型供应商">
            <el-select
              v-model="egressForm.allowed_providers"
              multiple
              class="w-full"
              :disabled="!isAdmin"
            >
              <el-option value="local_deterministic" label="local_deterministic（零外网规则）" />
              <el-option value="openai_compatible" label="openai_compatible（DeepSeek/Qwen/vLLM）" />
              <el-option value="openai" label="openai" />
              <el-option value="google" label="google（Gemini）" />
              <el-option value="anthropic" label="anthropic" />
            </el-select>
          </el-form-item>
        </div>

        <div class="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <el-form-item label="默认执行引擎（新任务将自动冻结此配置）">
            <el-select v-model="egressForm.default_provider" class="w-full" :disabled="!isAdmin">
              <el-option value="local_deterministic" label="local_deterministic" />
              <el-option value="openai_compatible" label="openai_compatible" />
              <el-option value="google" label="google" />
              <el-option value="openai" label="openai" />
              <el-option value="anthropic" label="anthropic" />
            </el-select>
          </el-form-item>
          <el-form-item label="默认模型版本">
            <el-input
              v-model="egressForm.default_model_version"
              :disabled="!isAdmin"
              placeholder="sp-audit-rules-v1 / deepseek-chat / qwen-plus / gemini-2.5-flash"
            />
          </el-form-item>
        </div>

        <div
          v-if="egressForm.default_provider === 'openai_compatible'"
          class="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2 border-t border-[var(--sp-border)]"
        >
          <el-form-item label="OpenAI-Compatible Base URL">
            <el-input
              v-model="egressForm.compat_base_url"
              :disabled="!isAdmin"
              placeholder="例如：https://api.deepseek.com/v1"
            />
          </el-form-item>
          <el-form-item
            :label="`OpenAI-Compatible API Key（${egress?.configured_endpoints?.openai_compatible?.has_api_key ? '已加密存储，留空保持不变' : '未配置'}）`"
          >
            <el-input
              v-model="egressForm.compat_api_key"
              type="password"
              show-password
              :disabled="!isAdmin"
              placeholder="输入新 Key 将使用 AES-256-GCM 加密入库"
            />
          </el-form-item>
        </div>

        <div
          v-else-if="egressForm.default_provider === 'openai'"
          class="pt-2 border-t border-[var(--sp-border)]"
        >
          <el-form-item
            :label="`OpenAI API Key（${egress?.configured_endpoints?.openai?.has_api_key ? '已加密存储，留空保持不变' : '未配置'}）`"
          >
            <el-input
              v-model="egressForm.openai_api_key"
              type="password"
              show-password
              :disabled="!isAdmin"
              placeholder="输入 OpenAI API Key（AES-256-GCM 加密入库）"
            />
          </el-form-item>
        </div>

        <div
          v-else-if="egressForm.default_provider === 'google'"
          class="pt-2 border-t border-[var(--sp-border)]"
        >
          <el-form-item
            :label="`Google Gemini API Key（${egress?.configured_endpoints?.google?.has_api_key ? '已加密存储，留空保持不变' : '未配置'}）`"
          >
            <el-input
              v-model="egressForm.google_api_key"
              type="password"
              show-password
              :disabled="!isAdmin"
              placeholder="输入 Google GenAI API Key（AES-256-GCM 加密入库）"
            />
          </el-form-item>
        </div>

        <div
          v-else-if="egressForm.default_provider === 'anthropic'"
          class="pt-2 border-t border-[var(--sp-border)]"
        >
          <el-form-item
            :label="`Anthropic API Key（${egress?.configured_endpoints?.anthropic?.has_api_key ? '已加密存储，留空保持不变' : '未配置'}）`"
          >
            <el-input
              v-model="egressForm.anthropic_api_key"
              type="password"
              show-password
              :disabled="!isAdmin"
              placeholder="输入 Anthropic API Key（AES-256-GCM 加密入库）"
            />
          </el-form-item>
        </div>

        <div v-if="isAdmin" class="pt-2">
          <el-button type="primary" :loading="egressSaving" @click="saveEgressPolicy">
            保存模型与出口配置
          </el-button>
        </div>
      </el-form>
    </div>

    <!-- Tab 3: Scoped Read-Only API Keys -->
    <div v-if="activeTab === 'apikeys'" class="space-y-4">
      <div
        v-if="newlyCreatedKey"
        class="p-4 rounded-xl bg-amber-50 border border-amber-300 space-y-2 text-xs text-amber-950"
      >
        <div class="font-semibold">新 API Key 已生成（明文仅展示这一次，请立即复制保存）：</div>
        <div class="flex items-center gap-2">
          <code class="flex-1 p-2 rounded bg-white border border-amber-200 sp-mono break-all">
            {{ newlyCreatedKey.plaintext_key }}
          </code>
          <el-button size="small" type="primary" @click="copySecret(newlyCreatedKey.plaintext_key)">
            复制密钥
          </el-button>
          <el-button size="small" plain @click="newlyCreatedKey = null">我已保存</el-button>
        </div>
      </div>

      <div class="sp-card overflow-hidden">
        <div class="px-4 py-3 border-b border-[var(--sp-border)] flex items-center justify-between gap-2">
          <div>
            <div class="text-sm font-semibold text-[var(--sp-ink)]">项目级只读 API Keys（sp_live_*）</div>
            <div class="text-[11px] text-[var(--sp-ink-subtle)] mt-0.5">
              严格遵循权限交集原则：仅可读取绑定项目的任务状态与报告元数据，硬性禁止审批、CAPA 关闭与报告正文下载。
            </div>
          </div>
          <el-button v-if="isAdmin" type="primary" size="small" @click="openCreateKeyDialog">
            签发只读 API Key
          </el-button>
        </div>

        <el-table :data="apiKeys" stripe>
          <el-table-column prop="name" label="名称" min-width="170" />
          <el-table-column label="标识前缀" width="170">
            <template #default="{ row }">
              <span class="sp-mono text-xs text-[var(--sp-ink-muted)]">sp_live_{{ row.public_id }}…</span>
            </template>
          </el-table-column>
          <el-table-column label="授权范围" width="210">
            <template #default="{ row }">
              <div class="flex flex-wrap gap-1">
                <span v-for="sc in row.scopes" :key="sc" class="sp-pill sp-pill-info">{{ sc }}</span>
              </div>
            </template>
          </el-table-column>
          <el-table-column label="状态 / 过期时间" width="200">
            <template #default="{ row }">
              <span class="sp-pill mr-1.5" :class="row.revoked_at ? 'sp-pill-danger' : 'sp-pill-success'">
                {{ row.revoked_at ? '已吊销' : '生效中' }}
              </span>
              <span class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">
                {{ formatDateTime(row.expires_at).slice(0, 10) }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="100" align="right">
            <template #default="{ row }">
              <el-button
                v-if="isAdmin && !row.revoked_at"
                size="small"
                type="danger"
                plain
                @click="confirmRevokeKey(row)"
              >
                吊销
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <!-- Tab 4: Immutable Audit Events -->
    <div v-if="activeTab === 'audit'" class="sp-card overflow-hidden">
      <div class="px-4 py-3 border-b border-[var(--sp-border)] flex flex-wrap items-center justify-between gap-2">
        <div class="text-sm font-semibold text-[var(--sp-ink)]">追加式不可变审计事件日志</div>
        <div class="flex items-center gap-2">
          <el-input
            v-model="auditFilterPrefix"
            size="small"
            placeholder="按动作前缀筛选（如 approval. / capa. / report.）"
            clearable
            style="width: 260px"
            @change="loadAll"
          />
          <el-button v-if="isAdmin" size="small" type="primary" plain @click="exportAuditLog">
            导出 JSONL 清单
          </el-button>
        </div>
      </div>

      <el-table :data="auditEvents" stripe>
        <el-table-column label="发生时间" width="165">
          <template #default="{ row }">
            <span class="tabular-nums text-xs text-[var(--sp-ink-subtle)]">
              {{ formatDateTime(row.occurred_at) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="动作" width="220">
          <template #default="{ row }">
            <span class="sp-mono text-xs font-medium text-[var(--sp-brand)]">{{ row.action }}</span>
          </template>
        </el-table-column>
        <el-table-column label="目标类型" width="150">
          <template #default="{ row }">
            <span class="text-xs text-[var(--sp-ink-muted)]">{{ row.target_type }}</span>
          </template>
        </el-table-column>
        <el-table-column label="摘要详情" min-width="260">
          <template #default="{ row }">
            <span class="sp-mono text-[11px] text-[var(--sp-ink-muted)] break-all">
              {{ JSON.stringify(row.payload_json || {}).slice(0, 140) }}
            </span>
          </template>
        </el-table-column>
      </el-table>
    </div>

    <!-- Budget Update Modal -->
    <el-dialog v-model="budgetDialogOpen" title="调整租户月度预算限额" width="420px">
      <el-form label-position="top">
        <el-form-item label="月度金额上限（USD）">
          <el-input v-model="budgetForm.cap_usd" />
        </el-form-item>
        <el-form-item label="月度 Token 上限">
          <el-input-number v-model="budgetForm.cap_tokens" :min="0" :step="100000" class="w-full" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="budgetDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="budgetSaving" @click="saveBudgetCap">保存限额</el-button>
      </template>
    </el-dialog>

    <!-- Reconcile Unknown Reservation Modal -->
    <el-dialog v-model="reconcileDialogOpen" title="人工核销未知预占（Unknown）" width="440px">
      <el-form label-position="top">
        <div class="grid grid-cols-2 gap-3">
          <el-form-item label="对账实测 Input Tokens">
            <el-input-number v-model="reconcileForm.actual_input_tokens" :min="0" class="w-full" />
          </el-form-item>
          <el-form-item label="对账实测 Output Tokens">
            <el-input-number v-model="reconcileForm.actual_output_tokens" :min="0" class="w-full" />
          </el-form-item>
        </div>
        <el-form-item label="账单核销依据说明" required>
          <el-input v-model="reconcileForm.note" type="textarea" :rows="3" placeholder="填写上游账单流水号与核销原因…" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="reconcileDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="reconcileSaving" @click="confirmReconcile">确认核销</el-button>
      </template>
    </el-dialog>

    <!-- Create Scoped Read-Only API Key Modal -->
    <el-dialog v-model="keyDialogOpen" title="签发项目级只读 API Key" width="460px">
      <el-form label-position="top">
        <el-form-item label="密钥名称" required>
          <el-input v-model="keyForm.name" placeholder="例如：ERP 只读同步密钥" />
        </el-form-item>
        <el-form-item label="绑定单个审计项目" required>
          <el-select v-model="keyForm.project_id" class="w-full" placeholder="选择项目">
            <el-option v-for="p in projects" :key="p.id" :label="p.title" :value="p.id" />
          </el-select>
        </el-form-item>
        <el-form-item label="只读权限范围" required>
          <el-checkbox-group v-model="keyForm.scopes">
            <el-checkbox value="runs:read">runs:read（读取项目任务状态）</el-checkbox>
            <el-checkbox value="reports:meta:read">reports:meta:read（读取已签发报告元数据）</el-checkbox>
          </el-checkbox-group>
        </el-form-item>
        <el-form-item label="有效天数（1-365）">
          <el-input-number v-model="keyForm.expires_in_days" :min="1" :max="365" class="w-full" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="keyDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="keySaving" @click="submitCreateApiKey">立即签发</el-button>
      </template>
    </el-dialog>
  </div>
</template>
