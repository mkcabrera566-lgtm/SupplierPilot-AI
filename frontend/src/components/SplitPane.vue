<script setup lang="ts">
/**
 * Accessible draggable SplitPane with keyboard arrow resizing, localStorage ratio memory,
 * and narrow-viewport tab fallback (preserving both mounted panes and form drafts).
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

const props = withDefaults(
  defineProps<{
    storageKey: string
    defaultRatio?: number
    minLeftPx?: number
    minRightPx?: number
    leftLabel?: string
    rightLabel?: string
  }>(),
  {
    defaultRatio: 42,
    minLeftPx: 360,
    minRightPx: 460,
    leftLabel: '检查项',
    rightLabel: '原文证据',
  },
)

const emit = defineEmits<{
  (e: 'drag-end', ratio: number): void
}>()

const containerRef = ref<HTMLElement | null>(null)
const ratio = ref(props.defaultRatio)
const dragging = ref(false)
const isNarrow = ref(false)
const activeMobileTab = ref<'left' | 'right'>('left')

function clampRatio(nextRatio: number): number {
  const width = containerRef.value?.clientWidth || 1200
  const minLeftPct = Math.min(60, (props.minLeftPx / width) * 100)
  const maxLeftPct = Math.max(minLeftPct, 100 - (props.minRightPx / width) * 100)
  return Math.max(minLeftPct, Math.min(maxLeftPct, nextRatio))
}

function saveRatio(val: number) {
  try {
    localStorage.setItem(props.storageKey, String(Math.round(val * 10) / 10))
  } catch {
    // Ignore storage quota errors
  }
}

function onPointerDown(e: PointerEvent) {
  if (isNarrow.value) return
  dragging.value = true
  const target = e.currentTarget as HTMLElement
  target.setPointerCapture(e.pointerId)
}

function onPointerMove(e: PointerEvent) {
  if (!dragging.value || !containerRef.value) return
  const rect = containerRef.value.getBoundingClientRect()
  const rawPct = ((e.clientX - rect.left) / rect.width) * 100
  ratio.value = clampRatio(rawPct)
}

function onPointerUp(e: PointerEvent) {
  if (!dragging.value) return
  dragging.value = false
  const target = e.currentTarget as HTMLElement
  if (target.hasPointerCapture(e.pointerId)) {
    target.releasePointerCapture(e.pointerId)
  }
  saveRatio(ratio.value)
  emit('drag-end', ratio.value)
}

function onSeparatorKeydown(e: KeyboardEvent) {
  if (e.key === 'ArrowLeft') {
    e.preventDefault()
    ratio.value = clampRatio(ratio.value - 3)
    saveRatio(ratio.value)
    emit('drag-end', ratio.value)
  } else if (e.key === 'ArrowRight') {
    e.preventDefault()
    ratio.value = clampRatio(ratio.value + 3)
    saveRatio(ratio.value)
    emit('drag-end', ratio.value)
  } else if (e.key === 'Home') {
    e.preventDefault()
    ratio.value = clampRatio(props.defaultRatio)
    saveRatio(ratio.value)
    emit('drag-end', ratio.value)
  }
}

function checkViewport() {
  isNarrow.value = window.innerWidth < 1024
}

const gridStyle = computed(() => {
  if (isNarrow.value) return {}
  return {
    gridTemplateColumns: `minmax(${props.minLeftPx}px, ${ratio.value.toFixed(2)}%) 12px minmax(${props.minRightPx}px, 1fr)`,
  }
})

defineExpose({
  showRightTab: () => {
    if (isNarrow.value) activeMobileTab.value = 'right'
  },
})

onMounted(() => {
  checkViewport()
  window.addEventListener('resize', checkViewport)
  try {
    const saved = Number(localStorage.getItem(props.storageKey))
    if (!Number.isNaN(saved) && saved >= 25 && saved <= 70) {
      ratio.value = saved
    }
  } catch {
    // Ignore storage read errors
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', checkViewport)
})
</script>

<template>
  <div class="flex flex-col flex-1 min-h-0">
    <!-- Narrow Viewport Segmented Tab Switcher (preserves both panes & drafts) -->
    <div
      v-if="isNarrow"
      class="px-4 py-2 bg-white border-b border-[var(--sp-border)] flex items-center gap-2 shrink-0"
    >
      <div class="inline-flex p-0.5 rounded-lg bg-slate-100 border border-slate-200 text-xs font-medium">
        <button
          type="button"
          class="px-3 py-1.5 rounded-md border-0 cursor-pointer transition-colors"
          :class="
            activeMobileTab === 'left'
              ? 'bg-white text-[var(--sp-ink)] shadow-xs'
              : 'bg-transparent text-[var(--sp-ink-muted)]'
          "
          @click="activeMobileTab = 'left'"
        >
          {{ leftLabel }}
        </button>
        <button
          type="button"
          class="px-3 py-1.5 rounded-md border-0 cursor-pointer transition-colors"
          :class="
            activeMobileTab === 'right'
              ? 'bg-white text-[var(--sp-ink)] shadow-xs'
              : 'bg-transparent text-[var(--sp-ink-muted)]'
          "
          @click="activeMobileTab = 'right'"
        >
          {{ rightLabel }}
        </button>
      </div>
    </div>

    <!-- Split Workspace Grid -->
    <div
      ref="containerRef"
      class="flex-1 min-h-0"
      :class="[
        isNarrow ? 'flex flex-col p-3' : 'grid p-3.5',
        dragging ? 'select-none cursor-col-resize' : '',
      ]"
      :style="gridStyle"
    >
      <!-- Left Pane -->
      <div v-show="!isNarrow || activeMobileTab === 'left'" class="min-w-0 min-h-0 flex flex-col">
        <slot name="left" />
      </div>

      <!-- Accessible 12px Grab Zone with 1px Visual Hairline -->
      <div
        v-if="!isNarrow"
        role="separator"
        aria-orientation="vertical"
        :aria-valuenow="Math.round(ratio)"
        aria-valuemin="25"
        aria-valuemax="70"
        tabindex="0"
        title="拖拽或使用方向键调整左右比例（Home 重置）"
        class="group relative flex items-center justify-center cursor-col-resize select-none"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="onPointerUp"
        @keydown="onSeparatorKeydown"
      >
        <div
          class="w-px h-full transition-colors"
          :class="dragging ? 'bg-[var(--sp-brand)] w-0.5' : 'bg-slate-200 group-hover:bg-[var(--sp-brand)]'"
        ></div>
        <div
          class="absolute w-1.5 h-8 rounded-full transition-colors"
          :class="
            dragging
              ? 'bg-[var(--sp-brand)]'
              : 'bg-slate-300/80 group-hover:bg-[var(--sp-brand)]'
          "
        ></div>
      </div>

      <!-- Right Pane -->
      <div v-show="!isNarrow || activeMobileTab === 'right'" class="min-w-0 min-h-0 flex flex-col">
        <slot name="right" />
      </div>
    </div>
  </div>
</template>
