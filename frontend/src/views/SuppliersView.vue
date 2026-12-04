<script setup lang="ts">
import { ElMessage } from 'element-plus'
import { onMounted, ref } from 'vue'
import { apiFetch, type SupplierItem } from '../api/client'

const suppliers = ref<SupplierItem[]>([])
const loading = ref(false)
const submitting = ref(false)
const dialogOpen = ref(false)
const form = ref({ code: '', legal_name: '', tier: 'Tier-1', category: '' })

async function load() {
  loading.value = true
  try {
    suppliers.value = await apiFetch<SupplierItem[]>('/api/v1/suppliers')
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '加载供应商列表失败')
  } finally {
    loading.value = false
  }
}

async function createSupplier() {
  submitting.value = true
  try {
    await apiFetch<SupplierItem>('/api/v1/suppliers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        code: form.value.code || null,
        legal_name: form.value.legal_name,
        tier: form.value.tier || null,
        category: form.value.category || null,
      }),
    })
    dialogOpen.value = false
    form.value = { code: '', legal_name: '', tier: 'Tier-1', category: '' }
    ElMessage.success('供应商档案已创建')
    await load()
  } catch (err) {
    ElMessage.error(err instanceof Error ? err.message : '创建供应商失败')
  } finally {
    submitting.value = false
  }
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

function tierBadgeClass(tier?: string | null): string {
  if (!tier) return 'sp-pill-neutral'
  if (tier.toLowerCase().includes('1')) return 'sp-pill-info'
  return 'sp-pill-neutral'
}

onMounted(load)
</script>

<template>
  <div class="space-y-4">
    <div class="sp-card px-5 py-4 flex flex-wrap items-center justify-between gap-3">
      <div>
        <h2 class="text-base font-semibold text-[var(--sp-ink)] m-0">供应商档案</h2>
        <p class="text-xs text-[var(--sp-ink-muted)] mt-1 mb-0">
          统一维护合作供应商主数据、分级属性与业务品类，关联年度及专项合规审计项目。
        </p>
      </div>
      <div class="flex gap-2">
        <el-button plain @click="load">刷新</el-button>
        <el-button type="primary" @click="dialogOpen = true">新建供应商</el-button>
      </div>
    </div>

    <div class="sp-card overflow-hidden">
      <el-table :data="suppliers" v-loading="loading" stripe>
        <el-table-column prop="code" label="编码" width="140">
          <template #default="{ row }">
            <span class="font-mono text-xs font-medium text-[var(--sp-ink-muted)]">
              {{ row.code || '-' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="legal_name" label="供应商法定名称" min-width="240">
          <template #default="{ row }">
            <span class="font-medium text-[var(--sp-ink)]">{{ row.legal_name }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="tier" label="分级" width="120">
          <template #default="{ row }">
            <span class="sp-pill" :class="tierBadgeClass(row.tier)">
              {{ row.tier || '未分级' }}
            </span>
          </template>
        </el-table-column>
        <el-table-column prop="category" label="品类" min-width="160">
          <template #default="{ row }">
            <span class="text-[13px] text-[var(--sp-ink-muted)]">{{ row.category || '-' }}</span>
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="180" align="right">
          <template #default="{ row }">
            <span class="tabular-nums text-xs text-[var(--sp-ink-subtle)]">
              {{ formatDate(row.created_at) }}
            </span>
          </template>
        </el-table-column>

        <template #empty>
          <div class="py-10 text-center text-xs text-[var(--sp-ink-muted)]">
            暂无供应商档案，点击右上角「新建供应商」开始录入
          </div>
        </template>
      </el-table>
    </div>

    <el-dialog v-model="dialogOpen" title="新建供应商" width="460px">
      <el-form label-position="top">
        <el-form-item label="编码">
          <el-input v-model="form.code" placeholder="例如：SUP-001" />
        </el-form-item>
        <el-form-item label="法定名称" required>
          <el-input v-model="form.legal_name" placeholder="例如：Apex Precision Co., Ltd." />
        </el-form-item>
        <el-form-item label="分级">
          <el-select v-model="form.tier" class="w-full" allow-create filterable placeholder="选择或输入分级">
            <el-option label="Tier-1（核心战略）" value="Tier-1" />
            <el-option label="Tier-2（常规合作）" value="Tier-2" />
            <el-option label="Tier-3（备选供应）" value="Tier-3" />
          </el-select>
        </el-form-item>
        <el-form-item label="品类">
          <el-input v-model="form.category" placeholder="例如：精密电子 / 医疗器械" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogOpen = false">取消</el-button>
        <el-button
          type="primary"
          :loading="submitting"
          :disabled="!form.legal_name.trim()"
          @click="createSupplier"
        >
          确认创建
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>
