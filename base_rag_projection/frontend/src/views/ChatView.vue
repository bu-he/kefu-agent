<!-- 智能客服对话页
     布局：会话列表 | 对话区 | 服务信息
     核心交互：流式回答 + 执行轨迹 + 引用来源 + 审批卡片 + 反馈 -->
<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'

import { api, getUser, streamAgent, resumeAgent, fetchImageObjectUrl } from '../api'
import { store, isSeater, toast } from '../store'
import { clockTime, fmtMs, renderRich } from '../utils'
import ApprovalCard from '../components/ApprovalCard.vue'
import SourceList from '../components/SourceList.vue'
import TraceTimeline from '../components/TraceTimeline.vue'

const INTENT_LABEL = {
  qa: '产品咨询',
  complaint: '投诉',
  refund: '退款',
  escalate: '转人工',
  order_query: '订单查询',
  chitchat: '闲聊',
}

const QUICK_PROMPTS = [
  '扫地机器人连不上WiFi怎么办',
  '拖地的时候不出水',
  '你们的机器人支持火星语吗',
  '你们的机器人质量太差了，我要投诉',
]

const STATUS_LABEL = { pending: '待处理', processing: '处理中', closed: '已关闭' }

// 前端也限制一次（后端还有一道校验）：别等上传完了才告诉用户"太大了"
const MAX_IMAGE_BYTES = 4 * 1024 * 1024

// ── 状态 ─────────────────────────────────────────────────
const sessions = ref([])
const activeId = ref(null)
const messages = ref([])
const input = ref('')
const busy = ref(false)
const ready = ref(false)
// 预热失败的原因（为空表示正常）。用于在输入框下方如实提示，而不是永远"加载中"
const readyError = ref('')
// 待发送的图片（data URL）与文件名
const imageData = ref('')
const imageName = ref('')
const imageRef = ref(null)
// 右侧「我的工单」
const myTickets = ref([])
const listRef = ref(null)
const lastRound = ref(null)      // 右侧"本轮概况"

let seq = 0
let readyTimer = null

const authUser = computed(() => store.user || getUser())
const canApprove = computed(() => isSeater())
const activeSession = computed(() => sessions.value.find((s) => s.id === activeId.value) || null)
const messageCount = computed(() => messages.value.filter((m) => m.role !== 'system').length)

function uid() {
  seq += 1
  return `m${Date.now()}_${seq}`
}

function newMessage(role, extra = {}) {
  return {
    id: uid(),
    // 数据库里的消息 id；人工会话轮询时靠它去重（本地新建的消息为 null）
    msgId: null,
    role,
    text: '',
    trace: [],
    sources: [],
    approval: null,
    image: '',            // 用户这一轮附带的图片（data URL），仅用于展示
    streaming: false,
    ts: clockTime(),
    feedback: null,
    traceOpen: true,
    ...extra,
  }
}

function pushTrace(msg, icon, text, cls = '') {
  msg.trace.push({ icon, text, cls })
}

// ── 滚动 ─────────────────────────────────────────────────
// "粘底"策略：默认一直贴住最新内容；只有用户主动往上翻时才停止跟随。
//
// 为什么不用"距离底部 < N 像素就滚"这种判断：
//   流式输出时内容长得比滚动快，一旦某次判断为"不在底部"，
//   后面就再也不追了 —— 用户会停在回答的中间，看不到轨迹和来源。
const stick = ref(true)

function onListScroll() {
  const el = listRef.value
  if (!el) return
  stick.value = el.scrollHeight - el.scrollTop - el.clientHeight < 120
}

function scrollBottom(force = false) {
  nextTick(() => {
    const el = listRef.value
    if (!el) return
    if (force || stick.value) el.scrollTop = el.scrollHeight
  })
}

// ── 会话 ─────────────────────────────────────────────────
async function loadSessions() {
  try {
    const data = await api.sessions()
    sessions.value = data?.sessions || []
    if (!activeId.value && sessions.value.length) {
      await selectSession(sessions.value[0].id)
    }
  } catch (e) {
    if (e.status !== 401) toast(e.message || '会话列表加载失败', 'err')
  }
}

