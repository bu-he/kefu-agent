<!-- 引用溯源：这条回答依据了哪几份资料
     客服场景里这不是装饰 —— 用户问"你依据哪条政策"，答不出来就不可信 -->
<script setup>
import { ref } from 'vue'

defineProps({
  sources: { type: Array, default: () => [] },   // [{ index, source, score, snippet }]
})

const openIdx = ref(null)
function toggle(i) {
  openIdx.value = openIdx.value === i ? null : i
}
</script>

<template>
  <div v-if="sources.length" class="sources">
    <div class="sources-title">
      <span>📎</span>
      <span>参考来源 {{ sources.length }} 条（点击查看原文片段）</span>
    </div>
    <div class="source-chips">
      <button
        v-for="(s, i) in sources"
        :key="i"
        class="source-chip"
        @click="toggle(i)"
      >
        <span>[{{ s.index }}] {{ s.source }}</span>
        <span v-if="s.score !== null && s.score !== undefined" class="score">
          {{ Number(s.score).toFixed(2) }}
        </span>
      </button>
    </div>
    <div v-if="openIdx !== null" class="source-detail">
      <div class="mono faint" style="margin-bottom: 4px">
        [{{ sources[openIdx].index }}] {{ sources[openIdx].source }}
      </div>
      {{ sources[openIdx].snippet }}
    </div>
  </div>
</template>
