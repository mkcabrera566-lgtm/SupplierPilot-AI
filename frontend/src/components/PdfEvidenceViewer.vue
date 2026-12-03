<script setup lang="ts">
/**
 * Same-origin PDF.js Evidence Viewer with CanonicalProvenance v1 -> PageViewport
 * coordinate overlay (ADR-005, ADR-011).
 * Zero external CDN requests: worker, CMaps, and standard fonts served from /pdfjs/.
 */
import * as pdfjsLib from 'pdfjs-dist'
import type { PDFDocumentProxy, PDFPageProxy } from 'pdfjs-dist'
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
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
}>()

const pdfDoc = shallowRef<PDFDocumentProxy | null>(null)
const canvasRef = ref<HTMLCanvasElement | null>(null)
const loading = ref(false)
const loadError = ref<string | null>(null)
const currentPage = ref(1)
const totalPages = ref(0)
const zoom = ref(1.2)
const userRotation = ref(0)
const viewportWidth = ref(0)
const viewportHeight = ref(0)
const pulseActive = ref(false)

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
      message: `Provenance contract version ${p.contract_version} differs from viewer v1.0; showing page-level fallback.`,
    }
  }
  if (p.precise_locatable === false) {
    return {
      type: 'warning',
      message: 'This evidence element cannot be precisely localized by bounding box; please inspect the page visually.',
    }
  }
  if (p.needs_visual_review) {
    const conf = typeof p.ocr_confidence === 'number' ? ` (${Math.round(p.ocr_confidence * 100)}%)` : ''
    return {
      type: 'warning',
      message: `OCR region flagged for visual review${conf} — verify numbers, dates, and seals directly against the rendered page.`,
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
    await renderCurrentPage()
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : 'Failed to load PDF document'
  } finally {
    loading.value = false
  }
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

  // CanonicalProvenance v1 stores coordinates relative to crop_box bottom_left.
  // PDF.js PageViewport.convertToViewportRectangle expects raw PDF user-space coordinates.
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
    const width = Math.max(Math.abs(vx1 - vx0), 6)
    const height = Math.max(Math.abs(vy1 - vy0), 6)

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

async function renderCurrentPage() {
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
  zoom.value = Math.max(0.6, Math.min(2.6, Math.round((zoom.value + delta) * 10) / 10))
}

function rotateClockwise() {
  userRotation.value = (userRotation.value + 90) % 360
}

function openOriginal() {
  if (cachedBinaryUrl) {
    window.open(cachedBinaryUrl, '_blank', 'noopener')
  }
}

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
        void renderCurrentPage()
      }
      pulseActive.value = false
      requestAnimationFrame(() => {
        pulseActive.value = true
      })
    } else {
      void renderCurrentPage()
    }
  },
)

watch([currentPage, zoom, userRotation], () => {
  void renderCurrentPage()
})

onBeforeUnmount(() => {
  if (currentRenderTask) currentRenderTask.cancel()
  if (pdfDoc.value) void pdfDoc.value.destroy()
  if (cachedBinaryUrl) URL.revokeObjectURL(cachedBinaryUrl)
})
</script>

