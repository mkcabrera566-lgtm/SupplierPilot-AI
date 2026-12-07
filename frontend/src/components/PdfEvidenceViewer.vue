<script setup lang="ts">
/**
 * Dark-chrome same-origin PDF.js Evidence Viewer with CanonicalProvenance v1 -> PageViewport
 * coordinate overlay, smooth auto-scroll-to-highlight-center, Fit Width, and PageUp/PageDown
 * navigation (ADR-005, ADR-011). Zero external CDN requests.
 */
import * as pdfjsLib from 'pdfjs-dist'
import type { PDFDocumentProxy, PDFPageProxy } from 'pdfjs-dist'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { apiFetchBinary } from '../api/client'

pdfjsLib.GlobalWorkerOptions.workerSrc = '/pdfjs/pdf.worker.min.mjs'

export interface PdfOverlayRegion {
  bbox: [number, number, number, number]
  polygon?: [number, number][] | null
  source_type?: 'native_text' | 'ocr' | 'table_cell'
  ocr_confidence?: number | null
  needs_visual_review?: boolean
}

export interface PdfOverlayProvenance {
  contract_version?: string
  locator_kind?: string
  precise_locatable?: boolean
  page?: number
  coord_unit?: string
  coord_origin?: string
  reference_box?: string
  crop_box?: [number, number, number, number]
  media_box?: [number, number, number, number]
  rotation_deg?: number
  regions?: PdfOverlayRegion[]
  source_type?: 'native_text' | 'ocr' | 'table_cell'
  ocr_confidence?: number | null
  needs_visual_review?: boolean
}

const props = defineProps<{
  documentId: string | null
  versionId: string | null
  filename?: string
  highlightProvenance?: PdfOverlayProvenance | null
  highlightKey?: string | number | null
  highlightLabel?: string | null
}>()

const pdfDoc = shallowRef<PDFDocumentProxy | null>(null)
const canvasRef = ref<HTMLCanvasElement | null>(null)
const scrollContainerRef = ref<HTMLElement | null>(null)
const loading = ref(false)
const loadError = ref<string | null>(null)
const currentPage = ref(1)
const totalPages = ref(0)
const zoom = ref(1.15)
const userRotation = ref(0)
const viewportWidth = ref(0)
const viewportHeight = ref(0)
const pulseActive = ref(false)
const fitWidthMode = ref(true)

interface RenderedOverlayRect {
  left: number
  top: number
  width: number
  height: number
  sourceType: string
  confidence: number | null
  needsVisualReview: boolean
  polygonPoints?: string
}

const renderedOverlays = ref<RenderedOverlayRect[]>([])
let currentRenderTask: { cancel: () => void } | null = null
let cachedBinaryUrl: string | null = null

const provenanceBanner = computed<{ type: 'warning' | 'info'; message: string } | null>(() => {
  const p = props.highlightProvenance
  if (!p) return null
  if (p.contract_version && p.contract_version !== '1.0') {
    return {
      type: 'warning',
      message: `坐标协议版本为 ${p.contract_version}，已自动回退至页级定位，请直接核对本页原文。`,
    }
  }
  if (p.precise_locatable === false) {
    return {
      type: 'info',
      message: '该证据暂无精确框坐标，已自动定位至对应页码，请结合原文上下文核对。',
    }
  }
  if (p.needs_visual_review) {
    const conf = typeof p.ocr_confidence === 'number' ? `（识别置信度 ${Math.round(p.ocr_confidence * 100)}%）` : ''
    return {
      type: 'warning',
      message: `当前区域为待视觉核对 OCR 证据${conf}，请直接对照高亮原图核验日期、金额及印章。`,
    }
  }
  return null
})

