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
  void router.replace({ path: '/assets', query: { tab } })
}

syncFromRoute()
watch(() => route.query.tab, syncFromRoute)
</script>

<template>
  <div class="space-y-4">
    <!-- Clean Segmented Hub Switcher -->
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="inline-flex p-1 rounded-xl bg-white border border-[var(--sp-border)] text-xs font-medium shadow-xs">
        <button
          v-for="tab in [
            { key: 'projects', label: '审查项目与 CAPA 整改' },
            { key: 'documents', label: '证据文档库' },
            { key: 'suppliers', label: '审查对象 / 合作方' },
          ]"
          :key="tab.key"
          type="button"
          class="px-3.5 py-1.5 rounded-lg border-0 cursor-pointer transition-colors"
          :class="
            activeTab === tab.key
              ? 'bg-[var(--sp-brand)] text-white'
              : 'bg-transparent text-[var(--sp-ink-muted)] hover:text-[var(--sp-ink)]'
          "
          @click="switchTab(tab.key as HubTab)"
        >
          {{ tab.label }}
        </button>
      </div>
    </div>

    <ProjectsView v-if="activeTab === 'projects'" />
    <DocumentsView v-else-if="activeTab === 'documents'" />
    <SuppliersView v-else />
  </div>
</template>