<template>
  <div class="flex flex-col h-full bg-slate-900 rounded-xl overflow-hidden border border-slate-800">
    <!-- Viewer Toolbar -->
    <div class="flex items-center justify-between px-4 py-2.5 bg-slate-950/90 border-b border-slate-800 text-slate-200 text-xs">
      <div class="flex items-center gap-2 min-w-0">
        <span class="inline-block w-2 h-2 rounded-full bg-emerald-400 shrink-0"></span>
        <span class="font-medium truncate max-w-[240px]" :title="filename">
          {{ filename || 'PDF Evidence Preview' }}
        </span>
        <span v-if="totalPages > 0" class="text-slate-400 tabular-nums">
          · {{ currentPage }} / {{ totalPages }}
        </span>
      </div>
      <div class="flex items-center gap-1.5">
        <button
          type="button"
          class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 cursor-pointer border-0"
          :disabled="currentPage <= 1"
          @click="goPage(-1)"
        >
          ‹
        </button>
        <button
          type="button"
          class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 disabled:opacity-40 text-slate-200 cursor-pointer border-0"
          :disabled="currentPage >= totalPages"
          @click="goPage(1)"
        >
          ›
        </button>
        <span class="w-px h-4 bg-slate-700 mx-1"></span>
        <button
          type="button"
          class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 cursor-pointer border-0"
          @click="adjustZoom(-0.2)"
        >
          −
        </button>
        <span class="w-11 text-center tabular-nums text-slate-300">{{ Math.round(zoom * 100) }}%</span>
        <button
          type="button"
          class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 cursor-pointer border-0"
          @click="adjustZoom(0.2)"
        >
          +
        </button>
        <button
          type="button"
          class="px-2 py-1 rounded bg-slate-800 hover:bg-slate-700 text-slate-200 cursor-pointer border-0 ml-1"
          title="Rotate 90°"
          @click="rotateClockwise"
        >
          ↻ 90°
        </button>
        <button
          v-if="cachedBinaryUrl"
          type="button"
          class="px-2.5 py-1 rounded bg-blue-700 hover:bg-blue-600 text-white cursor-pointer border-0 ml-1"
          @click="openOriginal"
        >
          原件
        </button>
      </div>
    </div>

    <!-- Fallback / OCR Visual Review Banner -->
    <div
      v-if="provenanceBanner"
      class="px-4 py-2 text-xs flex items-center gap-2 border-b"
      :class="
        provenanceBanner.type === 'warning'
          ? 'bg-amber-950/80 text-amber-200 border-amber-800/60'
          : 'bg-blue-950/80 text-blue-200 border-blue-800/60'
      "
    >
      <span class="font-semibold">!</span>
      <span>{{ provenanceBanner.message }}</span>
    </div>

    <!-- Scrollable PDF Canvas + Coordinate Overlay Layer -->
    <div class="flex-1 overflow-auto p-6 flex justify-center items-start bg-slate-900">
      <div v-if="loading" class="text-slate-400 text-sm py-20">Loading PDF via same-origin worker...</div>
      <div v-else-if="loadError" class="text-rose-300 text-sm py-12 px-6 bg-rose-950/40 rounded-lg border border-rose-800/50">
        {{ loadError }}
      </div>
      <div v-else-if="!documentId" class="text-slate-400 text-sm py-20 text-center max-w-xs">
        从左侧检索命中或文档列表中选择一份 PDF，即可在此查看原件并高亮精确证据坐标。
      </div>
      <div
        v-else
        class="relative shadow-2xl bg-white"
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
                ov.sourceType === 'ocr'
                  ? 'rgba(217, 119, 6, 0.24)'
                  : ov.sourceType === 'table_cell'
                    ? 'rgba(5, 150, 105, 0.22)'
                    : 'rgba(29, 78, 216, 0.20)'
              "
              :stroke="
                ov.sourceType === 'ocr'
                  ? '#d97706'
                  : ov.sourceType === 'table_cell'
                    ? '#059669'
                    : '#1d4ed8'
              "
              stroke-width="2"
            />
            <rect
              v-else
              :x="ov.left"
              :y="ov.top"
              :width="ov.width"
              :height="ov.height"
              rx="3"
              :fill="
                ov.sourceType === 'ocr'
                  ? 'rgba(217, 119, 6, 0.24)'
                  : ov.sourceType === 'table_cell'
                    ? 'rgba(5, 150, 105, 0.22)'
                    : 'rgba(29, 78, 216, 0.20)'
              "
              :stroke="
                ov.sourceType === 'ocr'
                  ? '#d97706'
                  : ov.sourceType === 'table_cell'
                    ? '#059669'
                    : '#1d4ed8'
              "
              stroke-width="2"
            />
          </g>
        </svg>

        <!-- Highlight Pulse Anchor Ring -->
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
          }"
        >
          <span
            v-if="ov.sourceType === 'ocr' && ov.confidence !== null"
            class="absolute -top-5 left-0 px-1.5 py-0.5 rounded bg-amber-600 text-white text-[10px] font-medium whitespace-nowrap shadow"
          >
            OCR {{ Math.round(ov.confidence * 100) }}%
          </span>
        </div>
      </div>
    </div>
  </div>
</template>
