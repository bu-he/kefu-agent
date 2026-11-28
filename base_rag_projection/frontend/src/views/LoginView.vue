<!-- 登录 / 注册 -->
<script setup>
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api, setAuth } from '../api'
import { store, toast } from '../store'

const route = useRoute()
const router = useRouter()

const mode = ref('login')          // login | register
const username = ref('')
const password = ref('')
const loading = ref(false)
const error = ref('')

const title = computed(() => (mode.value === 'login' ? '欢迎回来' : '创建账号'))
const tip = computed(() =>
  mode.value === 'login' ? '登录后开始咨询，或切换为坐席视角' : '注册即成为普通用户（坐席账号由管理员分配）'
)

function switchMode(next) {
  mode.value = next
  error.value = ''
}

async function submit() {
  error.value = ''
  const name = username.value.trim()
  const pwd = password.value

  if (!name || !pwd) {
    error.value = '请输入用户名和密码'
    return
  }
  if (mode.value === 'register' && (pwd.length < 6 || pwd.length > 64)) {
    error.value = '密码长度需在 6~64 位之间'
    return
  }

  loading.value = true
  try {
    if (mode.value === 'register') {
      await api.register(name, pwd)
      toast('注册成功，正在登录…', 'ok')
    }
    const token = await api.login(name, pwd)
    setAuth(token.access_token, null)
    const me = await api.me()
    setAuth(null, me)
    store.user = me

    // 内部角色没有 C 端问答入口，默认页按角色取，避免落到隐藏的 /chat
    const fallback = me.role === 'operator' ? '/ops'
      : (me.role === 'seater' || me.role === 'admin') ? '/console'
      : '/chat'
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : fallback
    router.replace(redirect)
  } catch (e) {
    error.value = e?.message || '操作失败，请重试'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="auth">
    <!-- 左侧品牌区 -->
    <section class="auth-hero">
      <h1>把售后服务<br />交给会思考的 Agent</h1>
      <p class="lead">
        检索增强问答 · 多轮指代理解 · 高风险操作人工审批 · 未解决问题自动聚类成知识库补漏清单。
      </p>

      <div class="auth-features">
        <div class="auth-feature">
          <div class="ico">🔍</div>
          <div>
            <b>混合检索 + 重排</b>
            <span>向量与关键词双路召回，阈值拒答，答不了就诚实转人工</span>
          </div>
        </div>
        <div class="auth-feature">
          <div class="ico">🛡️</div>
          <div>
            <b>Human-in-the-loop</b>
            <span>投诉/退款先挂起，坐席审批通过才真正建单</span>
          </div>
        </div>
        <div class="auth-feature">
          <div class="ico">📊</div>
          <div>
            <b>运营闭环</b>
            <span>未解决问题自动聚类，输出 Top 榜单与补漏清单</span>
          </div>
        </div>
      </div>
    </section>

    <!-- 右侧表单 -->
    <section class="auth-side">
      <div class="auth-card">
        <h2>{{ title }}</h2>
        <p class="tip">{{ tip }}</p>

        <div class="tabs">
          <button :class="{ active: mode === 'login' }" @click="switchMode('login')">登录</button>
          <button :class="{ active: mode === 'register' }" @click="switchMode('register')">注册</button>
        </div>

        <form @submit.prevent="submit">
          <div class="field">
            <label>用户名</label>
            <input v-model="username" class="input" autocomplete="username" placeholder="请输入用户名" />
          </div>
          <div class="field">
            <label>密码</label>
            <input
              v-model="password"
              class="input"
              type="password"
              :autocomplete="mode === 'login' ? 'current-password' : 'new-password'"
              placeholder="请输入密码"
            />
          </div>

          <div v-if="error" class="form-error">{{ error }}</div>

          <button class="btn btn-primary btn-block" type="submit" :disabled="loading">
            {{ loading ? '处理中…' : mode === 'login' ? '登录' : '注册并登录' }}
          </button>
        </form>

        <div class="demo-hint">
          演示账号：<code>seat01</code> / <code>seat123456</code>（坐席，负责审批与人工会话）<br />
          运营账号 <code>operator01</code> / <code>seat123456</code>（看板与知识库维护）；<code>admin01</code> 为管理员。
        </div>
      </div>
    </section>
  </div>
</template>