async function loadDocument() {
  if (pdfDoc.value) {
    await pdfDoc.value.destroy()
    pdfDoc.value = null
  }
  if (cachedBinaryUrl) {
    URL.revokeObjectURL(cachedBinaryUrl)
    cachedBinaryUrl = null
  }
  renderedOverlays.value = []
  totalPages.value = 0
  loadError.value = null

  if (!props.documentId || !props.versionId) return

  loading.value = true
  try {
    const url = `/api/v1/documents/${props.documentId}/versions/${props.versionId}/content`
    const { data } = await apiFetchBinary(url)
    cachedBinaryUrl = URL.createObjectURL(new Blob([data], { type: 'application/pdf' }))
    const loadingTask = pdfjsLib.getDocument({
      data: new Uint8Array(data),
      cMapUrl: '/pdfjs/cmaps/',
      cMapPacked: true,
      standardFontDataUrl: '/pdfjs/standard_fonts/',
      useSystemFonts: false,
    })
    const doc = await loadingTask.promise
    pdfDoc.value = doc
    totalPages.value = doc.numPages
    const targetPage = props.highlightProvenance?.page
    currentPage.value =
      targetPage && targetPage >= 1 && targetPage <= doc.numPages ? targetPage : 1
    // The loading placeholder replaces the canvas. Wait until it is mounted before rendering.
    loading.value = false
    await nextTick()
    if (fitWidthMode.value) {
      await computeFitWidthScale()
    }
    await renderCurrentPage(true)
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : 'PDF 原文加载失败'
  } finally {
    loading.value = false
  }
}

async function computeFitWidthScale() {
  const doc = pdfDoc.value
  const container = scrollContainerRef.value
  if (!doc || !container) return
  const page = await doc.getPage(currentPage.value)
  const effectiveRotation = (page.rotate + userRotation.value) % 360
  const baseVp = page.getViewport({ scale: 1.0, rotation: effectiveRotation })
  const available = Math.max(320, container.clientWidth - 48)
  const nextScale = Math.max(0.7, Math.min(2.0, Math.round((available / baseVp.width) * 20) / 20))
  zoom.value = nextScale
}

function computeOverlaysForPage(page: PDFPageProxy, viewport: pdfjsLib.PageViewport) {
  const p = props.highlightProvenance
  if (
    !p ||
    p.locator_kind !== 'pdf_regions' ||
    p.contract_version !== '1.0' ||
    p.precise_locatable === false ||
    p.page !== currentPage.value ||
    !p.regions?.length
  ) {
    renderedOverlays.value = []
    return
  }

  const cropBox = p.crop_box || (page.view as [number, number, number, number]) || [0, 0, 0, 0]
  const cx0 = cropBox[0] || 0
  const cy0 = cropBox[1] || 0

  const rects: RenderedOverlayRect[] = []
  for (const reg of p.regions) {
    const [x0, y0, x1, y1] = reg.bbox
    const [vx0, vy0, vx1, vy1] = viewport.convertToViewportRectangle([
      cx0 + x0,
      cy0 + y0,
      cx0 + x1,
      cy0 + y1,
    ])
    const left = Math.min(vx0, vx1)
    const top = Math.min(vy0, vy1)
    const width = Math.max(Math.abs(vx1 - vx0), 8)
    const height = Math.max(Math.abs(vy1 - vy0), 8)

    let polygonPoints: string | undefined
    if (reg.polygon && reg.polygon.length >= 3) {
      polygonPoints = reg.polygon
        .map(([px, py]) => {
          const [vx, vy] = viewport.convertToViewportPoint(cx0 + px, cy0 + py)
          return `${vx.toFixed(1)},${vy.toFixed(1)}`
        })
        .join(' ')
    }

    rects.push({
      left,
      top,
      width,
      height,
      sourceType: reg.source_type || p.source_type || 'native_text',
      confidence: reg.ocr_confidence ?? p.ocr_confidence ?? null,
      needsVisualReview: Boolean(reg.needs_visual_review ?? p.needs_visual_review),
      polygonPoints,
    })
  }
  renderedOverlays.value = rects
}

function scrollHighlightToCenter() {
  const container = scrollContainerRef.value
  const first = renderedOverlays.value[0]
  if (!container || !first) return
  const padTop = 24
  const targetTop = Math.max(0, padTop + first.top + first.height / 2 - container.clientHeight / 2)
  const targetLeft = Math.max(0, first.left + first.width / 2 - container.clientWidth / 2)
  container.scrollTo({ top: targetTop, left: targetLeft, behavior: 'smooth' })
}

