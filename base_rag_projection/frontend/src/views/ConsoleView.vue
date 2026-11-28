<!-- 坐席工作台：处理待审批工单 + 人工会话 + 全部工单（知识库维护在运营看板）
     权限：只有 seater/admin 能进（路由守卫 + 后端 403 双重保护） -->
<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

import { api, resumeAgent } from '../api'
import { toast } from '../store'
import { shortDate } from '../utils'

const tab = ref('approvals')      // approvals | handoff | tickets
const approvals = ref([])
const tickets = ref([])
const loading = ref(false)
const actingId = ref(null)
// 每条审批单一个独立的输入框内容（用 approval_id 做 key，避免互相串值）
const comments = ref({})

// ── 人工会话（坐席侧）────────────────────────────────────
// 队列 + 我的会话 + 当前打开的对话
const queue = ref([])
const mine = ref([])
const conv = ref(null)            // { session_id, mode, user_id, messages: [] }
const replyText = ref('')
const convBusy = ref(false)
let convTimer = null
let approvalTimer = null

const pendingCount = computed(() => approvals.value.length)
const STATUS_LABEL = { pending: '待处理', processing: '处理中', closed: '已关闭' }

async function loadApprovals() {
  loading.value = true
  try {
    const data = await api.approvals()
    approvals.value = data?.approvals || []
  } catch (e) {
    if (e.status !== 401) toast(e.message || '待审批加载失败', 'err')
  } finally {
    loading.value = false
  }
}

// 最近已处理的审批：批完的单会离开待审批队列（正确），
// 但坐席要能回看"我批了什么、建了哪张工单"，否则感觉像"批完就没了"。
const history = ref([])

async function loadApprovalHistory() {
  try {
    const data = await api.approvalHistory(10)
    history.value = data?.approvals || []
  } catch {
    history.value = []
  }
}

async function loadTickets() {
  loading.value = true
  try {
    const data = await api.allTickets()
    tickets.value = data?.tickets || []
  } catch (e) {
    if (e.status !== 401) toast(e.message || '工单加载失败', 'err')
  } finally {
    loading.value = false
  }
}

async function refresh() {
  await Promise.all([loadApprovals(), loadTickets(), loadApprovalHistory()])
}

/** 审批：调 /agent/resume 让挂起的图继续跑
 *  为什么坐席在这里审批而不是在对话页：
 *    对话页的审批卡片只对"自己的会话"可见；坐席要处理所有人的会话，
 *    所以工作台才是主入口。两处调用的是同一个接口。 */
async function decide(item, approved, comment = '') {
  if (actingId.value) return
  actingId.value = item.approval_id
  let ticketId = null

  try {
    await resumeAgent({
      sessionId: item.session_id,
      approved,
      comment,
      onEvent: (data) => {
        if (data.event === 'ticket_created') ticketId = data.ticket_id
        if (data.event === 'approval_duplicate') toast('该审批单已处理过', 'warn')
      },
    })
    toast(
      approved ? (ticketId ? `已通过，工单 ${ticketId}` : '已通过') : '已拒绝',
      approved ? 'ok' : 'warn'
    )
  } catch (e) {
    if (e.status !== 401) toast(e.message || '审批失败', 'err')
  } finally {
    actingId.value = null
    await refresh()
  }
}

// ── 人工会话（坐席侧）────────────────────────────────────
//
// 产品思路（为什么这么设计）：
//   · 队列按"先来先服务"排序，展示"等了多久"和"用户最后一句"——
//     坐席接之前就知道大概是什么事，不用点进去再翻历史。
//   · 认领是原子的：两个坐席同时点，只有一个成功（后端 CAS），
//     抢不到的人会收到 409，而不是两个人都以为自己在服务。
//   · 对话用轮询（2 秒）而不是 WebSocket：实现简单、断线自愈。
//     真要实时，把这三处 setInterval 换成 WS 推送即可，数据模型不动。

async function loadQueue() {
  try {
    const data = await api.handoffQueue()
    queue.value = data?.items || []
  } catch (e) {
    if (e.status !== 401) toast(e.message || '队列加载失败', 'err')
  }
}

async function loadMine() {
  try {
    const data = await api.handoffMine()
    mine.value = data?.items || []
  } catch { /* 忽略 */ }
}