async function loadMessages() {
  if (!activeId.value) {
    messages.value = []
    return
  }
  try {
    const rows = await api.messages(activeId.value)
    const mapped = (rows || [])
      // 历史里现在有四种角色：user / assistant / seater（人工坐席）/ system（系统提示）
      .filter((m) => ['user', 'assistant', 'seater', 'system'].includes(m.role))
      .map((m) => {
        // 老数据会在正文前带"（含图片）"占位符；现在图片能显示出来了，
        // 有图时就把这行占位文字去掉。
        const raw = m.content || ''
        const hasImage = Boolean(m.image_url)
        return newMessage(m.role, {
          msgId: m.id,
          text: hasImage ? raw.replace(/^（含图片）/, '') : raw,
          traceOpen: false,
          imageUrl: m.image_url || '',
        })
      })
    messages.value = mapped
    scrollBottom(true)

    // 历史里的图片：接口要带 token，所以不能直接 <img src="/message/image/1">，
    // 得先带 token 取回来、转成 blob URL 再显示。
    //
    // ★ 注意这里遍历的是 messages.value（响应式代理），不是上面的 mapped（原始对象）。
    //   和 send() 里同一个坑：改原始对象的字段不会触发视图更新，
    //   表现就是"数据明明有、图片就是不显示"。
    // 并发但限量：一次拉太多会瞬间打满浏览器连接数。
    const withImage = messages.value.filter((m) => m.imageUrl)
    for (let i = 0; i < withImage.length; i += 3) {
      await Promise.all(withImage.slice(i, i + 3).map(async (m) => {
        try {
          m.image = await fetchImageObjectUrl(m.imageUrl)
        } catch {
          m.image = ''            // 取不到就只显示文字，不要让整段历史报错
        }
      }))
    }
  } catch (e) {
    messages.value = []
  }
}

async function selectSession(id) {
  if (busy.value) return
  activeId.value = id
  localStorage.setItem('cs_last_session', String(id))
  await loadMessages()
  // 切换会话后先同步一次人工状态：可能这个会话还在排队、或者已经被坐席接管
  await refreshHandoffState()
  // 无条件启动：不管当前是什么模式，都要能收到坐席/系统消息（见 startHandoffPolling 的注释）
  startHandoffPolling()
}

// ── 人工接管（用户侧）─────────────────────────────────────
//
// 为什么用户端要轮询而不是等推送：
//   MVP 不上 WebSocket。2 秒轮询足够演示，而且断线后下一次轮询自动自愈，
//   不会出现"推送断了我还以为坐席没回"的情况。
const sessionMode = ref('ai')        // ai → waiting → human → closed
const seaterName = ref('')
const waitingSeconds = ref(0)
let handoffTimer = null
let waitTicker = null

// 等待时长显示 mm:ss
//
// 为什么要本地每秒自增、而不是只靠 2 秒一次的轮询：
//   轮询间隔里数字是"冻住"的，用户会觉得"没反应、卡住了"。
//   本地每秒 +1，每次轮询再用服务端值校准（以服务端为准）。
const waitText = computed(() => {
  const s = Math.max(0, waitingSeconds.value)
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
})

function startWaitTicker() {
  if (waitTicker) return
  waitTicker = setInterval(() => {
    if (sessionMode.value === 'waiting') waitingSeconds.value += 1
    else stopWaitTicker()
  }, 1000)
}

function stopWaitTicker() {
  if (waitTicker) {
    clearInterval(waitTicker)
    waitTicker = null
  }
}

// 「我另有一个会话在等人工」的全局提示
//
// 为什么需要：人工接管只发生在**某一个**会话里。用户如果同时开着别的会话
// （换过地址、无痕窗口、或者自己新建了会话），就完全看不到坐席在找他。
// 页面上必须有一条"不在当前会话也能看到"的提示。
const activeHandoff = ref(null)
let activeTimer = null

async function checkActiveHandoff() {
  try {
    const s = await api.handoffMyActive()
    activeHandoff.value = s && s.session_id ? s : null
  } catch {
    activeHandoff.value = null
  }
}

/** 跳到那个正在等人工的会话 */
async function jumpToActiveHandoff() {
  if (!activeHandoff.value?.session_id) return
  await selectSession(activeHandoff.value.session_id)
}

async function refreshHandoffState() {
  if (!activeId.value) return
  try {
    const s = await api.handoffState(activeId.value)
    const prev = sessionMode.value
    sessionMode.value = s.mode
    seaterName.value = s.seater_name || ''
    waitingSeconds.value = s.waiting_seconds || 0

    // 排队 → 人工：坐席刚接入，立刻把"系统提示 + 坐席消息"拉进来
    if (prev !== s.mode && (s.mode === 'human' || s.mode === 'closed')) {
      await loadMessages()
      if (s.mode === 'human') toast(`坐席「${s.seater_name || ''}」已接入`, 'ok')
      if (s.mode === 'closed') toast('本次人工服务已结束', 'info')
    }
    if (s.mode === 'waiting') startWaitTicker()
    else stopWaitTicker()
    // ★ 这里原来有一句 `if (s.mode === 'ai') stopHandoffPolling()`。
    //   它是"只在人工状态轮询"那套设计的残留：一旦页面打开时会话还是 ai，
    //   第一次轮询就把自己关掉了，之后坐席发什么都收不到，只有刷新才出现。
    //   现在轮询是无条件常驻的，这里不能再停它。
  } catch {
    // 轮询失败不打扰用户（网络抖动很常见），下一轮会自己恢复
  }
}

