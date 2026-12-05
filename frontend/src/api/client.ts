/**
 * Typed HTTP + SSE client with memory-only Access JWT, CSRF token management,
 * single-flight 401 refresh, and @microsoft/fetch-event-source streaming (ADR-010, ADR-011).
 */
import { fetchEventSource } from '@microsoft/fetch-event-source'
import type { components } from './schema'

export type Principal = components['schemas']['PrincipalResponse']
export type AuthTokenResponse = components['schemas']['AuthTokenResponse']
export type SupplierItem = components['schemas']['SupplierItem']
export type AuditProjectItem = components['schemas']['AuditProjectItem']
export type AuditProjectDetail = components['schemas']['AuditProjectDetail']
export type AuditTemplateItem = components['schemas']['AuditTemplateItem']
export type AskEvidenceResponse = components['schemas']['AskEvidenceResponse']
export type AskCitationItem = components['schemas']['AskCitationItem']
export type DocumentItem = components['schemas']['DocumentItem']
export type DocumentDetailResponse = components['schemas']['DocumentDetailResponse']
export type ParsedStructureResponse = components['schemas']['ParsedStructureResponse']
export type HybridSearchRequest = components['schemas']['HybridSearchRequest']
export type HybridSearchResponse = components['schemas']['HybridSearchResponse']
export type SearchHitItem = components['schemas']['SearchHitItem']
export type JobStatusResponse = components['schemas']['JobStatusResponse']
export type UploadDocumentResponse = components['schemas']['UploadDocumentResponse']
export type AuditRunSummary = components['schemas']['AuditRunSummary']
export type AuditRunDetailResponse = components['schemas']['AuditRunDetailResponse']
export type RunFindingItem = components['schemas']['RunFindingItem']
export type ApprovalQueueItem = components['schemas']['ApprovalQueueItem']
export type ApprovalDetailResponse = components['schemas']['ApprovalDetailResponse']
export type ApprovalDecisionResponse = components['schemas']['ApprovalDecisionResponse']
export type TenantBudgetResponse = components['schemas']['TenantBudgetResponse']
export type LlmUsageRow = components['schemas']['LlmUsageRow']
export type EgressPolicyResponse = components['schemas']['EgressPolicyResponse']
export type AuditEventItem = components['schemas']['AuditEventItem']
export type ApiKeyItem = components['schemas']['ApiKeyItem']
export type CreateApiKeyResponse = components['schemas']['CreateApiKeyResponse']
export type MemberItem = components['schemas']['MemberItem']
export type ReportItemResponse = components['schemas']['ReportItemResponse']
export type CapaActionItem = components['schemas']['CapaActionItem']
export type CapaDetailResponse = components['schemas']['CapaDetailResponse']
export type CapaSubmissionItem = components['schemas']['CapaSubmissionItem']

export interface ProblemDetails {
  type?: string
  title?: string
  status: number
  detail?: string
  code?: string
  request_id?: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly requestId?: string

  constructor(problem: ProblemDetails) {
    super(problem.detail || problem.title || `HTTP ${problem.status}`)
    this.status = problem.status
    this.code = problem.code || `HTTP_${problem.status}`
    this.requestId = problem.request_id
  }
}

let accessToken: string | null = null
let csrfToken: string | null = null
let inFlightRefresh: Promise<boolean> | null = null

export function setSessionTokens(token: string | null, csrf: string | null) {
  accessToken = token
  csrfToken = csrf
}

export function getAccessToken(): string | null {
  return accessToken
}

async function parseError(resp: Response): Promise<ApiError> {
  try {
    const body = (await resp.json()) as ProblemDetails
    return new ApiError({ ...body, status: resp.status })
  } catch {
    return new ApiError({ status: resp.status, detail: resp.statusText })
  }
}

export async function bootstrapCsrf(): Promise<string> {
  const resp = await fetch('/api/v1/auth/csrf-bootstrap', {
    method: 'GET',
    credentials: 'include',
  })
  if (!resp.ok) {
    throw await parseError(resp)
  }
  const data = (await resp.json()) as { csrf_token: string }
  csrfToken = data.csrf_token
  return csrfToken
}

export async function refreshAccessToken(): Promise<boolean> {
  if (inFlightRefresh) {
    return inFlightRefresh
  }
  inFlightRefresh = (async () => {
    try {
      if (!csrfToken) {
        await bootstrapCsrf()
      }
      const resp = await fetch('/api/v1/auth/refresh', {
        method: 'POST',
        credentials: 'include',
        headers: { 'X-CSRF-Token': csrfToken || '' },
      })
      if (!resp.ok) {
        setSessionTokens(null, null)
        return false
      }
      const data = (await resp.json()) as AuthTokenResponse
      setSessionTokens(data.access_token, data.csrf_token)
      return true
    } catch {
      setSessionTokens(null, null)
      return false
    } finally {
      inFlightRefresh = null
    }
  })()
  return inFlightRefresh
}

