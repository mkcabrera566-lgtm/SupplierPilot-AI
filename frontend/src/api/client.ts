/**
 * Typed HTTP client with memory-only Access JWT, CSRF token management,
 * and single-flight 401 refresh (ADR-010, ADR-011).
 */
import type { components } from './schema'

export type Principal = components['schemas']['PrincipalResponse']
export type AuthTokenResponse = components['schemas']['AuthTokenResponse']
export type SupplierItem = components['schemas']['SupplierItem']
export type AuditProjectItem = components['schemas']['AuditProjectItem']
export type AuditProjectDetail = components['schemas']['AuditProjectDetail']
export type DocumentItem = components['schemas']['DocumentItem']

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
