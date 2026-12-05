<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { apiFetch, type AuditProjectItem, type SupplierItem } from '../api/client'
import CapaDrawer from '../components/CapaDrawer.vue'

const route = useRoute()
const router = useRouter()
const projects = ref<AuditProjectItem[]>([])
const suppliers = ref<SupplierItem[]>([])
const loading = ref(false)
const submitting = ref(false)
const dialogOpen = ref(false)
const form = ref({ title: '', supplier_id: '' })

const capaDrawerOpen = ref(false)
const capaProjectId = ref('')
const capaProjectTitle = ref('')
const capaInitialId = ref('')

function openCapa(project: AuditProjectItem, initialCapaId = '') {
  capaProjectId.value = project.id
  capaProjectTitle.value = project.title
  capaInitialId.value = initialCapaId
  capaDrawerOpen.value = true
}

function tryOpenCapaFromQuery() {
  const qProj = typeof route.query.projectId === 'string' ? route.query.projectId : ''
  const qCapa = typeof route.query.capaId === 'string' ? route.query.capaId : ''
  if (!qProj || projects.value.length === 0) return
  const matched = projects.value.find((p) => p.id === qProj)
  if (matched) {
    openCapa(matched, qCapa)
  }
}

watch(
  () => [route.query.projectId, route.query.capaId],
  () => {
    tryOpenCapaFromQuery()
  },
)

watch(capaDrawerOpen, (open) => {
  if (!open && (route.query.projectId || route.query.capaId)) {
    const cleaned = { ...route.query }
    delete cleaned.projectId
    delete cleaned.capaId
    void router.replace({ path: route.path, query: cleaned })
  }
})

async function load() {
  loading.value = true
  try {
    const [p, s] = await Promise.all([
      apiFetch<AuditProjectItem[]>('/api/v1/projects'),
      apiFetch<SupplierItem[]>('/api/v1/suppliers'),
    ])
    projects.value = p
    suppliers.value = s
    tryOpenCapaFromQuery()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '加载审计项目失败')
  } finally {
    loading.value = false
  }
}

async function createProject() {
  submitting.value = true
  try {
    await apiFetch('/api/v1/projects', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: form.value.title, supplier_id: form.value.supplier_id }),
    })
    dialogOpen.value = false
    form.value = { title: '', supplier_id: '' }
    ElMessage.success('审计项目已创建')
    await load()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '创建审计项目失败')
  } finally {
    submitting.value = false
  }
}

function statusClass(status?: string | null): string {
  const s = (status || '').toLowerCase()
  if (s === 'active' || s === 'in_progress') return 'sp-pill-info'
  if (s === 'completed' || s === 'closed') return 'sp-pill-success'
  return 'sp-pill-neutral'
}

function statusLabel(status?: string | null): string {
  const map: Record<string, string> = {
    active: '进行中',
    in_progress: '进行中',
    completed: '已完成',
    closed: '已归档',
    archived: '已归档',
    draft: '草稿',
  }
  const s = (status || '').toLowerCase()
  return map[s] ?? status ?? '进行中'
}

function formatDate(iso?: string | null): string {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
}

function openRuns(projectId: string) {
  void router.push({ path: '/runs', query: { projectId } })
}

function openWorkbench(projectId: string) {
  void router.push({ path: '/workbench', query: { projectId } })
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <header class="sp-page-header">
      <div>
        <h2>审计项目</h2>
        <p>按供应商管理审查项目，查看审计任务、整改进度与原文证据。</p>
      </div>
      <div class="sp-actions">
        <el-button plain @click="load">刷新</el-button>
        <el-button type="primary" @click="dialogOpen = true">新建项目</el-button>
      </div>
    </header>

    <div class="sp-card overflow-hidden">
      <el-table :data="projects" v-loading="loading" stripe>
        <el-table-column prop="title" label="项目名称" min-width="260">
          <template #default="{ row }">
            <div class="font-medium text-[var(--sp-ink)]">{{ row.title }}</div>
          </template>
        </el-table-column>
        <el-table-column prop="supplier_name" label="供应商" min-width="190">
          <template #default="{ row }">
            <span class="text-[13px] text-[var(--sp-ink-muted)]">
              {{ row.supplier_name || '-' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="status" label="状态" width="110">
          <template #default="{ row }">
            <span class="sp-pill" :class="statusClass(row.status)">
              {{ statusLabel(row.status) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="170" align="right">
          <template #default="{ row }">
            <span class="tabular-nums text-xs text-[var(--sp-ink-subtle)]">
              {{ formatDate(row.created_at) }}
            </span>
          </template>
        </el-table-column>
        <el-table-column label="快捷入口" width="270" align="right">
          <template #default="{ row }">
            <div class="flex justify-end gap-1.5">
              <el-button size="small" type="primary" plain @click="openRuns(row.id)">
                审计任务
              </el-button>
              <el-button size="small" plain @click="openCapa(row)">
                整改闭环
              </el-button>
              <el-button size="small" plain @click="openWorkbench(row.id)">
                证据定位
              </el-button>
            </div>
          </template>
        </el-table-column>

        <template #empty>
          <div class="py-10 text-center text-xs text-[var(--sp-ink-muted)]">
            暂无审计项目。新建项目后可发起供应商合规审计。
          </div>
        </template>
      </el-table>
    </div>

    <el-dialog v-model="dialogOpen" title="新建审计项目" width="460px">
      <el-form label-position="top">
        <el-form-item label="项目名称" required>
          <el-input v-model="form.title" placeholder="例如：2026 ISO 9001 年度供应商审计" />
        </el-form-item>
        <el-form-item label="目标供应商" required>
          <el-select v-model="form.supplier_id" class="w-full" placeholder="选择供应商">
            <el-option v-for="s in suppliers" :key="s.id" :label="s.legal_name" :value="s.id" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button
          type="primary"
          :loading="submitting"
          :disabled="!form.title.trim() || !form.supplier_id"
          @click="createProject"
        >
          确认创建
        </el-button>
      </template>
    </el-dialog>

    <CapaDrawer
      v-model="capaDrawerOpen"
      :project-id="capaProjectId"
      :project-title="capaProjectTitle"
      :initial-capa-id="capaInitialId"
    />
  </div>
</template>
