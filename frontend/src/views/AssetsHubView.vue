<script setup lang="ts">
import { ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import DocumentsView from './DocumentsView.vue'
import ProjectsView from './ProjectsView.vue'
import SuppliersView from './SuppliersView.vue'

const route = useRoute()
const router = useRouter()

type HubTab = 'projects' | 'documents' | 'suppliers'
const activeTab = ref<HubTab>('projects')

function syncFromRoute() {
  const q = typeof route.query.tab === 'string' ? route.query.tab : ''
  if (q === 'documents' || q === 'suppliers' || q === 'projects') {
    activeTab.value = q
  }
}

function switchTab(tab: HubTab) {
  activeTab.value = tab
  const nextQuery: Record<string, string> = { tab }
  if (tab === 'projects') {
    if (typeof route.query.projectId === 'string') nextQuery.projectId = route.query.projectId
    if (typeof route.query.capaId === 'string') nextQuery.capaId = route.query.capaId
  }
  void router.replace({ path: '/assets', query: nextQuery })
}

syncFromRoute()
watch(() => route.query.tab, syncFromRoute)
</script>

<template>
  <div class="space-y-4">
    <header class="sp-page-header">
      <div>
        <h1>项目与档案</h1>
        <p>集中查看审查项目、证据文档与合作方档案。</p>
      </div>
      <div class="sp-segmented">
        <button
          v-for="tab in [
            { key: 'projects', label: '审查项目与 CAPA 整改' },
            { key: 'documents', label: '证据文档库' },
            { key: 'suppliers', label: '审查对象 / 合作方' },
          ]"
          :key="tab.key"
          type="button"
          :aria-pressed="activeTab === tab.key"
          @click="switchTab(tab.key as HubTab)"
        >
          {{ tab.label }}
        </button>
      </div>
    </header>

    <ProjectsView v-if="activeTab === 'projects'" />
    <DocumentsView v-else-if="activeTab === 'documents'" />
    <SuppliersView v-else />
  </div>
</template>