async function loadConversation(sessionId) {
  try {
    conv.value = await api.handoffConversation(sessionId)
  } catch (e) {
    if (e.status !== 401) toast(e.message || '会话加载失败', 'err')
  }
}

async function openConversation(sessionId) {
  await loadConversation(sessionId)
  startConvPolling()
}

async function claimSession(sessionId) {
  if (convBusy.value) return
  convBusy.value = true
  try {
    await api.handoffClaim(sessionId)
    toast('已接入该会话', 'ok')
    await Promise.all([loadQueue(), loadMine()])
    await openConversation(sessionId)
  } catch (e) {
    if (e.status !== 401) toast(e.message || '接入失败', 'err')
    // 409 = 被别的坐席抢了，刷新队列让它从列表里消失
    await loadQueue()
  } finally {
    convBusy.value = false
  }
}

async function sendReply() {
  const text = replyText.value.trim()
  if (!text || !conv.value || convBusy.value) return
  convBusy.value = true
  try {
    await api.handoffReply(conv.value.session_id, text)
    replyText.value = ''
    await loadConversation(conv.value.session_id)
  } catch (e) {
    if (e.status !== 401) toast(e.message || '发送失败', 'err')
  } finally {
    convBusy.value = false
  }
}

async function closeConversation() {
  if (!conv.value || convBusy.value) return
  convBusy.value = true
  try {
    await api.handoffClose(conv.value.session_id)
    toast('会话已结束', 'ok')
    conv.value = null
    // ★ 不要停轮询：结单后坐席还坐在这里，随时会有新的用户排队进来。
    //   之前这里调了 stopConvPolling()，结果"结单之后再有人排队，队列不刷新"，
    //   看起来像"没人进来"。conv 置空后轮询只会刷队列，不会再拉对话，代价很小。
    await Promise.all([loadQueue(), loadMine()])
    startConvPolling()
  } catch (e) {
    if (e.status !== 401) toast(e.message || '结单失败', 'err')
  } finally {
    convBusy.value = false
  }
}

function startConvPolling() {
  if (convTimer) return
  convTimer = setInterval(async () => {
    // 队列始终刷新：坐席停在"待审批"页时也要能发现新排队进来的用户，
    // 否则要等手动切到"会话"标签才知道有人等着。
    await loadQueue()
    // 对话只在"会话"标签且已选中会话时拉取，避免无意义的请求
    if (tab.value === 'handoff' && conv.value) {
      await loadConversation(conv.value.session_id)
    }
  }, 2000)
}

function stopConvPolling() {
  if (convTimer) {
    clearInterval(convTimer)
    convTimer = null
  }
}

function switchTab(next) {
  tab.value = next
  // 队列轮询常驻（见 startConvPolling），切到别的标签也不停，
  // 这样角标上的排队人数在任意标签下都是实时更新的。
  if (next === 'handoff') {
    loadQueue()
    loadMine()
    startConvPolling()
  }
  if (next === 'approvals') {
    loadApprovals()
    loadApprovalHistory()
  }
}

function startApprovalPolling() {
  // 待审批**必须**自动刷新：
  //   用户点了投诉/退款，图挂起后生成审批单，坐席如果只能靠手动刷新才发现，
  //   就等于"没人知道有活要干"。3 秒一次足够，代价很小。
  if (approvalTimer) return
  approvalTimer = setInterval(() => {
    if (tab.value === 'approvals') loadApprovals()
  }, 3000)
}

function roleLabel(role) {
  return { user: '用户', assistant: 'AI', seater: '我', system: '系统' }[role] || role
}

// 会话状态中文名（界面上不直接显示 ai/human/waiting 这种内部值）
function modeLabel(mode) {
  return { ai: 'AI 服务中', waiting: '排队中', human: '人工中', closed: '已结束' }[mode] || mode
}

onMounted(async () => {
  await refresh()
  await Promise.all([loadQueue(), loadMine(), loadApprovalHistory()])
  startApprovalPolling()      // 待审批自动刷新：不用坐席手动点
  startConvPolling()          // 排队人数常驻刷新：不管当前在哪个标签
})

// 离开页面必须停掉轮询，否则会一直在后台打接口
onUnmounted(() => {
  stopConvPolling()
  if (approvalTimer) clearInterval(approvalTimer)
})
</script>