async function renderCurrentPage(shouldScrollToHighlight = false) {
  const doc = pdfDoc.value
  const canvas = canvasRef.value
  if (!doc || !canvas || currentPage.value < 1 || currentPage.value > doc.numPages) return

  if (currentRenderTask) {
    currentRenderTask.cancel()
    currentRenderTask = null
  }

  const page = await doc.getPage(currentPage.value)
  const effectiveRotation = (page.rotate + userRotation.value) % 360
  const viewport = page.getViewport({ scale: zoom.value, rotation: effectiveRotation })
  const dpr = Math.min(window.devicePixelRatio || 1, 2.5)

  viewportWidth.value = viewport.width
  viewportHeight.value = viewport.height

  canvas.width = Math.floor(viewport.width * dpr)
  canvas.height = Math.floor(viewport.height * dpr)
  canvas.style.width = `${viewport.width}px`
  canvas.style.height = `${viewport.height}px`

  const ctx = canvas.getContext('2d')
  if (!ctx) return
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)

  const renderTask = page.render({ canvasContext: ctx, viewport })
  currentRenderTask = renderTask
  try {
    await renderTask.promise
    computeOverlaysForPage(page, viewport)
    if (shouldScrollToHighlight) {
      await nextTick()
      scrollHighlightToCenter()
    }
  } catch (err) {
    if (err instanceof Error && err.name === 'RenderingCancelledException') return
  } finally {
    if (currentRenderTask === renderTask) {
      currentRenderTask = null
    }
  }
}

function goPage(delta: number) {
  const next = currentPage.value + delta
  if (next >= 1 && next <= totalPages.value) {
    currentPage.value = next
  }
}

function adjustZoom(delta: number) {
  fitWidthMode.value = false
  zoom.value = Math.max(0.6, Math.min(2.6, Math.round((zoom.value + delta) * 10) / 10))
}

async function fitToWidth() {
  fitWidthMode.value = true
  await computeFitWidthScale()
  await renderCurrentPage(false)
}

function rotateClockwise() {
  userRotation.value = (userRotation.value + 90) % 360
}

function openOriginal() {
  if (cachedBinaryUrl) {
    window.open(cachedBinaryUrl, '_blank', 'noopener')
  }
}

function onViewerKeydown(e: KeyboardEvent) {
  if (e.isComposing) return
  if (e.key === 'PageDown') {
    e.preventDefault()
    goPage(1)
  } else if (e.key === 'PageUp') {
    e.preventDefault()
    goPage(-1)
  }
}

defineExpose({ fitToWidth })

watch(
  () => [props.documentId, props.versionId],
  () => {
    userRotation.value = 0
    void loadDocument()
  },
  { immediate: true },
)

watch(
  () => [props.highlightProvenance, props.highlightKey],
  () => {
    const targetPage = props.highlightProvenance?.page
    if (targetPage && targetPage >= 1 && targetPage <= totalPages.value) {
      if (currentPage.value !== targetPage) {
        currentPage.value = targetPage
      } else {
        void renderCurrentPage(true)
      }
      pulseActive.value = false
      requestAnimationFrame(() => {
        pulseActive.value = true
      })
    } else {
      void renderCurrentPage(true)
    }
  },
)

watch([currentPage, zoom, userRotation], () => {
  void renderCurrentPage(Boolean(props.highlightProvenance?.page === currentPage.value))
})

onBeforeUnmount(() => {
  if (currentRenderTask) currentRenderTask.cancel()
  if (pdfDoc.value) void pdfDoc.value.destroy()
  if (cachedBinaryUrl) URL.revokeObjectURL(cachedBinaryUrl)
})
</script>

