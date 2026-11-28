<!-- App.vue —— 应用外壳：顶栏 + 路由出口 + 全局提示 -->
<script setup>
import { computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api, getUser, getToken, clearAuth, setAuth } from './api'
import { store, isSeater, isOperator, roleLabel } from './store'

const route = useRoute()
const router = useRouter()

const showShell = computed(() => route.name !== 'login')
const initial = computed(() => (store.user?.username || '?').slice(0, 1).toUpperCase())

const navItems = computed(() => {
  // 智能客服、我的订单都是 C 端入口，内部角色（坐席 / 运营 / 管理员）不显示。
  // 原因：坐席在问答页点「审批通过」会真的建单，容易把测试数据混进业务。
  const isCustomer = !isSeater() && !isOperator()
  const items = []
  if (isCustomer) {
    items.push({ name: 'chat', label: '智能客服', icon: '💬' })
    items.push({ name: 'orders', label: '我的订单', icon: '📦' })
  }
  // 坐席只做客服：工作台
  if (isSeater()) {
    items.push({ name: 'console', label: '坐席工作台', icon: '🗂️' })
  }
  // 运营只看数据、维护知识库；管理员两边都有
  if (isOperator()) {
    items.push({ name: 'ops', label: '运营看板', icon: '📊' })
  }
  return items
})

function logout() {
  clearAuth()
  store.user = null
  router.replace({ name: 'login' })
}

onMounted(async () => {
  if (!getToken()) return
  // 刷新页面后只有 token，没有用户信息；用 /auth/me 换回来（含角色）
  store.user = getUser()
  try {
    const me = await api.me()
    store.user = me
    setAuth(null, me)
  } catch (e) {
    // 401 会由全局处理器跳登录页；其他错误保留缓存即可
  }
})
</script>

<template>
  <div class="shell">
    <header v-if="showShell" class="appbar">
      <div class="brand">
        <div class="brand-logo">🤖</div>
        <div>
          <div class="brand-name">智服 · 智能客服</div>
          <div class="brand-sub">RAG + LangGraph Agent</div>
        </div>
      </div>

      <nav class="nav">
        <router-link
          v-for="item in navItems"
          :key="item.name"
          :to="{ name: item.name }"
          class="nav-item"
          :class="{ active: route.name === item.name }"
        >
          <span>{{ item.icon }}</span><span class="label">{{ item.label }}</span>
        </router-link>
      </nav>

      <div class="appbar-right">
        <div v-if="store.user" class="user-chip">
          <div class="avatar">{{ initial }}</div>
          <div>
            <div class="user-name">{{ store.user.username }}</div>
          </div>
          <span class="badge" :class="isSeater() || isOperator() ? 'badge-brand' : ''">
            {{ roleLabel(store.user.role) }}
          </span>
        </div>
        <button class="btn btn-sm" @click="logout">退出</button>
      </div>
    </header>

    <router-view />

    <div class="toasts">
      <div v-for="t in store.toasts" :key="t.id" class="toast" :class="t.type">
        {{ t.text }}
      </div>
    </div>
  </div>
</template>