<template>
  <div class="page">
    <div class="ops-head">
      <div>
        <h1>坐席工作台</h1>
        <p>处理 Agent 挂起的审批、接管人工会话，或查看全部工单</p>
      </div>
      <div class="row">
        <div class="seg">
          <button :class="{ active: tab === 'approvals' }" @click="switchTab('approvals')">
            待审批 <span v-if="pendingCount" class="badge badge-warn" style="height: 18px">{{ pendingCount }}</span>
          </button>
          <button :class="{ active: tab === 'handoff' }" @click="switchTab('handoff')">
            会话
            <span v-if="queue.length" class="badge badge-danger" style="height: 18px">{{ queue.length }}</span>
          </button>
          <button :class="{ active: tab === 'tickets' }" @click="switchTab('tickets')">全部工单</button>
        </div>
        <button class="btn btn-sm" :disabled="loading" @click="refresh">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <!-- 待审批 -->
    <div v-if="tab === 'approvals'" class="card">
      <div class="card-pad">
        <div class="section-title">
          <h2>待审批请求</h2>
          <span class="sub">Agent 已准备动作，等待人工确认后才会建单（每 3 秒自动刷新）</span>
        </div>

        <div v-if="!approvals.length && !loading" class="empty">
          <span class="emoji">✅</span>当前没有待审批的工单
        </div>

        <div v-for="item in approvals" :key="item.approval_id" class="gap-item">
          <div class="gap-head">
            <span class="badge badge-warn">审批单 #{{ item.approval_id }}</span>
            <span class="badge">{{ item.category || '未分类' }}</span>
            <span class="faint" style="font-size: 12px">会话 #{{ item.session_id }} · {{ shortDate(item.created_at) }}</span>
          </div>

          <div class="approval-desc" style="margin-top: 8px">{{ item.description }}</div>

          <div class="row wrap" style="margin-top: 8px">
            <input
              v-model="comments[item.approval_id]"
              class="input grow"
              placeholder="审批意见（可选）"
              style="max-width: 360px"
            />
            <button
              class="btn btn-ok"
              :disabled="actingId === item.approval_id"
              @click="decide(item, true, comments[item.approval_id] || '')"
            >
              通过并建单
            </button>
            <button
              class="btn btn-danger"
              :disabled="actingId === item.approval_id"
              @click="decide(item, false, comments[item.approval_id] || '')"
            >
              拒绝
            </button>
            <span v-if="actingId === item.approval_id" class="faint" style="font-size: 12.5px">处理中…</span>
          </div>
        </div>

        <!-- 最近已处理：批完的单会离开上面队列，这里留痕 -->
        <div class="section-title" style="margin-top: 22px">
          <h2 style="font-size: 13.5px">最近已处理</h2>
          <span class="sub">审批通过/拒绝后会离开上面的队列，这里可以回看</span>
        </div>
        <div v-if="!history.length" class="faint" style="font-size: 12.5px">还没有处理记录</div>
        <table v-else class="table">
          <thead>
            <tr><th>审批单</th><th>类型</th><th>结果</th><th>意见</th><th>工单</th><th>时间</th></tr>
          </thead>
          <tbody>
            <tr v-for="h in history" :key="h.approval_id">
              <td class="mono nowrap">#{{ h.approval_id }} / 会话 #{{ h.session_id }}</td>
              <td><span class="badge">{{ h.category || '—' }}</span></td>
              <td>
                <span class="badge" :class="h.status === 'approved' ? 'badge-ok' : 'badge-warn'">
                  {{ h.status === 'approved' ? '已通过' : h.status === 'rejected' ? '已拒绝' : '已作废' }}
                </span>
              </td>
              <td class="faint" style="max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap"
                  :title="h.comment || ''">{{ h.comment || '—' }}</td>
              <td class="mono nowrap">{{ h.ticket_id || '—' }}</td>
              <td class="faint nowrap">{{ shortDate(h.updated_at || h.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 人工会话：队列 + 对话窗 -->
    <div v-else-if="tab === 'handoff'" class="card">
      <div class="card-pad">
        <div class="section-title">
          <h2>人工会话</h2>
          <span class="sub">
            用户转人工后进入左侧队列，接入后双向对话（AI 不插话）。
            注意：<b>投诉/退款走「待审批」+工单，不进这个队列</b>
          </span>
        </div>

        <div class="handoff-grid">
          <!-- 左：待接入 + 我的会话 -->
          <div class="conv-side">
            <div class="side-title">待接入（{{ queue.length }}）</div>
            <div v-if="!queue.length" class="empty" style="padding: 18px">当前没有等待中的用户</div>
            <div v-for="q in queue" :key="q.session_id" class="conv-item">
              <div class="row" style="justify-content: space-between">
                <b>会话 #{{ q.session_id }}</b>
                <span class="badge badge-warn" style="height: 20px">
                  等 {{ Math.floor(q.waiting_seconds / 60) }}m{{ q.waiting_seconds % 60 }}s
                </span>
              </div>
              <div class="faint" style="font-size: 12px; margin: 4px 0">
                {{ q.username }}：{{ q.last_message || '（无文字）' }}
              </div>
              <button class="btn btn-sm btn-primary" :disabled="convBusy" @click="claimSession(q.session_id)">
                接入
              </button>
            </div>

            <div class="side-title" style="margin-top: 18px">我的会话（{{ mine.length }}）</div>
            <div v-if="!mine.length" class="faint" style="font-size: 12.5px">还没有接管的会话</div>
            <div
              v-for="s in mine"
              :key="s.session_id"
              class="conv-item pickable"
              :class="{ active: conv && conv.session_id === s.session_id }"
              @click="openConversation(s.session_id)"
            >
              <b>会话 #{{ s.session_id }}</b>
              <div class="faint" style="font-size: 12px">{{ s.last_message || '（无文字）' }}</div>
            </div>
          </div>

          <!-- 右：对话窗 -->
          <div class="conv-panel">
            <template v-if="conv">
              <div class="row" style="justify-content: space-between; margin-bottom: 8px">
                <b>会话 #{{ conv.session_id }}
                  <span class="badge" style="height: 20px">{{ modeLabel(conv.mode) }}</span>
                </b>
                <button
                  v-if="conv.mode === 'human'"
                  class="btn btn-sm btn-danger"
                  :disabled="convBusy"
                  @click="closeConversation"
                >结束会话</button>
              </div>

              <div class="conv-msgs">
                <div v-for="m in conv.messages" :key="m.id" class="conv-msg" :class="m.role">
                  <span class="who">{{ roleLabel(m.role) }}</span>
                  <span class="text">{{ m.content }}</span>
                </div>
              </div>

              <div v-if="conv.mode === 'human'" class="row" style="margin-top: 10px">
                <input
                  v-model="replyText"
                  class="input grow"
                  placeholder="回复用户，Enter 发送"
                  :disabled="convBusy"
                  @keydown.enter.prevent="sendReply"
                />
                <button class="btn btn-primary btn-sm" :disabled="convBusy || !replyText.trim()" @click="sendReply">
                  发送
                </button>
              </div>
              <div v-else class="faint" style="font-size: 12.5px; margin-top: 10px">
                该会话当前状态为「{{ conv.mode }}」，不在人工服务中
              </div>
            </template>
            <div v-else class="empty" style="padding: 48px 12px">
              <span class="emoji">💬</span>从左侧接入一个会话，或点开"我的会话"
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 全部工单 -->
    <div v-else-if="tab === 'tickets'" class="card">
      <div class="card-pad">
        <div class="section-title">
          <h2>全部工单</h2>
          <span class="sub">共 {{ tickets.length }} 条（跨用户）</span>
        </div>

        <div v-if="!tickets.length && !loading" class="empty">
          <span class="emoji">🗂️</span>还没有工单
        </div>

        <table v-else class="table">
          <thead>
            <tr>
              <th>工单号</th>
              <th>分类</th>
              <th>状态</th>
              <th>用户</th>
              <th>描述</th>
              <th>创建时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in tickets" :key="t.ticket_id">
              <td class="mono nowrap">{{ t.ticket_id }}</td>
              <td><span class="badge">{{ t.category }}</span></td>
              <td>
                <span class="badge" :class="t.status === 'closed' ? 'badge-ok' : 'badge-warn'">
                  {{ STATUS_LABEL[t.status] || t.status }}
                </span>
              </td>
              <td class="nowrap">#{{ t.user_id }}</td>
              <td style="max-width: 420px">{{ (t.description || '').replace(/\n/g, ' ') }}</td>
              <td class="faint nowrap">{{ shortDate(t.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>
