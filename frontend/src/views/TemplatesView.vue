<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { apiFetch, type AuditTemplateItem } from '../api/client'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

const loading = ref(false)
const bootstrapping = ref(false)
const templates = ref<AuditTemplateItem[]>([])
const selectedId = ref('')

// Create custom playbook modal
const createDialogOpen = ref(false)
const creating = ref(false)
const newForm = ref({
  name: '',
  standard_code: 'CUSTOM-POLICY',
  items: [
    {
      item_code: 'CHK-01',
      title: '',
      requirement_text: '',
      weight: '50.00',
      severity_default: 'critical' as 'critical' | 'major' | 'minor' | 'observation',
    },
    {
      item_code: 'CHK-02',
      title: '',
      requirement_text: '',
      weight: '50.00',
      severity_default: 'major' as 'critical' | 'major' | 'minor' | 'observation',
    },
  ],
})

const canManageTemplates = computed(() =>
  ['tenant_admin', 'audit_manager'].includes(auth.principal?.role || ''),
)
const canBootstrap = computed(() =>
  ['tenant_admin', 'audit_manager', 'auditor'].includes(auth.principal?.role || ''),
)

const selectedTemplate = computed(
  () => templates.value.find((t) => t.id === selectedId.value) ?? templates.value[0] ?? null,
)

function severityLabel(sev?: string | null): string {
  const map: Record<string, string> = {
    critical: '极高风险',
    major: '主要条款',
    minor: '次要条款',
    observation: '观察项',
  }
  return sev ? map[sev] || sev : '主要条款'
}

function severityPill(sev?: string | null): string {
  if (sev === 'critical') return 'sp-pill-danger'
  if (sev === 'major') return 'sp-pill-warning'
  if (sev === 'minor') return 'sp-pill-info'
  return 'sp-pill-neutral'
}

async function load() {
  loading.value = true
  try {
    templates.value = await apiFetch<AuditTemplateItem[]>('/api/v1/templates')
    if (templates.value.length > 0 && !templates.value.some((t) => t.id === selectedId.value)) {
      selectedId.value = templates.value[0].id
    }
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '加载审查规则库失败')
  } finally {
    loading.value = false
  }
}

async function importPresets() {
  bootstrapping.value = true
  try {
    templates.value = await apiFetch<AuditTemplateItem[]>('/api/v1/templates/bootstrap-presets', {
      method: 'POST',
    })
    if (templates.value.length > 0) {
      selectedId.value = templates.value[0].id
    }
    ElMessage.success('已同步 4 套标准中文行业合规审查模板（供应链 / 合同 / 招投标 / EHS）')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '导入行业标准库失败')
  } finally {
    bootstrapping.value = false
  }
}

function addRuleRow() {
  const nextIdx = newForm.value.items.length + 1
  newForm.value.items.push({
    item_code: `CHK-${String(nextIdx).padStart(2, '0')}`,
    title: '',
    requirement_text: '',
    weight: '20.00',
    severity_default: 'major',
  })
}

function removeRuleRow(idx: number) {
  if (newForm.value.items.length <= 1) return
  newForm.value.items.splice(idx, 1)
}