function startHandoffPolling() {
  if (handoffTimer) return
  // ★ 不再"只在 waiting/human 才轮询"。
  //
  //   之前那个条件是对"页面知道自己已经进人工"的过度信任：
  //   如果用户端状态还停在 ai（轮询没跑到、或者页面是在转人工之前打开的），
  //   就永远不会去取消息，表现就是"坐席发了、我不刷新就看不到"。
  //   现在改成：只要页面在看得见的前台，就每 2 秒同步一次状态 + 新消息。
  //   代价是每页 2 秒 2 个请求，换来的是"任何情况下都不会漏消息"。
  handoffTimer = setInterval(async () => {
    if (!activeId.value) return
    // 后台标签页不刷：省流量，也避免用户回来时看到一堆过期请求
    if (document.visibilityState !== 'visible') return
    await refreshHandoffState()
    await syncNewMessages()
  }, 2000)
}

function stopHandoffPolling() {
  if (handoffTimer) {
    clearInterval(handoffTimer)
    handoffTimer = null
  }
}

/** 只追加"新出现"的消息，避免整段历史重建（会丢滚动位置、图片要重新拉） */
async function syncNewMessages() {
  if (!activeId.value) return
  try {
    const rows = await api.messages(activeId.value)
    const knownIds = new Set(messages.value.map((m) => m.msgId).filter(Boolean))
    // 二级去重：本地乐观插入的气泡没有 msgId，只有 role+文本。
    // 不按文本兜底的话，"AI 回答"这条会被同步逻辑再插一遍（同一句话出现两次）。
    const knownText = new Set(messages.value.map((m) => `${m.role}|${m.text}`))

    const fresh = (rows || []).filter((m) => {
      if (!m.id || knownIds.has(m.id)) return false
      const content = (m.content || '').replace(/^（含图片）/, '')
      return !knownText.has(`${m.role}|${content}`)
    })
    if (!fresh.length) return

    for (const m of fresh) {
      const item = newMessage(m.role, {
        msgId: m.id,
        text: (m.content || '').replace(/^（含图片）/, ''),
        traceOpen: false,
      })
      if (m.image_url) {
        try {
          item.image = await fetchImageObjectUrl(m.image_url)
        } catch { item.image = '' }
      }
      messages.value.push(item)
    }
    scrollBottom()
  } catch (e) {
    // ★ 这里原来完全静默，导致"轮询在跑、消息就是不出现"根本查不出来。
    //   轮询失败可以忍（下一轮会重试），但**必须留下痕迹**，否则无法定位。
    console.warn('[sync] 拉取新消息失败：', e)
    window.__syncError = String(e && e.message ? e.message : e)
  }
}

async function newSession() {
  if (busy.value) return
  try {
    const session = await api.createSession()
    activeId.value = session.id
    localStorage.setItem('cs_last_session', String(session.id))
    messages.value = []
    await loadSessions()
  } catch (e) {
    toast(e.message || '新建会话失败', 'err')
  }
}

async function removeSession(session) {
  if (busy.value) return
  if (!confirm(`删除会话「${session.title || '未命名'}」？聊天记录会一并删除`)) return
  try {
    await api.deleteSession(session.id)
    if (activeId.value === session.id) {
      activeId.value = null
      messages.value = []
    }
    await loadSessions()
    if (!activeId.value && sessions.value.length) await selectSession(sessions.value[0].id)
  } catch (e) {
    toast(e.message || '删除失败', 'err')
  }
}