<template>
  <div
    tabindex="0"
    class="flex flex-col h-full bg-[var(--sp-pdf-canvas)] rounded-xl overflow-hidden border border-slate-700/80 shadow-sm focus:outline-none"
    @keydown="onViewerKeydown"
  >
    <!-- Dark Slate Viewer Chrome (#1E293B) -->
    <div
      class="min-h-11 shrink-0 flex flex-wrap items-center justify-between px-3 py-1.5 bg-[var(--sp-pdf-chrome)] border-b border-slate-700/80 text-slate-200 text-xs gap-2"
    >
      <div class="flex items-center gap-2 min-w-0">
        <span class="w-2 h-2 rounded-full bg-emerald-400 shrink-0"></span>
        <span class="font-medium text-slate-100 truncate max-w-[220px]" :title="filename">
          {{ filename || 'PDF 原文预览' }}
        </span>
        <span
          v-if="totalPages > 0"
          class="px-1.5 py-0.5 rounded bg-slate-800 border border-slate-700 text-slate-300 tabular-nums text-[11px]"
        >
          {{ currentPage }} / {{ totalPages }}
        </span>
      </div>

      <div class="flex flex-wrap items-center gap-1 min-w-0">
        <button
          type="button"
          class="w-7 h-7 rounded-md bg-slate-800/80 hover:bg-slate-700 disabled:opacity-35 text-slate-200 cursor-pointer border border-slate-700/70 flex items-center justify-center transition-colors"
          :disabled="currentPage <= 1"
          title="上一页 (PageUp)"
          @click="goPage(-1)"
        >
          ‹
        </button>
        <button
          type="button"
          class="w-7 h-7 rounded-md bg-slate-800/80 hover:bg-slate-700 disabled:opacity-35 text-slate-200 cursor-pointer border border-slate-700/70 flex items-center justify-center transition-colors"
          :disabled="currentPage >= totalPages"
          title="下一页 (PageDown)"
          @click="goPage(1)"
        >
          ›
        </button>

        <span class="w-px h-4 bg-slate-700 mx-1"></span>

        <button
          type="button"
          class="w-7 h-7 rounded-md bg-slate-800/80 hover:bg-slate-700 text-slate-200 cursor-pointer border border-slate-700/70 flex items-center justify-center transition-colors"
          title="缩小"
          @click="adjustZoom(-0.15)"
        >
          −
        </button>
        <span class="w-11 text-center tabular-nums text-slate-300 text-[11px]">
          {{ Math.round(zoom * 100) }}%
        </span>
        <button
          type="button"
          class="w-7 h-7 rounded-md bg-slate-800/80 hover:bg-slate-700 text-slate-200 cursor-pointer border border-slate-700/70 flex items-center justify-center transition-colors"
          title="放大"
          @click="adjustZoom(0.15)"
        >
          +
        </button>
        <button
          type="button"
          class="px-2 h-7 rounded-md cursor-pointer border text-[11px] transition-colors ml-0.5"
          :class="
            fitWidthMode
              ? 'bg-blue-600/25 border-blue-500/50 text-blue-200'
              : 'bg-slate-800/80 hover:bg-slate-700 border-slate-700/70 text-slate-300'
          "
          title="适应宽度"
          @click="fitToWidth"
        >
          适宽
        </button>
        <button
          type="button"
          class="px-2 h-7 rounded-md bg-slate-800/80 hover:bg-slate-700 text-slate-300 cursor-pointer border border-slate-700/70 text-[11px] transition-colors"
          title="顺时针旋转 90°"
          @click="rotateClockwise"
        >
          ↻ 90°
        </button>
        <button
          v-if="cachedBinaryUrl"
          type="button"
          class="px-2.5 h-7 rounded-md bg-emerald-600/20 hover:bg-emerald-600/35 text-emerald-200 border border-emerald-500/40 cursor-pointer text-[11px] font-medium ml-1 transition-colors"
          @click="openOriginal"
        >
          已验快照 ↗
        </button>
      </div>
    </div>

    <!-- Fallback / OCR Visual Review Banner -->
    <div
      v-if="provenanceBanner"
      class="px-4 py-2 text-xs flex items-center gap-2 border-b shrink-0"
      :class="
        provenanceBanner.type === 'warning'
          ? 'bg-amber-950/90 text-amber-200 border-amber-700/60'
          : 'bg-slate-800/95 text-slate-200 border-slate-700'
      "
    >
      <span
        class="w-4 h-4 rounded-full flex items-center justify-center text-[10px] font-bold shrink-0"
        :class="provenanceBanner.type === 'warning' ? 'bg-amber-500 text-slate-950' : 'bg-blue-500 text-white'"
      >
        !
      </span>
      <span>{{ provenanceBanner.message }}</span>
    </div>

    <!-- Scrollable Dark PDF Canvas + Glowing Coordinate Overlay Layer -->
    <div
      ref="scrollContainerRef"
      class="flex-1 overflow-auto p-6 flex justify-center items-start bg-[var(--sp-pdf-canvas)]"
    >
      <div v-if="loading" class="text-slate-300 text-xs py-24 flex items-center gap-2">
        <span class="w-2 h-2 rounded-full bg-blue-400 animate-pulse"></span>
        正在加载不可变 PDF 原文快照...
      </div>
      <div
        v-else-if="loadError"
        class="text-rose-200 text-xs py-6 px-5 bg-rose-950/60 rounded-xl border border-rose-800/60 max-w-sm text-center"
      >
        {{ loadError }}
      </div>
      <div v-else-if="!documentId" class="text-slate-300/80 text-xs py-24 text-center max-w-xs leading-relaxed">
        点击左侧任意证据引文按钮，即可自动跳转至对应版本、页码并居中高亮原文坐标。
      </div>
      <div
        v-else
        class="relative shadow-[0_14px_36px_rgba(15,23,42,0.45)] bg-white rounded-[2px]"
        :style="{ width: `${viewportWidth}px`, height: `${viewportHeight}px` }"
      >
        <canvas ref="canvasRef" class="block"></canvas>

        <!-- CanonicalProvenance v1 PageViewport Coordinate Overlay -->
        <svg
          v-if="renderedOverlays.length > 0"
          class="absolute inset-0 pointer-events-none"
          :width="viewportWidth"
          :height="viewportHeight"
        >
          <g v-for="(ov, idx) in renderedOverlays" :key="idx">
            <polygon
              v-if="ov.polygonPoints"
              :points="ov.polygonPoints"
              :fill="
                ov.sourceType === 'ocr' || ov.needsVisualReview
                  ? 'rgba(217, 119, 6, 0.22)'
                  : ov.sourceType === 'table_cell'
                    ? 'rgba(8, 122, 93, 0.20)'
                    : 'rgba(36, 84, 214, 0.16)'
              "
              :stroke="
                ov.sourceType === 'ocr' || ov.needsVisualReview
                  ? '#d97706'
                  : ov.sourceType === 'table_cell'
                    ? '#087a5d'
                    : '#2454d6'
              "
              stroke-width="2"
            />
            <rect
              v-else
              :x="ov.left"
              :y="ov.top"
              :width="ov.width"
              :height="ov.height"
              rx="4"
              :fill="
                ov.sourceType === 'ocr' || ov.needsVisualReview
                  ? 'rgba(217, 119, 6, 0.22)'
                  : ov.sourceType === 'table_cell'
                    ? 'rgba(8, 122, 93, 0.20)'
                    : 'rgba(36, 84, 214, 0.16)'
              "
              :stroke="
                ov.sourceType === 'ocr' || ov.needsVisualReview
                  ? '#d97706'
                  : ov.sourceType === 'table_cell'
                    ? '#087a5d'
                    : '#2454d6'
              "
              stroke-width="2"
            />
          </g>
        </svg>

        <!-- Glowing Floating Provenance Tag + Pulse Ring -->
        <div
          v-for="(ov, idx) in renderedOverlays"
          :key="`ring-${idx}`"
          class="absolute pointer-events-none rounded"
          :class="{ 'sp-highlight-pulse': pulseActive }"
          :style="{
            left: `${ov.left}px`,
            top: `${ov.top}px`,
            width: `${ov.width}px`,
            height: `${ov.height}px`,
            boxShadow:
              ov.sourceType === 'ocr' || ov.needsVisualReview
                ? '0 0 14px rgba(217, 119, 6, 0.35)'
                : '0 0 14px rgba(36, 84, 214, 0.32)',
          }"
        >
          <span
            v-if="idx === 0"
            class="absolute -top-6 right-0 px-2 py-0.5 rounded-full text-white text-[11px] font-medium whitespace-nowrap shadow-md"
            :class="
              ov.sourceType === 'ocr' || ov.needsVisualReview
                ? 'bg-amber-600'
                : 'bg-[var(--sp-brand)]'
            "
          >
            <template v-if="ov.sourceType === 'ocr' || ov.needsVisualReview">
              待核 OCR{{ ov.confidence !== null ? ` · ${Math.round(ov.confidence * 100)}%` : '' }}
            </template>
            <template v-else>
              {{ highlightLabel || '原文已核验' }}
            </template>
          </span>
        </div>
      </div>
    </div>
  </div>
</template>