async function submitCreateTemplate() {
  if (!newForm.value.name.trim()) {
    ElMessage.warning('请填写规则模板名称')
    return
  }
  const validItems = newForm.value.items.filter((i) => i.title.trim() && i.requirement_text.trim())
  if (validItems.length === 0) {
    ElMessage.warning('请至少完整填写 1 条检查项标题与核验要求')
    return
  }
  creating.value = true
  try {
    const created = await apiFetch<AuditTemplateItem>('/api/v1/templates', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name: newForm.value.name.trim(),
        version: 1,
        standard_code: newForm.value.standard_code.trim() || 'CUSTOM',
        items: validItems,
      }),
    })
    createDialogOpen.value = false
    newForm.value.name = ''
    await load()
    selectedId.value = created.id
    ElMessage.success('自定义审查规则模板已创建')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '创建规则模板失败')
  } finally {
    creating.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="space-y-4" v-loading="loading">
    <!-- Header -->
    <div class="sp-card px-5 py-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-base font-semibold text-[var(--sp-ink)] m-0">合规审查规则库（Playbooks）</h2>
        <p class="text-xs text-[var(--sp-ink-muted)] mt-1 mb-0">
          沉淀供应链质量、商业合同法务、招投标防废标与 EHS 安全环保多场景审查标准，支持自定义检查项与风险权重。
        </p>
      </div>
      <div class="flex flex-wrap gap-2">
        <el-button v-if="canBootstrap" plain :loading="bootstrapping" @click="importPresets">
          同步行业标准库
        </el-button>
        <el-button v-if="canManageTemplates" type="primary" @click="createDialogOpen = true">
          + 新建规则模板
        </el-button>
      </div>
    </div>

    <div
      v-if="templates.length === 0"
      class="sp-card py-14 text-center space-y-3 text-xs text-[var(--sp-ink-muted)]"
    >
      <div class="text-sm font-semibold text-[var(--sp-ink)]">暂无审查规则模板</div>
      <div>点击右上角「同步行业标准库」，一键加载 4 套常用中文合规审查清单。</div>
    </div>

    <div v-else class="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
      <!-- Left Playbook List -->
      <div class="lg:col-span-4 space-y-2.5">
        <button
          v-for="tpl in templates"
          :key="tpl.id"
          type="button"
          class="w-full text-left p-4 rounded-xl border transition-all cursor-pointer"
          :class="
            selectedTemplate?.id === tpl.id
              ? 'bg-white border-[var(--sp-brand)] ring-2 ring-blue-100 shadow-xs'
              : 'bg-white border-[var(--sp-border)] hover:border-slate-300'
          "
          @click="selectedId = tpl.id"
        >
          <div class="flex items-center justify-between gap-2 mb-1.5">
            <span class="sp-pill sp-pill-info sp-mono text-[10px]">
              {{ tpl.standard_code || 'CUSTOM' }}
            </span>
            <span class="text-[11px] text-[var(--sp-ink-subtle)] tabular-nums">
              v{{ tpl.version }} · {{ tpl.items.length }} 项
            </span>
          </div>
          <div class="text-[14px] font-semibold text-[var(--sp-ink)] leading-snug">
            {{ tpl.name }}
          </div>
        </button>
      </div>

      <!-- Right Playbook Checklist Detail -->
      <div v-if="selectedTemplate" class="lg:col-span-8 sp-card overflow-hidden">
        <div class="px-5 py-4 border-b border-[var(--sp-border)] flex flex-wrap items-center justify-between gap-3 bg-[var(--sp-surface-subtle)]">
          <div>
            <div class="flex items-center gap-2">
              <h3 class="text-base font-semibold text-[var(--sp-ink)] m-0">
                {{ selectedTemplate.name }}
              </h3>
              <span class="sp-pill sp-pill-neutral sp-mono text-[11px]">
                {{ selectedTemplate.standard_code || 'CUSTOM' }} · v{{ selectedTemplate.version }}
              </span>
            </div>
            <div class="text-xs text-[var(--sp-ink-muted)] mt-1">
              共 {{ selectedTemplate.items.length }} 条检查项 · 每次审查任务会自动冻结快照，确保审计口径可复现
            </div>
          </div>
          <el-button type="primary" size="small" @click="router.push('/')">
            去工作台使用此模板 →
          </el-button>
        </div>

        <div class="divide-y divide-[var(--sp-border)]">
          <div
            v-for="item in selectedTemplate.items"
            :key="item.item_code"
            class="px-5 py-4 space-y-1.5 bg-white hover:bg-slate-50/60 transition-colors"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <span class="sp-mono text-xs font-semibold text-[var(--sp-brand)]">
                  {{ item.item_code }}
                </span>
                <span class="text-[13.5px] font-semibold text-[var(--sp-ink)]">
                  {{ item.title }}
                </span>
              </div>
              <div class="flex items-center gap-2">
                <span class="sp-pill" :class="severityPill(item.severity_default)">
                  {{ severityLabel(item.severity_default) }}
                </span>
                <span class="text-xs text-[var(--sp-ink-subtle)] tabular-nums">
                  权重 {{ item.weight }}
                </span>
              </div>
            </div>
            <p class="text-xs text-[var(--sp-ink-muted)] m-0 leading-relaxed">
              {{ item.requirement_text }}
            </p>
          </div>
        </div>
      </div>
    </div>

    <!-- Create Custom Playbook Dialog -->
    <el-dialog v-model="createDialogOpen" title="新建自定义合规审查规则模板" width="680px">
      <el-form label-position="top">
        <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <el-form-item label="模板名称" required>
            <el-input v-model="newForm.name" placeholder="例如：SaaS 数据隐私与 DPA 审查清单" />
          </el-form-item>
          <el-form-item label="标准编码">
            <el-input v-model="newForm.standard_code" placeholder="例如：DPA-GDPR-2026" />
          </el-form-item>
        </div>

        <div class="space-y-2.5 mt-2">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold text-[var(--sp-ink)]">检查项清单</span>
            <el-button size="small" plain @click="addRuleRow">+ 添加一条规则</el-button>
          </div>
          <div
            v-for="(row, idx) in newForm.items"
            :key="idx"
            class="p-3 rounded-xl bg-[var(--sp-surface-subtle)] border border-[var(--sp-border)] space-y-2"
          >
            <div class="grid grid-cols-12 gap-2 items-center">
              <el-input v-model="row.item_code" size="small" class="col-span-2" placeholder="编号" />
              <el-input v-model="row.title" size="small" class="col-span-5" placeholder="检查项标题" />
              <el-select v-model="row.severity_default" size="small" class="col-span-3">
                <el-option value="critical" label="极高风险" />
                <el-option value="major" label="主要条款" />
                <el-option value="minor" label="次要条款" />
                <el-option value="observation" label="观察项" />
              </el-select>
              <el-button
                size="small"
                text
                type="danger"
                class="col-span-2"
                :disabled="newForm.items.length <= 1"
                @click="removeRuleRow(idx)"
              >
                删除
              </el-button>
            </div>
            <el-input
              v-model="row.requirement_text"
              type="textarea"
              :rows="2"
              placeholder="明确描述 AI 需要核验的合规要求、关键日期、金额或必备资质…"
            />
          </div>
        </div>
      </el-form>
      <template #footer>
        <el-button @click="createDialogOpen = false" :disabled="creating">取消</el-button>
        <el-button type="primary" :loading="creating" @click="submitCreateTemplate">
          保存规则模板
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
