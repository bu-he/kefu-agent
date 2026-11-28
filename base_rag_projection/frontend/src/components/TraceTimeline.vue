<!-- 执行轨迹：把 Agent 的每一步（意图/检索/自检/重试/转人工）展示出来
     这是"过程可见"的落点 —— 用户能看见系统在干活，而不是对着转圈等 -->
<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  items: { type: Array, default: () => [] },   // [{ icon, text, cls }]
  running: { type: Boolean, default: false },
  defaultOpen: { type: Boolean, default: true },
})

const open = ref(props.defaultOpen)

// 新的一轮开始时自动展开（用户想看到过程），结束后保持用户的折叠选择
watch(() => props.running, (val) => {
  if (val) open.value = true
})

const countText = computed(() => `${props.items.length} 个步骤`)
</script>

<template>
  <div v-if="items.length" class="trace">
    <div class="trace-head" @click="open = !open">
      <span>🧭</span>
      <span>执行轨迹</span>
      <span class="badge" style="height: 20px">{{ countText }}</span>
      <span v-if="running" class="badge badge-warn" style="height: 20px">进行中</span>
      <span class="chev" :class="{ open }">▶</span>
    </div>
    <div v-show="open" class="trace-list">
      <div
        v-for="(item, idx) in items"
        :key="idx"
        class="trace-item"
        :class="item.cls"
      >
        <span class="ico">{{ item.icon }}</span>
        <span>{{ item.text }}</span>
      </div>
    </div>
  </div>
</template>
