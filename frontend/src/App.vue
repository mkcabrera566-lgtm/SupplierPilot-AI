<script setup lang="ts">
import { onMounted, ref } from 'vue'

const status = ref('Loading configuration?')
onMounted(async () => {
  try {
    const response = await fetch('/runtime-config.json', { cache: 'no-store' })
    if (!response.ok) throw new Error('Configuration unavailable')
    const config: { apiBaseUrl: string } = await response.json()
    status.value = 'API: ' + config.apiBaseUrl
  } catch {
    status.value = 'Configuration unavailable'
  }
})
</script>
<template><main><h1>SupplierPilot AI</h1><p>Local development bootstrap</p><p>{{ status }}</p></main></template>
<style>body { font-family: system-ui, sans-serif; margin: 3rem; color: #20304a; }</style>
