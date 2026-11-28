// api.js —— 与后端交互的唯一出口
//
// 三个设计决定：
//   1. 所有请求走相对路径（/auth/...）。开发时由 Vite 代理到 8000，
//      生产时由 FastAPI 同源托管 —— 一份代码两种环境，不用改配置。
//   2. 401 统一清登录态并跳登录页；403 只提示"无权限"、不踢人。
//      两者混在一起是新手最常犯的错：无权限把用户踢出去，体验极差。
//   3. SSE 用 fetch + ReadableStream 自己解析，不用 EventSource ——
//      因为 EventSource 不支持自定义请求头（带不了 JWT），也不支持 POST。

const TOKEN_KEY = 'cs_token'
const USER_KEY = 'cs_user'

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || ''
}

export function getUser() {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || 'null')
  } catch {
    return null
  }
}

export function setAuth(token, user) {
  if (token) localStorage.setItem(TOKEN_KEY, token)
  if (user) localStorage.setItem(USER_KEY, JSON.stringify(user))
}

export function clearAuth() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export class ApiError extends Error {
  constructor(message, status, body) {
    super(message)
    this.status = status
    this.body = body
  }
}

let onUnauthorized = null
/** 由 main.js 注册：401 时跳登录页 */
export function setUnauthorizedHandler(fn) {
  onUnauthorized = fn
}

async function request(path, { method = 'GET', body, auth = true, form = false } = {}) {
  const headers = {}
  if (auth) {
    const token = getToken()
    if (!token) {
      onUnauthorized?.()
      throw new ApiError('未登录', 401)
    }
    headers['Authorization'] = `Bearer ${token}`
  }

  let payload
  if (body !== undefined) {
    if (form) {
      headers['Content-Type'] = 'application/x-www-form-urlencoded'
      payload = new URLSearchParams(body).toString()
    } else {
      headers['Content-Type'] = 'application/json'
      payload = JSON.stringify(body)
    }
  }

  const res = await fetch(path, { method, headers, body: payload })

  if (res.status === 401) {
    clearAuth()
    onUnauthorized?.()
    throw new ApiError('登录已过期，请重新登录', 401)
  }

  let data = null
  const text = await res.text()
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = { raw: text }
    }
  }

  if (!res.ok) {
    const detail = data?.detail
    const message = typeof detail === 'string'
      ? detail
      : detail ? JSON.stringify(detail) : `请求失败（HTTP ${res.status}）`
    throw new ApiError(message, res.status, data)
  }

  return data
}

// ── 具体接口 ──────────────────────────────────────────────

export const api = {
  // 认证
  register: (username, password) =>
    request('/auth/register', { method: 'POST', auth: false, body: { username, password } }),
  login: (username, password) =>
    request('/auth/login', { method: 'POST', auth: false, form: true, body: { username, password } }),
  me: () => request('/auth/me'),

  // 会话与消息
  sessions: () => request('/session/list'),
  createSession: () => request('/session/create', { method: 'POST' }),
  renameSession: (id, title) =>
    request(`/session/${id}`, { method: 'PATCH', body: { title } }),
  deleteSession: (id) => request(`/session/${id}`, { method: 'DELETE' }),
  messages: (sessionId) => request(`/message/${sessionId}`),

  // 工单与审批
  tickets: () => request('/ticket/list'),
  ticketDetail: (ticketId) => request(`/ticket/detail/${ticketId}`),
  approvals: () => request('/ticket/approvals'),
  approvalHistory: (limit = 10) => request(`/ticket/approvals/history?limit=${limit}`),
  allTickets: (status) => request(`/seater/tickets${status ? `?status=${status}` : ''}`),

  // 订单（按当前登录用户隔离，后端只返回本人的订单）
  orders: () => request('/order/get_orders'),
  // 演示下单：给当前用户随机生成一笔订单，仅用于本地体验
  mockOrder: () => request('/order/mock_order', { method: 'POST' }),

  // 反馈
  feedback: (payload) => request('/feedback', { method: 'POST', body: payload }),

  // ── 人工接管 ────────────────────────────────────────────
  // 用户侧
  handoffState: (sessionId) => request(`/handoff/state/${sessionId}`),
  // "我有没有会话正在等人工"——用于全局提示条（用户可能正开着别的会话）
  handoffMyActive: () => request('/handoff/my-active'),
  handoffUserMessage: (sessionId, content) =>
    request('/handoff/user-message', { method: 'POST', body: { session_id: sessionId, content } }),

  // 坐席侧
  handoffQueue: () => request('/handoff/queue'),
  handoffMine: () => request('/handoff/mine'),
  handoffClaim: (sessionId) => request(`/handoff/claim/${sessionId}`, { method: 'POST' }),
  handoffConversation: (sessionId) => request(`/handoff/conversation/${sessionId}`),
  handoffReply: (sessionId, content) =>
    request(`/handoff/reply/${sessionId}`, { method: 'POST', body: { content } }),
  handoffClose: (sessionId) => request(`/handoff/close/${sessionId}`, { method: 'POST' }),

  // 运营看板（仅运营/管理员）
  overview: (days = 7) => request(`/ops/analytics/overview?days=${days}`),
  trend: (days = 7) => request(`/ops/analytics/trend?days=${days}`),
  topUnresolved: (days = 7, top = 5) =>
    request(`/ops/analytics/top-unresolved?days=${days}&top=${top}`),
  kbGaps: (days = 7, top = 10) =>
    request(`/ops/analytics/kb-gaps?days=${days}&top=${top}`),
  keywords: (days = 7, top = 8) =>
    request(`/ops/analytics/keywords?days=${days}&top=${top}`),
  traces: (limit = 30) => request(`/ops/traces?limit=${limit}`),

  // 知识库（内部：仅运营/管理员）
  ingest: () => request('/ops/document/ingest', { method: 'POST' }),
  kbFiles: () => request('/ops/document/get_file_list'),
  upload: (file) => {
    const fd = new FormData()
    fd.append('file', file)
    const token = getToken()
    return fetch('/ops/document/upload', {
      method: 'POST',
      headers: { Authorization: `Bearer ${token}` },
      body: fd,
    }).then(async (res) => {
      if (!res.ok) throw new ApiError('上传失败', res.status)
      return res.json()
    })
  },

  // 健康检查（公开）
  // 返回 { ok, status, detail } 而不是布尔：预热失败时要能拿到原因，
  // 否则前端只会一直显示"模型加载中"，用户永远等不到结果也看不到问题。
  ready: async () => {
    try {
      const res = await fetch('/ready')
      let data = {}
      try {
        data = await res.json()
      } catch { /* 非 JSON，忽略 */ }
      return {
        ok: res.ok,
        status: data.status || (res.ok ? 'ok' : 'loading'),
        detail: data.detail || '',
      }
    } catch {
      return { ok: false, status: 'offline', detail: '无法连接后端' }
    }
  },
}

