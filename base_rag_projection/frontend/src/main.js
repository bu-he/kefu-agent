import { createApp } from 'vue'

import App from './App.vue'
import router from './router'
import { setUnauthorizedHandler, clearAuth } from './api'
import { store, toast } from './store'
import './styles/main.css'

const app = createApp(App)

// 401 的唯一处理点：清登录态 + 回登录页。
// 用 replace 而不是 push，避免用户按后退又回到需要登录的页面。
setUnauthorizedHandler(() => {
  clearAuth()
  store.user = null
  if (router.currentRoute.value.name !== 'login') {
    toast('登录已过期，请重新登录', 'warn')
    router.replace({ name: 'login' })
  }
})

app.use(router)
app.mount('#app')