// ── 事件 → 界面 ──────────────────────────────────────────
function handleEvent(msg, data) {
  switch (data.event) {
    case 'session':
      if (data.session_id) {
        activeId.value = data.session_id
        localStorage.setItem('cs_last_session', String(data.session_id))
      }
      break

    case 'token':
      msg.text += data.content || ''
      msg.streaming = true
      scrollBottom()
      break

    case 'image_recognized':
      // 图片识别结果先于图执行到达：让用户立刻看到"系统看到了什么"，
      // 也方便判断"答非所问"是不是识别就错了
      pushTrace(
        msg,
        data.ok ? '🖼️' : '⚠️',
        data.ok ? `图片识别：${data.description}` : `图片未识别：${data.error || '未知原因'}`,
        data.ok ? '' : 'warn'
      )
      lastRound.value = { ...(lastRound.value || {}), image: data.ok }
      break

    case 'intent':
      pushTrace(msg, '🎯', `意图识别：${INTENT_LABEL[data.intent] || data.intent}`)
      lastRound.value = { ...(lastRound.value || {}), intent: data.intent }
      break

    case 'context_resolved':
      pushTrace(msg, '🧩', `补全指代：「${data.rewritten}」`)
      break

    case 'tool_call':
      pushTrace(msg, '🛠️', `调用工具：${data.name || 'query_order'}`)
      break

    case 'tool_result':
      pushTrace(msg, data.ok ? '📦' : '⚠️',
        data.ok ? '工具返回结果，正在整理答复' : '工具执行失败',
        data.ok ? '' : 'warn')
      break

    case 'retrieval': {
      const ok = data.count > 0
      const score = typeof data.top_score === 'number' ? data.top_score.toFixed(3) : '—'
      pushTrace(
        msg,
        ok ? '🔍' : '🚫',
        ok
          ? `检索命中 ${data.count} 条（最高分 ${score} / 阈值 ${Number(data.threshold).toFixed(2)}）`
          : `检索未命中（最高分 ${score} / 阈值 ${Number(data.threshold).toFixed(2)}）`,
        ok ? '' : 'warn'
      )
      if (data.sources?.length) msg.sources = data.sources
      lastRound.value = { ...(lastRound.value || {}), docs: data.count, score }
      break
    }

    case 'self_check':
      pushTrace(msg, data.ok ? '✅' : '⚠️',
        data.ok ? '答案自检通过' : `答案自检未通过：${data.reason || ''}`,
        data.ok ? '' : 'warn')
      break

    case 'retry':
      pushTrace(msg, '🔄', `第 ${data.retry_count} 次改写查询 →「${data.rewritten}」`)
      break

    case 'escalate':
      pushTrace(msg, '👤', `转人工：${data.reason || ''}`, 'warn')
      break

    case 'handoff_waiting':
      // 后端已经把会话放进人工队列：前端立刻切换界面，不用等用户刷新
      sessionMode.value = 'waiting'
      pushTrace(msg, '⏳', '已进入人工排队，等待坐席接入…', 'warn')
      startHandoffPolling()
      startWaitTicker()
      break

    case 'handoff_forwarded':
      // 服务端发现这轮其实已经在人工会话里，把消息转给坐席、没有调用 AI。
      // 给 msg 打标记，send() 的 finally 会清掉本地的乐观气泡。
      msg.forwarded = true
      break

    case 'ticket_draft':
      pushTrace(msg, '📝', `工单草稿 #${data.approval_id}（${data.category}）` +
        (data.needs_approval ? '，等待人工审批' : '，自动审批'))
      break

    case 'approval':
      pushTrace(msg, data.status === 'approved' ? '✔️' : '✖️',
        `审批${data.status === 'approved' ? '通过' : '拒绝'}${data.comment ? '：' + data.comment : ''}`)
      break

    case 'approval_duplicate':
      pushTrace(msg, '🛡️', '该审批单已处理过，未重复建单', 'warn')
      break

    case 'ticket_created':
      pushTrace(msg, '🎫', `工单已创建：${data.ticket_id}`)
      lastRound.value = { ...(lastRound.value || {}), ticket: data.ticket_id }
      break

    case 'approval_required':
      pushTrace(msg, '⏸', '图已挂起，等待人工审批', 'warn')
      msg.approval = { payload: data.payload || {}, status: 'pending' }
      scrollBottom(true)
      break

    case 'stats':
      pushTrace(msg, '📊',
        `意图 ${data.intent}｜检索 ${data.documents} 条｜重试 ${data.retry_count} 次` +
        (data.escalated ? '｜已转人工' : ''), 'dim')
      break

    case 'error':
      pushTrace(msg, '❌', data.message || '服务器错误', 'err')
      toast(data.message || '服务异常', 'err')
      break

    case 'done':
      // 不是所有回答都走 token 流：转人工话术、建单追加信息是直接写进 state 的，
      // 所以这里必须兜底渲染，否则用户会看到一片空白。
      //
      // ★ 转人工这一轮要**覆盖**流式文本，而不是只在空的时候补：
      //   生成节点会先流出一版回答，随后自检不合格 → escalate 用"已转人工"那套话术
      //   覆盖了 state 里的 answer。如果界面还保留流式文本，就会出现
      //   "界面上是一段答案、刷新后历史里变成另一段"的不一致。
      //   以最终 state 为准，界面和历史才对得上。
      if (data.answer && (!msg.text || data.escalated)) msg.text = data.answer
      if (data.sources?.length) msg.sources = data.sources
      msg.streaming = false
      if (data.interrupted) pushTrace(msg, '⏸', '本轮已挂起（等待审批）', 'warn')
      if (data.ticket_id) lastRound.value = { ...(lastRound.value || {}), ticket: data.ticket_id }
      // 强制滚到底：回答结束后用户最该看到的是"轨迹 + 来源 + 反馈"，
      // 而不是停在高高的气泡中间
      scrollBottom(true)
      break

    default:
      break
  }
}

