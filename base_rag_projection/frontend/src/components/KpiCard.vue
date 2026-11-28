<!-- KPI 卡片 -->
<script setup>
defineProps({
  label: { type: String, required: true },
  value: { type: [String, Number], required: true },
  suffix: { type: String, default: '' },
  foot: { type: String, default: '' },
  tone: { type: String, default: '' },      // ok | warn | danger | ''
  icon: { type: String, default: '' },
})
</script>

<template>
  <div class="kpi" :class="tone">
    <div class="kpi-label">
      <span v-if="icon">{{ icon }}</span><span>{{ label }}</span>
    </div>
    <div class="kpi-value">
      {{ value }}<small v-if="suffix">{{ suffix }}</small>
    </div>
    <div v-if="foot" class="kpi-foot">{{ foot }}</div>
  </div>
</template>
