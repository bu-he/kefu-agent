import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 后端接口清单：开发时全部代理到 FastAPI，生产时由 FastAPI 同源托管，
// 所以前端代码里统一用相对路径（/auth/login、/agent/stream…），
// 既不用写死 host，也天然避开跨域问题。
const BACKEND = 'http://127.0.0.1:8000'
const API_PREFIXES = [
  '/auth', '/agent', '/session', '/message', '/ticket',
  '/admin', '/seater', '/feedback', '/handoff', '/order', '/ops', '/health', '/ready', '/api',
]

const proxy = {}
for (const p of API_PREFIXES) {
  proxy[p] = { target: BACKEND, changeOrigin: true }
}

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy,
  },
  build: {
    outDir: 'dist',
    // 打包产物体积不大，但保留 sourcemap 便于线上排障（可按需关掉）
    sourcemap: false,
  },
})