// ── 发送 ─────────────────────────────────────────────────
async function send(text) {
  const query = (text ?? input.value).trim()
  // 允许"只发图不写字"：两者至少有一个
  if ((!query && !imageData.value) || busy.value) return
  if (!ready.value) {
    toast('模型还在加载，请稍候…', 'warn')
    return
  }

  // ── 人工会话分支：只入库，不跑图 ────────────────────────
  // 一旦进入排队/人工，AI 必须闭嘴。如果这里还去调 /agent/stream，
  // 就会出现"坐席正在说话、AI 又插一句"的混乱。
  if (sessionMode.value === 'waiting' || sessionMode.value === 'human') {
    if (imageData.value) {
      toast('人工会话暂不支持发图片，请直接用文字描述', 'warn')
      return
    }
    input.value = ''
    messages.value.push(newMessage('user', { text: query }))
    scrollBottom(true)
    try {
      const res = await api.handoffUserMessage(activeId.value, query)
      // ★ 把服务端返回的消息 id 记到本地气泡上。
      //   否则下一次轮询（syncNewMessages）会认为这条是"新消息"再插一遍，
      //   用户就会看到自己刚发的那句话出现两次。
      const local = messages.value[messages.value.length - 1]
      if (local && res?.message_id) local.msgId = res.message_id
    } catch (e) {
      toast(e.message || '发送失败', 'err')
    }
    return
  }

  const sentImage = imageData.value
  input.value = ''
  imageData.value = ''
  imageName.value = ''

  messages.value.push(newMessage('user', { text: query, image: sentImage }))
  messages.value.push(newMessage('assistant', { streaming: true }))
  // ★ 必须从数组里取回元素（Vue 会把它包成响应式代理），不能继续用刚才那个原始对象。
  //   用原始对象改字段，数据是变了，但不会触发视图更新 ——
  //   表现就是"文字在刷新时才出现、轨迹条数不更新"这类诡异 bug。
  const answer = messages.value[messages.value.length - 1]
  const userBubble = messages.value[messages.value.length - 2]
  busy.value = true
  lastRound.value = {}
  stick.value = true        // 发新消息时重新贴底
  scrollBottom(true)

  try {
    await streamAgent({
      query,
      image: sentImage || undefined,
      sessionId: activeId.value,
      onEvent: (data) => handleEvent(answer, data),
    })
  } catch (e) {
    if (e.status !== 401) {
      pushTrace(answer, '❌', e.message || '网络异常', 'err')
      toast(e.message || '请求失败', 'err')
    }
  } finally {
    answer.streaming = false
    busy.value = false

    // 服务端兜底触发：这轮其实已经进人工了，AI 没有回答（人也不会答）。
    // 把本地乐观插入的"用户消息 + AI 占位"删掉，交给轮询从服务端重新拉，
    // 否则页面上会留下一条空的 AI 气泡，或者同一条用户消息出现两次。
    if (answer.forwarded) {
      messages.value = messages.value.filter(
        (m) => m.id !== answer.id && m.id !== userBubble.id
      )
      await refreshHandoffState()
      startHandoffPolling()
      await syncNewMessages()
    }

    await Promise.all([loadSessions(), loadMyTickets()])
  }
}

// ── 审批（坐席）───────────────────────────────────────────
async function decide(approvalMsg, { approved, comment }) {
  if (busy.value) return
  const payload = approvalMsg.approval?.payload || {}
  approvalMsg.approval.status = approved ? 'approved' : 'rejected'

  const follow = newMessage('assistant', { streaming: true })
  follow.trace.push({ icon: '▶️', text: `恢复执行（${approved ? '通过' : '拒绝'}）`, cls: '' })
  messages.value.push(follow)
  // 同样要拿响应式代理（见 send() 里的说明）
  const live = messages.value[messages.value.length - 1]
  busy.value = true

  try {
    await resumeAgent({
      sessionId: activeId.value,
      approved,
      comment,
      onEvent: (data) => handleEvent(live, data),
    })
  } catch (e) {
    if (e.status !== 401) {
      // ★ 失败时必须把卡片从"已通过"改回来：
      //   否则用户会以为工单建好了，而实际上什么都没发生。
      //   409 = 挂起状态已丢失（服务重启/检查点没持久化），这类单只能重新提交。
      approvalMsg.approval.status = 'failed'
      approvalMsg.approval.error = e.message || '恢复执行失败'
      pushTrace(live, '❌', e.message || '恢复执行失败', 'err')
      toast('恢复失败：该审批状态已失效，请让用户重新提交一次请求', 'err')
    }
  } finally {
    live.streaming = false
    busy.value = false
    await loadSessions()
  }
}

// ── 反馈 ─────────────────────────────────────────────────
async function feedback(msg, rating, index) {
  if (!activeId.value || msg.feedback) return
  const prev = messages.value[index - 1]
  try {
    await api.feedback({
      session_id: activeId.value,
      rating,
      question: prev?.role === 'user' ? prev.text : '',
      answer: msg.text,
    })
    msg.feedback = rating
    toast(rating > 0 ? '感谢反馈 👍' : '已记录，我们会改进', rating > 0 ? 'ok' : 'warn')
  } catch (e) {
    toast(e.message || '反馈失败', 'err')
  }
}