export async function apiFetch<T>(
  path: string,
  options: RequestInit = {},
  retryOn401 = true,
): Promise<T> {
  const headers = new Headers(options.headers || {})
  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`)
  }
  if (csrfToken && path.startsWith('/api/v1/auth/')) {
    headers.set('X-CSRF-Token', csrfToken)
  }
  const resp = await fetch(path, {
    ...options,
    headers,
    credentials: 'include',
  })
  if (resp.status === 401 && retryOn401 && !path.startsWith('/api/v1/auth/')) {
    const refreshed = await refreshAccessToken()
    if (refreshed) {
      return apiFetch<T>(path, options, false)
    }
  }
  if (!resp.ok) {
    throw await parseError(resp)
  }
  if (resp.status === 204) {
    return undefined as T
  }
  return (await resp.json()) as T
}

export async function apiFetchBinary(
  path: string,
  retryOn401 = true,
): Promise<{ data: ArrayBuffer; contentType: string }> {
  const headers = new Headers()
  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`)
  }
  const resp = await fetch(path, {
    method: 'GET',
    headers,
    credentials: 'include',
  })
  if (resp.status === 401 && retryOn401) {
    const refreshed = await refreshAccessToken()
    if (refreshed) {
      return apiFetchBinary(path, false)
    }
  }
  if (!resp.ok) {
    throw await parseError(resp)
  }
  return {
    data: await resp.arrayBuffer(),
    contentType: resp.headers.get('content-type') || 'application/octet-stream',
  }
}

export async function downloadAuthenticatedBlob(
  path: string,
  fallbackFilename: string,
): Promise<void> {
  const attempt = async () =>
    fetch(path, {
      method: 'GET',
      credentials: 'include',
      headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : {},
    })

  let resp = await attempt()
  if (resp.status === 401) {
    const refreshed = await refreshAccessToken()
    if (refreshed) {
      resp = await attempt()
    }
  }
  if (!resp.ok) {
    throw await parseError(resp)
  }

  const disp = resp.headers.get('content-disposition') || ''
  const match = disp.match(/filename="?([^"]+)"?/i)
  const filename = match?.[1] || fallbackFilename

  const blob = await resp.blob()
  const url = URL.createObjectURL(blob)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
}

export interface JobStreamEvent {
  event: string
  job_id: string
  status: string
  progress_pct: number
  stage: string
  version: number
  cancel_requested?: boolean
  error_code?: string | null
  error_detail?: string | null
}

/**
 * Subscribe to authenticated SSE job progress stream via @microsoft/fetch-event-source
 * (Bearer header, zero JWT in URL, subscribe-before-snapshot guaranteed by server).
 */
export function subscribeJobStream(
  jobId: string,
  onEvent: (ev: JobStreamEvent) => void,
  onError?: (err: unknown) => void,
): AbortController {
  const ctrl = new AbortController()
  const run = async () => {
    await fetchEventSource(`/api/v1/stream/jobs/${jobId}`, {
      method: 'GET',
      headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : {},
      credentials: 'include',
      signal: ctrl.signal,
      openWhenHidden: true,
      async onopen(resp) {
        if (resp.status === 401) {
          const ok = await refreshAccessToken()
          if (!ok) {
            throw new Error('Unauthorized SSE stream')
          }
          throw new Error('RETRY_AFTER_REFRESH')
        }
        if (!resp.ok) {
          throw new Error(`SSE open failed (${resp.status})`)
        }
      },
      onmessage(msg) {
        if (!msg.data) return
        try {
          const parsed = JSON.parse(msg.data) as Omit<JobStreamEvent, 'event'>
          onEvent({ event: msg.event || 'message', ...parsed })
          if (['completed', 'failed', 'cancelled'].includes(parsed.status)) {
            ctrl.abort()
          }
        } catch {
          // Ignore malformed keepalive frames
        }
      },
      onerror(err) {
        if (err instanceof Error && err.message === 'RETRY_AFTER_REFRESH') {
          return 500
        }
        onError?.(err)
        throw err
      },
    })
  }
  run().catch(() => {
    // AbortController cancellation is expected on terminal state or component unmount
  })
  return ctrl
}

export interface RunStreamEvent {
  event: string
  seq?: number
  run_id?: string
  status?: string
  node?: string
  item_code?: string
  business_verdict?: string
  citation_verification_status?: string
  progress_pct?: number
  reason?: string
  snapshot_seq?: number
}

/**
 * Subscribe to durable ordered audit run SSE stream (`/api/v1/stream/runs/{run_id}`)
 * with Last-Event-ID replay & resync_required handling (ADR-011).
 */
export function subscribeRunStream(
  runId: string,
  onEvent: (ev: RunStreamEvent) => void,
  onResyncRequired?: () => void,
  stopEvents: string[] = ['run_completed', 'approval_ready'],
): AbortController {
  const ctrl = new AbortController()
  let lastSeq = 0
  const run = async () => {
    await fetchEventSource(`/api/v1/stream/runs/${runId}`, {
      method: 'GET',
      headers: {
        ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
        ...(lastSeq > 0 ? { 'Last-Event-ID': String(lastSeq) } : {}),
      },
      credentials: 'include',
      signal: ctrl.signal,
      openWhenHidden: true,
      async onopen(resp) {
        if (resp.status === 401) {
          const ok = await refreshAccessToken()
          if (!ok) throw new Error('Unauthorized SSE')
          throw new Error('RETRY_AFTER_REFRESH')
        }
        if (!resp.ok) throw new Error(`Run SSE open failed (${resp.status})`)
      },
      onmessage(msg) {
        if (!msg.data) return
        try {
          const parsed = JSON.parse(msg.data) as Omit<RunStreamEvent, 'event'>
          if (msg.id && Number(msg.id) > lastSeq) {
            lastSeq = Number(msg.id)
          }
          if (msg.event === 'resync_required') {
            onResyncRequired?.()
            return
          }
          onEvent({ event: msg.event || 'message', ...parsed })
          if (stopEvents.includes(msg.event)) {
            ctrl.abort()
          }
        } catch {
          // Ignore keepalive frames
        }
      },
      onerror(err) {
        if (err instanceof Error && err.message === 'RETRY_AFTER_REFRESH') {
          return 500
        }
        throw err
      },
    })
  }
  run().catch(() => {
    // Expected on abort
  })
  return ctrl
}
