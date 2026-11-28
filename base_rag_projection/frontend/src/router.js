import { createRouter, createWebHashHistory } from 'vue-router'

import { getToken, getUser } from './api'
import { store, toast } from './store'

// 各角色的首页：内部角色不展示 C 端问答页，所以不能统一跳 /chat
function homeFor(role) {
  if (role === 'operator') return { name: 'ops' }
  if (role === 'seater' || role === 'admin') return { name: 'console' }
  return { name: 'chat' }
}

const routes = [
  { path: '/login', name: 'login', component: () => import('./views/LoginView.vue'), meta: { public: true } },
  { path: '/', redirect: () => homeFor((store.user || getUser())?.role) },
  { path: '/chat', name: 'chat', component: () => import('./views/ChatView.vue'), meta: { title: '智能客服' } },
  {
    path: '/orders',
    name: 'orders',
    component: () => import('./views/OrdersView.vue'),
    meta: { title: '我的订单', roles: ['user', 'admin'] },
  },
  {
    path: '/console',
    name: 'console',
    component: () => import('./views/ConsoleView.vue'),
    meta: { title: '坐席工作台', roles: ['seater', 'admin'] },
  },
  {
    path: '/ops',
    name: 'ops',
    component: () => import('./views/OpsView.vue'),
    meta: { title: '运营看板', roles: ['operator', 'admin'] },
  },
  { path: '/:pathMatch(.*)*', redirect: () => homeFor((store.user || getUser())?.role) },
]

const router = createRouter({
  // 用 hash 路由：生产环境由 FastAPI 直接托管静态文件，
  // 不需要在服务器上配"未知路径回退 index.html"的规则，部署少一个坑。
  history: createWebHashHistory(),
  routes,
})

router.beforeEach((to) => {
  const token = getToken()

  if (!to.meta.public && !token) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }

  if (to.meta.roles?.length) {
    const cached = store.user || getUser()
    if (!cached) return { name: 'login' }
    // 按 meta.roles 判断，而不是写死 isSeater ——
    // 否则新增角色时守卫会和顶部菜单不一致
    if (!to.meta.roles.includes(cached.role)) {
      toast('该页面需要相应权限', 'warn')
      return homeFor(cached.role)
    }
  }

  return true
})

export default router
