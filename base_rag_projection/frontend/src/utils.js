// utils.js —— 小的格式化/渲染工具

export function escapeHtml(text) {
  return String(text ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

/**
 * 极简富文本：只支持 **加粗** 和 `代码`
 *
 * 为什么不引 markdown 库：
 *   模型输出里其实就这几种标记，引一个 30KB 的库只为解析 ** 不值得；
 *   而且第三方 markdown 渲染器默认允许原始 HTML，XSS 面更大。
 *   先整体转义、再替换少量固定标记，安全可控。
 */
export function renderRich(text) {
  let html = escapeHtml(text)
  html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  html = html.replace(/`([^`]+)`/g, '<code>$1</code>')
  return html
}

export function fmtPct(rate, digits = 1) {
  if (rate === null || rate === undefined) return '—'
  return `${(Number(rate) * 100).toFixed(digits)}%`
}

export function fmtNum(n) {
  if (n === null || n === undefined) return '—'
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}

export function fmtMs(ms) {
  if (!ms) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}

export function fmtTime(value) {
  if (!value) return ''
  const d = new Date(value)
  if (Number.isNaN(d.getTime())) return String(value).slice(5, 16)
  const pad = (n) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function clockTime() {
  const d = new Date()
  const pad = (n) => String(n).padStart(2, '0')
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** 把 ISO 时间切成 "10-22 15:03" */
export function shortDate(value) {
  if (!value) return ''
  const s = String(value)
  const d = new Date(s)
  if (Number.isNaN(d.getTime())) return s.slice(5, 16).replace('T', ' ')
  return fmtTime(d)
}