// ── SSE ───────────────────────────────────────────────────

async function consumeSSE(res, onEvent) {
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const data = await res.json()
      if (data.detail) detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail)
    } catch { /* 忽略 */ }
    throw new ApiError(detail, res.status)
  }

  const reader = res.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })

    const parts = buffer.split('\n\n')
    buffer = parts.pop() || ''

    for (const part of parts) {
      const line = part.trim()
      if (!line.startsWith('data:')) continue
      const payload = line.slice(5).trim()
      if (payload === '[DONE]') continue
      try {
        onEvent(JSON.parse(payload))
      } catch { /* 半条消息，忽略 */ }
    }
  }
}

/** 取一张带鉴权的图片，转成 blob URL 给 <img> 用
 *
 * 为什么不直接把 /message/image/{id} 塞进 <img src>：
 *   浏览器的图片标签不会带 Authorization 头，接口会 401。
 *   也别把 token 拼进 URL（?token=xxx）——URL 会进日志、截图、Referer，等于泄露凭证。
 *   所以：带 token fetch → blob → objectURL。
 */
export async function fetchImageObjectUrl(url) {
  const token = getToken()
  const res = await fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
  if (!res.ok) throw new ApiError('图片加载失败', res.status)
  return URL.createObjectURL(await res.blob())
}

/** 发起一轮对话，事件逐个回调
 *
 * image：可选的图片 data URL。跟问题一起提交，不单独走上传接口 ——
 * 客服场景里图片就是"这一轮提问的一部分"，额外搞一次上传会带来清理/越权问题。
 */
export async function streamAgent({ query, sessionId, onEvent, signal, image }) {
  const token = getToken()
  if (!token) {
    onUnauthorized?.()
    throw new ApiError('未登录', 401)
  }
  const res = await fetch('/agent/stream', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({
      query: query || '',
      session_id: sessionId ?? null,
      image: image || null,
    }),
    signal,
  })
  if (res.status === 401) {
    clearAuth()
    onUnauthorized?.()
    throw new ApiError('登录已过期，请重新登录', 401)
  }
  await consumeSSE(res, onEvent)
}

/** 坐席审批后恢复图执行 */
export async function resumeAgent({ sessionId, approved, comment, onEvent }) {
  const token = getToken()
  const res = await fetch('/agent/resume', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ session_id: sessionId, approved, comment: comment || '' }),
  })
  if (res.status === 401) {
    clearAuth()
    onUnauthorized?.()
    throw new ApiError('登录已过期，请重新登录', 401)
  }
  await consumeSSE(res, onEvent)
}
