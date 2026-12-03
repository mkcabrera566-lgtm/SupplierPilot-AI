import { createI18n } from 'vue-i18n'

const messages = {
  'zh-CN': {
    app: {
      title: 'SupplierPilot AI',
      subtitle: '企业级供应商审计智能平台',
      logout: '退出登录',
      langSwitch: 'EN',
    },
    nav: {
      dashboard: '总览仪表盘',
      suppliers: '供应商档案',
      projects: '审计项目',
      documents: '证据文档库',
    },
    login: {
      heading: '登录企业审计工作台',
      email: '企业邮箱',
      password: '密码',
      submit: '登录',
      failed: '登录失败，请检查账号或密码',
    },
    common: {
      create: '新建',
      refresh: '刷新',
      upload: '上传文档',
      preview: '预览',
      cancel: '取消',
      confirm: '确定',
      status: '状态',
      actions: '操作',
    },
  },
  'en-US': {
    app: {
      title: 'SupplierPilot AI',
      subtitle: 'Enterprise Audit Intelligence Platform',
      logout: 'Sign Out',
      langSwitch: '中文',
    },
    nav: {
      dashboard: 'Dashboard',
      suppliers: 'Suppliers',
      projects: 'Audit Projects',
      documents: 'Evidence Library',
    },
    login: {
      heading: 'Sign in to Audit Workbench',
      email: 'Work Email',
      password: 'Password',
      submit: 'Sign In',
      failed: 'Sign-in failed. Check your credentials.',
    },
    common: {
      create: 'Create',
      refresh: 'Refresh',
      upload: 'Upload Document',
      preview: 'Preview',
      cancel: 'Cancel',
      confirm: 'Confirm',
      status: 'Status',
      actions: 'Actions',
    },
  },
}

export const i18n = createI18n({
  legacy: false,
  locale: 'zh-CN',
  fallbackLocale: 'en-US',
  messages,
})
