<!-- 人工审批卡片（Human-in-the-loop）
     图挂在 approval_gate 时弹出。注意此时工单**还没落库** ——
     点"通过"才会调 /agent/resume 让图继续执行并真正建单。 -->
<script setup>
import { ref } from 'vue'

const props = defineProps({
  payload: { type: Object, default: () => ({}) },
  // pending | approved | rejected | failed
  // failed = 点了按钮但服务端恢复失败（挂起状态已丢失），需要提示用户重新提交
  status: { type: String, default: 'pending' },
  canAct: { type: Boolean, default: true },
  error: { type: String, default: '' },
})

const emit = defineEmits(['decide'])
const comment = ref('')
const submitting = ref(false)

function decide(approved) {
  if (submitting.value) return
  submitting.value = true
  emit('decide', { approved, comment: comment.value.trim() })
}
</script>

<template>
  <div class="approval">
    <div class="approval-title">
      <span>⚠️</span><span>需要人工审批</span>
    </div>
    <div class="approval-meta">
      类型：{{ payload.category || '—' }}
      ｜审批单 #{{ payload.approval_id ?? '—' }}
    </div>

    <div v-if="payload.description" class="approval-desc">{{ payload.description }}</div>

    <template v-if="status === 'pending' && canAct">
      <input v-model="comment" class="input" placeholder="审批意见（可选）" style="margin-bottom: 10px" />
      <div class="approval-actions">
        <button class="btn btn-ok" :disabled="submitting" @click="decide(true)">通过并创建工单</button>
        <button class="btn btn-danger" :disabled="submitting" @click="decide(false)">拒绝</button>
      </div>
    </template>

    <div v-else class="approval-done">
      <span v-if="status === 'failed'">
        ❌ 恢复执行失败：{{ error || '挂起状态已丢失，请让用户重新提交一次请求' }}
      </span>
      <span v-else-if="status === 'approved'">✅ 已通过，工单已创建</span>
      <span v-else-if="status === 'rejected'">🚫 已拒绝，未创建工单</span>
      <!-- 普通用户视角：不要显示"需要坐席权限"这种内部术语，听起来像系统出错了 -->
      <span v-else-if="!canAct">⏳ 已转人工审核，坐席会尽快处理，请稍候</span>
      <span v-else>⏳ 等待处理</span>
    </div>
  </div>
</template>