// ── 知识库维护 ────────────────────────────────────────────
// ── 图片（多模态）────────────────────────────────────────
// 用户想让我们看的通常不是文档，而是"实物拍给你看"：
// 故障灯、屏幕上的错误码、磨损的配件、安装环境。
function onImageChange(ev) {
  const file = ev.target.files?.[0]
  ev.target.value = ''            // 允许连续选同一张图
  if (!file) return

  if (!/^image\/(png|jpeg|webp)$/.test(file.type)) {
    toast('只支持 PNG / JPEG / WebP 图片', 'warn')
    return
  }
  if (file.size > MAX_IMAGE_BYTES) {
    toast(`图片不能超过 ${MAX_IMAGE_BYTES / 1024 / 1024}MB`, 'warn')
    return
  }

  const reader = new FileReader()
  reader.onload = () => {
    imageData.value = String(reader.result || '')
    imageName.value = file.name
  }
  reader.onerror = () => toast('图片读取失败', 'err')
  reader.readAsDataURL(file)
}

function clearImage() {
  imageData.value = ''
  imageName.value = ''
}

// ── 我的工单（用户侧）────────────────────────────────────
async function loadMyTickets() {
  try {
    const data = await api.tickets()
    myTickets.value = data?.tickets || []
  } catch {
    myTickets.value = []
  }
}

// ── 就绪轮询 ─────────────────────────────────────────────
async function pollReady() {
  const state = await api.ready()
  ready.value = state.ok
  readyError.value = state.ok ? '' : (state.detail || '')

  if (state.status === 'error') {
    // 预热失败（检查点不可用 / 模型名不对…）：继续轮询也不会好，
    // 直接停下来把原因显示在输入框下方，别让用户对着"模型加载中"干等。
    toast(`服务未就绪：${state.detail || '初始化失败'}`, 'err', 8000)
    return
  }
  if (!state.ok) readyTimer = setTimeout(pollReady, 2500)
}

// ── 初始化 ───────────────────────────────────────────────
onMounted(async () => {
  pollReady()
  await Promise.all([loadSessions(), loadMyTickets(), checkActiveHandoff()])

  const last = Number(localStorage.getItem('cs_last_session') || 0)
  if (last && sessions.value.some((s) => s.id === last)) {
    await selectSession(last)
  } else if (sessions.value.length) {
    await selectSession(sessions.value[0].id)
  }

  // 每 5 秒问一次"我有没有会话在等人工"：用户可能正开着别的会话，
  // 靠当前会话的轮询是发现不了的（这就是之前"坐席在 #51 说话、我在 #52 看不见"的原因）
  activeTimer = setInterval(checkActiveHandoff, 5000)

  // 兜底再启动一次轮询：即使上面没选中任何会话（比如新用户一条会话都没有），
  // 之后创建会话时 selectSession 里也会再启动。
  startHandoffPolling()
})

onUnmounted(() => {
  if (readyTimer) clearTimeout(readyTimer)
  if (activeTimer) clearInterval(activeTimer)
  stopHandoffPolling()          // 离开页面必须停掉轮询，否则会一直打后端
})

function onKeydown(e) {
  // Enter 发送；Shift+Enter 换行
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    send()
  }
}
</script>

