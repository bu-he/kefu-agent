<!-- 趋势图（纯 SVG，不引图表库）
     为什么手写而不是引 ECharts：
       这里只需要"柱 + 线 + 日期轴"，ECharts 打包后 1MB+，
       为了一个趋势图把首屏体积翻几倍不值当。
     props.points: [{ date, requests, escalated, escalation_rate }] -->
<script setup>
import { computed } from 'vue'

const props = defineProps({
  points: { type: Array, default: () => [] },
})

const W = 640
const H = 190
const PAD = { l: 34, r: 12, t: 12, b: 26 }

const innerW = computed(() => W - PAD.l - PAD.r)
const innerH = computed(() => H - PAD.t - PAD.b)

const maxRequests = computed(() =>
  Math.max(1, ...props.points.map((p) => p.requests || 0))
)

const barW = computed(() => {
  const n = props.points.length || 1
  return Math.max(4, Math.min(28, (innerW.value / n) * 0.5))
})

const bars = computed(() =>
  props.points.map((p, i) => {
    const n = props.points.length || 1
    const step = innerW.value / n
    const cx = PAD.l + step * (i + 0.5)
    const h = ((p.requests || 0) / maxRequests.value) * innerH.value
    return {
      x: cx - barW.value / 2,
      y: PAD.t + innerH.value - h,
      w: barW.value,
      h: Math.max(h, 1),
      label: String(p.date || '').slice(5),
      cx,
      requests: p.requests,
      escalated: p.escalated,
    }
  })
)

const linePoints = computed(() =>
  bars.value
    .map((b) => {
      const rate = b.requests ? b.escalated / b.requests : 0
      const y = PAD.t + innerH.value - rate * innerH.value
      return `${b.cx.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
)

// 只显示部分日期，避免标签重叠
const labelStep = computed(() => Math.ceil((props.points.length || 1) / 7))
</script>

<template>
  <div class="chart-wrap">
    <div class="chart-legend">
      <span><i class="legend-dot" style="background: #c7d7f7"></i>请求数</span>
      <span><i class="legend-dot" style="background: #f79009"></i>转人工率</span>
      <span class="faint">（窗口内共 {{ points.length }} 天）</span>
    </div>

    <svg :viewBox="`0 0 ${W} ${H}`" width="100%" :height="H" role="img">
      <!-- 网格线 -->
      <g stroke="#eef1f5" stroke-width="1">
        <line v-for="i in 4" :key="i"
              :x1="PAD.l" :x2="W - PAD.r"
              :y1="PAD.t + (innerH / 4) * i"
              :y2="PAD.t + (innerH / 4) * i" />
      </g>

      <!-- 左侧刻度（请求数） -->
      <g fill="#98a2b3" font-size="10" text-anchor="end">
        <text :x="PAD.l - 6" :y="PAD.t + 4">{{ maxRequests }}</text>
        <text :x="PAD.l - 6" :y="PAD.t + innerH + 4">0</text>
      </g>

      <!-- 柱子：请求数 -->
      <g>
        <rect v-for="(b, i) in bars" :key="i"
              :x="b.x" :y="b.y" :width="b.w" :height="b.h"
              rx="3" fill="#c7d7f7" />
      </g>

      <!-- 折线：转人工率 -->
      <polyline
        v-if="points.length > 1"
        :points="linePoints"
        fill="none" stroke="#f79009" stroke-width="2"
        stroke-linejoin="round" stroke-linecap="round"
      />
      <g v-if="points.length > 1">
        <circle v-for="(p, i) in points" :key="i"
                :cx="bars[i]?.cx" :cy="PAD.t + innerH - (p.requests ? (p.escalated / p.requests) : 0) * innerH"
                r="2.5" fill="#f79009" />
      </g>

      <!-- 日期 -->
      <g fill="#98a2b3" font-size="10" text-anchor="middle">
        <template v-for="(b, i) in bars" :key="i">
          <text v-if="i % labelStep === 0" :x="b.cx" :y="H - 8">{{ b.label }}</text>
        </template>
      </g>
    </svg>

    <div v-if="!points.length" class="empty" style="padding: 20px">暂无趋势数据</div>
  </div>
</template>
