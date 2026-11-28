// store.js —— 极简全局状态
//
// 为什么不引 Pinia：这里只有"当前用户 + toast"两件事是全局的，
// 引入一整套状态管理库属于过度设计。需要更多全局状态时再换。

import { reactive } from 'vue'

export const store = reactive({
  user: null,          // { user_id, username, role }
  toasts: [],          // [{ id, text, type }]
})

let toastSeq = 1

export function toast(text, type = 'info', ttl = 3200) {
  const id = toastSeq++
  store.toasts.push({ id, text, type })
  setTimeout(() => {
    const idx = store.toasts.findIndex((t) => t.id === id)
    if (idx >= 0) store.toasts.splice(idx, 1)
  }, ttl)
}

export function isSeater(user = store.user) {
  return user?.role === 'seater' || user?.role === 'admin'
}

// 运营域：看数据、维护知识库，不接客、不碰工单
export function isOperator(user = store.user) {
  return user?.role === 'operator' || user?.role === 'admin'
}

// 角色中文名（界面上直接显示）
export function roleLabel(role) {
  return { user: '用户', seater: '坐席', operator: '运营', admin: '管理员' }[role] || '用户'
}