<template>
  <div class="page chat-layout">
    <!-- 左：会话列表 -->
    <aside class="panel chat-aside">
      <div class="panel-head">
        <span>会话</span>
        <button class="btn btn-sm btn-primary" @click="newSession">＋ 新建</button>
      </div>
      <div class="session-list">
        <div v-if="!sessions.length" class="empty" style="padding: 24px 12px">
          <span class="emoji">💬</span>还没有会话<br />直接提问会自动创建
        </div>
        <div
          v-for="s in sessions"
          :key="s.id"
          class="session-item"
          :class="{ active: s.id === activeId }"
          @click="selectSession(s.id)"
        >
          <span class="session-title">{{ s.title || '未命名会话' }}</span>
          <span class="session-time">{{ (s.updated_at || '').slice(11, 16) }}</span>
          <button class="session-del" title="删除会话" @click.stop="removeSession(s)">×</button>
        </div>
      </div>
    </aside>

    <!-- 中：对话 -->
    <section class="panel chat-main">
      <div class="chat-head">
        <div class="avatar" style="width: 30px; height: 30px">🤖</div>
        <div class="grow">
          <div class="title">智能客服 · 扫地机器人</div>
          <div class="status">
            <span class="dot" :class="{ busy: !ready || busy }"></span>
            <span>{{ !ready ? '模型加载中…' : busy ? '正在思考…' : '在线，随时为您服务' }}</span>
          </div>
        </div>
        <span class="badge badge-brand">RAG + Agent</span>
      </div>

      <!-- 不在当前会话、但有会话在等人工：全局提示 + 一键跳转 -->
      <div
        v-if="activeHandoff && activeHandoff.session_id !== activeId"
        class="handoff-global"
        :class="activeHandoff.mode"
      >
        <span>{{ activeHandoff.mode === 'human' ? '🎧' : '⏳' }}</span>
        <span class="grow">
          <template v-if="activeHandoff.mode === 'human'">
            坐席「{{ activeHandoff.seater_name || '客服' }}」正在会话 #{{ activeHandoff.session_id }} 为您服务
          </template>
          <template v-else>
            会话 #{{ activeHandoff.session_id }} 正在排队等待人工（已等 {{ activeHandoff.waiting_seconds }} 秒）
          </template>
        </span>
        <button class="btn btn-sm" @click="jumpToActiveHandoff">去看看</button>
      </div>

      <!-- 人工接管状态条：让用户随时知道"现在谁在服务我" -->
      <div v-if="sessionMode === 'waiting'" class="handoff-bar waiting">
        <span>⏳</span>
        <span class="grow">
          已进入人工队列，已等待 <b class="mono">{{ waitText }}</b>
          <span class="faint">· 坐席接入后会在这里提示</span>
        </span>
        <span class="queue-pulse" aria-hidden="true"></span>
      </div>
      <div v-else-if="sessionMode === 'human'" class="handoff-bar human">
        <span>🎧</span>
        <span>人工坐席「{{ seaterName || '客服' }}」正在为您服务</span>
      </div>      <div v-else-if="sessionMode === 'closed'" class="handoff-bar closed">
        <span>✅</span>
        <span>本次人工服务已结束，继续提问会由 AI 接待</span>
      </div>

      <div ref="listRef" class="messages" @scroll.passive="onListScroll">
        <!-- 空态：快捷提问 -->
        <div v-if="!messages.length" class="empty" style="margin-top: 8vh">
          <span class="emoji">👋</span>
          <div style="font-size: 15px; color: var(--ink-2); margin-bottom: 6px">
            您好，我是扫地机器人智能客服
          </div>
          <div style="font-size: 13px; margin-bottom: 18px">
            产品问题我会检索知识库回答；答不上来会诚实告知并转人工
          </div>
          <div class="quick" style="justify-content: center">
            <button v-for="q in QUICK_PROMPTS" :key="q" class="quick-chip" @click="send(q)">
              {{ q }}
            </button>
          </div>
        </div>

        <template v-for="(msg, index) in messages" :key="msg.id">
          <!-- 系统提示（坐席接入 / 服务结束）：居中的一行小字，不占整个气泡 -->
          <div v-if="msg.role === 'system'" class="system-line">{{ msg.text }}</div>

          <div v-else class="msg-row" :class="msg.role === 'user' ? 'user' : 'assistant'">
          <div
            class="avatar"
            :style="msg.role === 'user'
              ? 'background: linear-gradient(135deg,#9db4ff,#4d84f5)'
              : msg.role === 'seater'
                ? 'background: linear-gradient(135deg,#0e9f5c,#34d399)'
                : 'background: linear-gradient(135deg,#2f6fed,#7aa2ff)'"
          >
            {{ msg.role === 'user'
              ? (authUser?.username || '我').slice(0, 1).toUpperCase()
              : (msg.role === 'seater' ? '🎧' : '🤖') }}
          </div>

          <div class="msg-body">
            <div class="msg-meta">
              <span>{{ msg.role === 'user'
                ? (authUser?.username || '我')
                : (msg.role === 'seater' ? '人工坐席' : '智能客服') }}</span>
              <span>·</span>
              <span>{{ msg.ts }}</span>
            </div>

            <div class="bubble" :class="{ seater: msg.role === 'seater' }">
              <!-- 用户发的图：气泡里直接显示缩略图，不然用户不知道系统到底收到了什么 -->
              <img v-if="msg.image" :src="msg.image" class="bubble-img" alt="用户上传的图片" />
              <span v-if="msg.role === 'user'">{{ msg.text }}</span>
              <span v-else v-html="renderRich(msg.text)"></span>
              <span v-if="msg.streaming" class="caret"></span>
            </div>

            <!-- 执行轨迹 -->
            <TraceTimeline
              v-if="msg.role === 'assistant' && msg.trace.length"
              :items="msg.trace"
              :running="msg.streaming"
            />

            <!-- 引用来源 -->
            <SourceList v-if="msg.sources.length" :sources="msg.sources" />

            <!-- 审批卡片 -->
            <ApprovalCard
              v-if="msg.approval"
              :payload="msg.approval.payload"
              :status="msg.approval.status"
              :can-act="canApprove"
              :error="msg.approval.error || ''"
              @decide="(d) => decide(msg, d)"
            />

            <!-- 反馈 -->
            <div v-if="msg.role === 'assistant' && msg.text && !msg.streaming" class="msg-tools">
              <span>这条回答有帮助吗？</span>
              <button
                class="icon-btn"
                :class="{ on: msg.feedback === 1 }"
                :disabled="!!msg.feedback"
                title="有帮助"
                @click="feedback(msg, 1, index)"
              >👍</button>
              <button
                class="icon-btn"
                :class="{ on: msg.feedback === -1 }"
                :disabled="!!msg.feedback"
                title="没帮助"
                @click="feedback(msg, -1, index)"
              >👎</button>
            </div>
          </div>
          </div>
        </template>
      </div>

      <!-- 输入区 -->
      <div class="composer">
        <!-- 待发送图片预览：发之前要让用户确认"选的是这张" -->
        <div v-if="imageData" class="attach-preview">
          <img :src="imageData" alt="待发送图片" />
          <div class="grow">
            <div class="attach-name">{{ imageName || '已选择图片' }}</div>
            <div class="faint" style="font-size: 11.5px">发送后会自动识别图片内容（故障灯 / 错误码 / 配件）</div>
          </div>
          <button class="icon-btn" title="移除图片" @click="clearImage">×</button>
        </div>

        <div class="composer-box">
          <button
            class="icon-btn"
            :disabled="busy"
            title="上传图片（拍故障灯或错误码更快定位问题）"
            @click="imageRef.click()"
          >🖼️</button>
          <input
            ref="imageRef"
            type="file"
            accept="image/png,image/jpeg,image/webp"
            hidden
            @change="onImageChange"
          />
          <textarea
            v-model="input"
            rows="1"
            placeholder="描述您的问题；也可以只发一张图片，Enter 发送"
            :disabled="busy"
            @keydown="onKeydown"
          ></textarea>
          <button
            class="send-btn"
            :disabled="busy || (!input.trim() && !imageData)"
            title="发送"
            @click="send()"
          >
            ➤
          </button>
        </div>
        <div class="composer-hint">
          <span>回答基于产品资料生成，可核对下方「参考来源」</span>
          <span v-if="readyError" style="color: var(--danger)">
            服务未就绪：{{ readyError }}
          </span>
          <span v-else-if="!ready" class="faint">模型加载中…</span>
        </div>
      </div>
    </section>

    <!-- 右：服务信息 -->
    <aside class="panel chat-side">
      <div class="panel-head">
        <span>服务信息</span>
        <span class="sub">会话 #{{ activeId ?? '—' }}</span>
      </div>

      <div class="side-block">
        <div class="side-title">当前会话</div>
        <div class="kv"><span class="k">消息数</span><span class="v">{{ messageCount }}</span></div>
        <div class="kv"><span class="k">状态</span>
          <span class="v">{{ busy ? '处理中' : '空闲' }}</span>
        </div>
      </div>

      <div class="side-block">
        <div class="side-title">本轮概况</div>
        <template v-if="lastRound && Object.keys(lastRound).length">
          <div class="kv"><span class="k">意图</span>
            <span class="v">{{ INTENT_LABEL[lastRound.intent] || lastRound.intent || '—' }}</span>
          </div>
          <div class="kv"><span class="k">检索</span>
            <span class="v">{{ lastRound.docs ?? '—' }} 条 / 最高 {{ lastRound.score ?? '—' }}</span>
          </div>
          <div v-if="lastRound.ticket" class="kv"><span class="k">工单</span>
            <span class="v mono">{{ lastRound.ticket }}</span>
          </div>
        </template>
        <div v-else class="faint" style="font-size: 12.5px">提一个问题后显示</div>
      </div>

      <div class="side-block">
        <div class="side-title">我的工单</div>
        <div v-if="!myTickets.length" class="faint" style="font-size: 12.5px">
          暂无工单。需要人工跟进时（投诉 / 退款 / 答不上来）会自动建单
        </div>
        <div v-for="t in myTickets.slice(0, 5)" :key="t.ticket_id" class="ticket-row">
          <div class="grow">
            <div class="mono" style="font-size: 11.5px">{{ t.ticket_id }}</div>
            <div class="faint" style="font-size: 11.5px">{{ t.category }}</div>
          </div>
          <span class="badge" :class="t.status === 'closed' ? 'badge-ok' : 'badge-warn'">
            {{ STATUS_LABEL[t.status] || t.status }}
          </span>
        </div>
      </div>

      <div class="side-block grow" style="overflow-y: auto">
        <div class="side-title">能力说明</div>
        <div class="faint" style="font-size: 12.5px; line-height: 1.9">
          · 产品问题：混合检索 + 重排，低于阈值直接拒答<br />
          · 发图片：自动识别故障灯 / 错误码 / 配件<br />
          · 答不上来：记录为未解决问题，回流运营看板<br />
          · 投诉 / 退款：触发人工审批，坐席通过后才建单<br />
          · 追问省略：自动结合上文补全指代
        </div>
      </div>
    </aside>
  </div>
</template>
