<script setup lang="ts">
import { Connection, DocumentChecked, Lock } from '@element-plus/icons-vue'
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import BrandMark from '../components/BrandMark.vue'
import { useAuthStore } from '../stores/auth'

const { t } = useI18n()
const router = useRouter()
const auth = useAuthStore()

const email = ref('')
const password = ref('')
const loading = ref(false)
const errorMessage = ref('')

const pillars = [
  { key: 'isolation', icon: Lock },
  { key: 'citations', icon: DocumentChecked },
  { key: 'egress', icon: Connection },
]

async function onSubmit() {
  errorMessage.value = ''
  loading.value = true
  try {
    await auth.login(email.value, password.value)
    await router.push({ name: 'dashboard' })
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : t('login.failed')
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <main class="sp-login">
    <aside class="sp-login-trust">
      <div class="sp-login-brand">
        <BrandMark />
        <span>{{ auth.runtimeConfig.brand_name }}</span>
      </div>

      <div class="sp-login-overview">
        <h2>{{ t('login.trustHeading') }}</h2>
        <p>{{ t('login.trustDescription') }}</p>
        <ul>
          <li v-for="pillar in pillars" :key="pillar.key">
            <span class="sp-login-trust-icon" aria-hidden="true">
              <el-icon :size="18"><component :is="pillar.icon" /></el-icon>
            </span>
            <div>
              <h3>{{ t(`login.pillars.${pillar.key}.title`) }}</h3>
              <p>{{ t(`login.pillars.${pillar.key}.description`) }}</p>
            </div>
          </li>
        </ul>
      </div>
    </aside>

    <section class="sp-login-form" aria-labelledby="login-heading">
      <div class="w-full max-w-[420px]">
        <div class="sp-login-brand sp-login-mobile-brand">
          <BrandMark />
          <span>{{ auth.runtimeConfig.brand_name }}</span>
        </div>
        <div class="sp-card sp-login-card">
          <div class="mb-6">
            <h1 id="login-heading">{{ t('login.heading') }}</h1>
            <p>{{ t('login.subheading') }}</p>
          </div>

          <el-alert v-if="errorMessage" :title="errorMessage" type="error" show-icon class="mb-4" />

          <el-form label-position="top" @submit.prevent="onSubmit">
            <el-form-item :label="t('login.email')">
              <el-input
                v-model="email"
                size="large"
                type="email"
                autocomplete="username"
                placeholder="name@company.com"
              />
            </el-form-item>
            <el-form-item :label="t('login.password')">
              <el-input
                v-model="password"
                size="large"
                type="password"
                show-password
                autocomplete="current-password"
                :placeholder="t('login.passwordPlaceholder')"
              />
            </el-form-item>
            <el-button
              type="primary"
              size="large"
              native-type="submit"
              :loading="loading"
              :disabled="!email.trim() || !password"
              class="w-full mt-2"
            >
              {{ t('login.submit') }}
            </el-button>
          </el-form>
        </div>
      </div>
    </section>
  </main>
</template>

<style scoped>
.sp-login {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  min-height: 100dvh;
}

.sp-login-trust {
  display: flex;
  flex-direction: column;
  gap: 48px;
  padding: clamp(32px, 4vw, 64px);
  background: radial-gradient(ellipse at 5% 0%, #1d3d72, transparent 66%), #101b32;
  color: #f8fafc;
}

.sp-login-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 16px;
  font-weight: 650;
  letter-spacing: -0.02em;
}

.sp-login-overview {
  width: min(100%, 490px);
  margin-block: auto;
}

.sp-login-overview h2 {
  margin: 0;
  font-size: clamp(30px, 3.25vw, 48px);
  font-weight: 680;
  letter-spacing: -0.04em;
  line-height: 1.18;
  text-wrap: balance;
}

.sp-login-overview p {
  margin: 8px 0 0;
  color: #cbd5e1;
}

.sp-login-overview ul {
  margin: 30px 0 0;
  padding: 0;
  list-style: none;
}

.sp-login-overview li {
  display: flex;
  align-items: flex-start;
  gap: 13px;
  padding: 15px 0;
  border-top: 1px solid rgb(203 213 225 / 0.2);
}

.sp-login-overview li h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
}

.sp-login-overview li p {
  margin-top: 2px;
  font-size: 13px;
}

.sp-login-trust-icon {
  display: grid;
  flex: none;
  place-items: center;
  width: 34px;
  height: 34px;
  border-radius: 8px;
  background: rgb(147 197 253 / 0.13);
  color: #bfdbfe;
}

.sp-login-form {
  display: grid;
  place-items: center;
  min-width: 0;
  padding: clamp(18px, 4vw, 60px);
}

.sp-login-card {
  padding: clamp(22px, 4vw, 36px);
  box-shadow: var(--sp-shadow-raised);
}

.sp-login-card h1 {
  margin: 0;
  font-size: clamp(22px, 2vw, 27px);
  font-weight: 680;
  letter-spacing: -0.03em;
  line-height: 1.25;
}

.sp-login-card p {
  margin: 6px 0 0;
  color: var(--sp-ink-muted);
  font-size: 13px;
}

.sp-login-mobile-brand { display: none; }

@media (max-width: 800px) {
  .sp-login { grid-template-columns: minmax(0, 1fr); }
  .sp-login-trust { display: none; }
  .sp-login-mobile-brand {
    display: flex;
    margin-bottom: 20px;
  }
}
</style>
