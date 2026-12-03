import { defineStore } from 'pinia'
import { ref } from 'vue'
import {
  apiFetch,
  bootstrapCsrf,
  refreshAccessToken,
  setSessionTokens,
  type AuthTokenResponse,
  type Principal,
} from '../api/client'

export interface RuntimeConfig {
  brand_name: string
  deploy_mode_hint: string
  sso_enabled: boolean
  supported_locales: string[]
  max_upload_mb: number
}

export const useAuthStore = defineStore('auth', () => {
  const principal = ref<Principal | null>(null)
  const initialized = ref(false)
  const runtimeConfig = ref<RuntimeConfig>({
    brand_name: 'SupplierPilot AI',
    deploy_mode_hint: 'local',
    sso_enabled: false,
    supported_locales: ['zh-CN', 'en-US'],
    max_upload_mb: 50,
  })

  async function loadRuntimeConfig() {
    try {
      const resp = await fetch('/runtime-config.json', { cache: 'no-store' })
      if (resp.ok) {
        runtimeConfig.value = { ...runtimeConfig.value, ...(await resp.json()) }
      }
    } catch {
      // Fallback to defaults if static config is unavailable in dev
    }
  }

  async function hydrateSession() {
    if (initialized.value) return
    await loadRuntimeConfig()
    const restored = await refreshAccessToken()
    if (restored) {
      try {
        principal.value = await apiFetch<Principal>('/api/v1/auth/me')
      } catch {
        principal.value = null
      }
    }
    initialized.value = true
  }

  async function login(email: string, password: string) {
    const csrf = await bootstrapCsrf()
    const data = await apiFetch<AuthTokenResponse>(
      '/api/v1/auth/login',
      {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrf,
        },
        body: JSON.stringify({ email, password }),
      },
      false,
    )
    setSessionTokens(data.access_token, data.csrf_token)
    principal.value = data.principal
  }

  async function logout() {
    try {
      await apiFetch<void>('/api/v1/auth/logout', { method: 'POST' }, false)
    } catch {
      // Ignore network errors during local sign-out
    } finally {
      setSessionTokens(null, null)
      principal.value = null
    }
  }

  return { principal, initialized, runtimeConfig, hydrateSession, login, logout }
})
