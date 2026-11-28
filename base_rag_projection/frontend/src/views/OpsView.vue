<!-- 运营看板
     数据来源：request_traces（机器指标）+ no_answer_questions/tickets（原文聚类）
     这一页回答四个问题：效果好不好、卡在哪、该补什么、钱花在哪 -->
<script setup>
import { computed, onMounted, ref } from 'vue'

import { api } from '../api'
import { toast } from '../store'
import { fmtMs, fmtNum, fmtPct, shortDate } from '../utils'
import KpiCard from '../components/KpiCard.vue'
import TrendChart from '../components/TrendChart.vue'

const days = ref(7)
const loading = ref(true)
const overview = ref(null)
const trend = ref([])
const topics = ref([])
const gaps = ref([])
const keywords = ref([])
const traces = ref([])
const showTraces = ref(false)

// 知识库维护（运营职责：看补漏清单 → 补文档）。
// 权限上 /ops/document/* 已收紧为 require_operator，所以入口放在运营看板，不在坐席工作台。
const kbFiles = ref([])
const kbBusy = ref(false)
const kbFileRef = ref(null)

// 接口返回绝对路径，界面只显示文件名，完整路径放 title
function baseName(path) {
  return String(path || '').split(/[\\/]/).filter(Boolean).pop() || path
}

async function loadKbFiles() {
  try {
    const data = await api.kbFiles()
    kbFiles.value = data?.all_stored_file_path || []
  } catch (e) {
    if (e.status !== 401) toast(e.message || '文件列表加载失败', 'err')
  }
}

async function scanKb() {
  if (kbBusy.value) return
  kbBusy.value = true
  try {
    const res = await api.ingest()
    toast(res?.message || '知识库已扫描', 'ok')
    await loadKbFiles()
  } catch (e) {
    if (e.status !== 401) toast(e.message || '入库失败', 'err')
  } finally {
    kbBusy.value = false
  }
}

async function onKbUpload(ev) {
  const file = ev.target.files?.[0]
  ev.target.value = ''
  if (!file || kbBusy.value) return
  kbBusy.value = true
  try {
    const res = await api.upload(file)
    toast(res?.message ? `${res.message}：${res.filename}` : '上传成功', 'ok')
    await loadKbFiles()
  } catch (e) {
    if (e.status !== 401) toast(e.message || '上传失败', 'err')
  } finally {
    kbBusy.value = false
  }
}

const INTENT_LABEL = {
  qa: '产品咨询', complaint: '投诉', refund: '退款', escalate: '转人工',
  order_query: '订单查询', chitchat: '闲聊',
}

const totalIntent = computed(() =>
  (overview.value?.by_intent || []).reduce((sum, x) => sum + x.count, 0)
)

const intentBars = computed(() =>
  (overview.value?.by_intent || []).map((x) => ({
    ...x,
    label: INTENT_LABEL[x.intent] || x.intent || '未知',
    pct: totalIntent.value ? x.count / totalIntent.value : 0,
  }))
)

async function load() {
  loading.value = true
  try {
    const [ov, tr, tu, kg, kw, tc] = await Promise.all([
      api.overview(days.value),
      api.trend(days.value),
      api.topUnresolved(days.value, 5),
      api.kbGaps(days.value, 8),
      api.keywords(days.value, 10),
      api.traces(20),
    ])
    overview.value = ov
    trend.value = tr?.points || []
    topics.value = tu?.topics || []
    gaps.value = kg?.items || []
    keywords.value = kw?.keywords || []
    traces.value = tc?.traces || []
    await loadKbFiles()
  } catch (e) {
    if (e.status !== 401) toast(e.message || '看板数据加载失败', 'err')
  } finally {
    loading.value = false
  }
}

function switchDays(d) {
  if (days.value === d) return
  days.value = d
  load()
}

/** 把补漏清单复制成可粘贴到需求文档的纯文本 */
async function copyGaps() {
  if (!gaps.value.length) return
  const lines = gaps.value.map(
    (g) => `${g.rank}. [${g.priority}] ${g.topic}（${g.count} 次）\n   ${g.action}`
  )
  const text = `知识库补漏清单（近 ${days.value} 天）\n\n${lines.join('\n\n')}`
  try {
    await navigator.clipboard.writeText(text)
    toast('补漏清单已复制', 'ok')
  } catch {
    toast('复制失败，请手动选择文本', 'warn')
  }
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="ops-head">
      <div>
        <h1>运营看板</h1>
        <p>服务效果、知识缺口与成本一览（数据来自请求轨迹与未解决问题）</p>
      </div>
      <div class="row">
        <div class="seg">
          <button :class="{ active: days === 7 }" @click="switchDays(7)">近 7 天</button>
          <button :class="{ active: days === 14 }" @click="switchDays(14)">近 14 天</button>
          <button :class="{ active: days === 30 }" @click="switchDays(30)">近 30 天</button>
        </div>
        <button class="btn btn-sm" :disabled="loading" @click="load">
          {{ loading ? '加载中…' : '刷新' }}
        </button>
      </div>
    </div>

    <!-- 加载骨架 -->
    <div v-if="loading && !overview" class="kpi-grid">
      <div v-for="i in 8" :key="i" class="kpi">
        <div class="skeleton" style="height: 12px; width: 60%"></div>
        <div class="skeleton" style="height: 28px; width: 40%; margin-top: 10px"></div>
      </div>
    </div>

    <template v-else-if="overview">
      <!-- KPI -->
      <div class="kpi-grid">
        <KpiCard
          label="请求总量" :value="overview.total_requests" icon="📨"
          :foot="`统计窗口 ${overview.days} 天`"
        />
        <KpiCard
          label="自助解决率" :value="fmtPct(overview.self_service_rate)" icon="🤖" tone="ok"
          :foot="`转人工 ${overview.escalated} 次`"
        />
        <KpiCard
          label="转人工率" :value="fmtPct(overview.escalation_rate)" icon="👤"
          :tone="overview.escalation_rate > 0.4 ? 'warn' : ''"
          :foot="`共 ${overview.escalated} 次转人工`"
        />
        <KpiCard
          label="未解决率" :value="fmtPct(overview.unresolved_rate)" icon="🕳️"
          :tone="overview.unresolved_rate > 0.25 ? 'danger' : ''"
          :foot="`知识缺口 ${overview.unresolved} 条`"
        />
        <KpiCard
          label="工单数" :value="overview.tickets" icon="🎫"
          :foot="`审批挂起 ${overview.interrupted} 次`"
        />
        <KpiCard
          label="P95 延迟" :value="fmtMs(overview.p95_latency_ms)" icon="⏱️"
          :foot="`平均 ${fmtMs(overview.avg_latency_ms)}`"
        />
        <KpiCard
          label="Token 消耗" :value="fmtNum(overview.tokens_in + overview.tokens_out)" icon="🪙"
          :foot="`入 ${fmtNum(overview.tokens_in)} / 出 ${fmtNum(overview.tokens_out)}`"
        />
        <KpiCard
          label="用户满意度" :value="overview.satisfaction_rate === null ? '—' : fmtPct(overview.satisfaction_rate)"
          icon="⭐" :tone="overview.satisfaction_rate && overview.satisfaction_rate > 0.8 ? 'ok' : ''"
          :foot="`好评 ${overview.feedback_good} / 差评 ${overview.feedback_bad}`"
        />
      </div>

      <div class="ops-grid">
        <!-- 左列 -->
        <div class="col" style="gap: 14px">
          <div class="card card-pad">
            <div class="section-title">
              <h2>请求与转人工趋势</h2>
              <span class="sub">柱子 = 请求数，折线 = 转人工率</span>
            </div>
            <TrendChart :points="trend" />
          </div>

          <div class="card card-pad">
            <div class="section-title">
              <h2>Top 5 未解决问题</h2>
              <span class="sub">按关键词聚类，含未解决问题与工单</span>
            </div>

            <div v-if="!topics.length" class="empty">
              <span class="emoji">🎉</span>这个窗口内没有未解决问题
            </div>

            <div v-for="(t, i) in topics" :key="i" class="rank-item">
              <div class="rank-no">{{ i + 1 }}</div>
              <div class="rank-main">
                <div class="rank-title">{{ t.topic }}</div>
                <div class="rank-meta">
                  关键词：{{ t.keywords.join('、') }}
                  <span v-if="Object.keys(t.sources || {}).length">
                    ｜来源：{{ Object.entries(t.sources).map(([k, v]) => `${k === 'ticket' ? '工单' : '未解决'} ${v}`).join(' / ') }}
                  </span>
                </div>
                <div class="rank-examples">
                  <div v-for="(ex, j) in t.examples.slice(0, 2)" :key="j">· {{ ex }}</div>
                </div>
              </div>
              <div class="rank-count">{{ t.count }} 次</div>
            </div>
          </div>

          <!-- 请求轨迹（排障） -->
          <div class="card card-pad">
            <div class="section-title">
              <h2>最近请求轨迹</h2>
              <button class="btn btn-sm" @click="showTraces = !showTraces">
                {{ showTraces ? '收起' : '展开' }}
              </button>
            </div>

            <div v-if="showTraces">
              <div v-if="!traces.length" class="empty">暂无轨迹</div>
              <table v-else class="table">
                <thead>
                  <tr>
                    <th>时间</th><th>意图</th><th>检索</th><th>最高分</th>
                    <th>重试</th><th>转人工</th><th>延迟</th><th>Token</th><th>问题</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="t in traces" :key="t.trace_id">
                    <td class="faint nowrap">{{ shortDate(t.created_at) }}</td>
                    <td><span class="badge">{{ INTENT_LABEL[t.intent] || t.intent || '-' }}</span></td>
                    <td>{{ t.retrieval_count }}</td>
                    <td class="mono">{{ t.top_score != null ? Number(t.top_score).toFixed(3) : '—' }}</td>
                    <td>{{ t.retry_count }}</td>
                    <td>
                      <span class="badge" :class="t.escalated ? 'badge-warn' : 'badge-ok'">
                        {{ t.escalated ? '是' : '否' }}
                      </span>
                    </td>
                    <td class="nowrap">{{ fmtMs(t.latency_ms) }}</td>
                    <td class="mono nowrap">{{ t.tokens_in }}/{{ t.tokens_out }}</td>
                    <td style="max-width: 260px">{{ (t.question || '').slice(0, 40) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-else class="faint" style="font-size: 12.5px">
              用于排障：每次请求走了哪些节点、检索命中几条、花了多少 token
            </div>
          </div>
        </div>

        <!-- 右列 -->
        <div class="col" style="gap: 14px">
          <div class="card card-pad">
            <div class="section-title">
              <h2>知识库补漏清单</h2>
              <button class="btn btn-sm" :disabled="!gaps.length" @click="copyGaps">复制</button>
            </div>

            <div v-if="!gaps.length" class="empty">
              <span class="emoji">📚</span>暂无需要补充的内容
            </div>

            <div v-for="g in gaps" :key="g.rank" class="gap-item">
              <div class="gap-head">
                <span class="badge"
                  :class="g.priority === 'high' ? 'badge-danger' : g.priority === 'medium' ? 'badge-warn' : ''">
                  {{ g.priority === 'high' ? '高优先' : g.priority === 'medium' ? '中优先' : '低优先' }}
                </span>
                <b style="font-size: 13.5px">{{ g.topic }}</b>
                <span class="faint" style="font-size: 12px">{{ g.count }} 次</span>
              </div>
              <div class="gap-action">{{ g.action }}</div>
            </div>
          </div>

          <div class="card card-pad">
            <div class="section-title">
              <h2>高频关键词</h2>
              <span class="sub">未解决问题里最常出现的词</span>
            </div>
            <div v-if="!keywords.length" class="empty">暂无数据</div>
            <div v-else class="chips">
              <span v-for="k in keywords" :key="k.word" class="badge badge-brand" style="height: 26px">
                {{ k.word }}<span class="chip-count">{{ k.count }}</span>
              </span>
            </div>
          </div>

          <div class="card card-pad">
            <div class="section-title">
              <h2>意图分布</h2>
              <span class="sub">共 {{ totalIntent }} 次</span>
            </div>
            <div v-if="!intentBars.length" class="empty">暂无数据</div>
            <div v-for="it in intentBars" :key="it.intent" style="margin-bottom: 10px">
              <div class="row" style="justify-content: space-between; font-size: 12.5px">
                <span>{{ it.label }}</span>
                <span class="faint">{{ it.count }} · {{ fmtPct(it.pct, 0) }}</span>
              </div>
              <div style="height: 6px; background: var(--line-2); border-radius: 999px; margin-top: 4px">
                <div
                  style="height: 6px; border-radius: 999px; background: var(--brand)"
                  :style="{ width: Math.max(it.pct * 100, 2) + '%' }"
                ></div>
              </div>
            </div>
          </div>

          <div class="card card-pad">
            <div class="section-title">
              <h2>知识库维护</h2>
              <span class="sub">已入库 {{ kbFiles.length }} 个文件</span>
            </div>
            <div class="gap-action" style="margin-bottom: 12px">
              知识库是所有用户共享的"事实来源"，只给内部维护：任何人都能上传，
              等于能往 AI 嘴里塞话（比如一份"退款无需审核"的假文档）。
            </div>
            <div class="row wrap" style="margin-bottom: 12px">
              <button class="btn btn-sm btn-primary" :disabled="kbBusy" @click="scanKb">
                {{ kbBusy ? '处理中…' : '扫描 data 目录并入库' }}
              </button>
              <button class="btn btn-sm" :disabled="kbBusy" @click="kbFileRef.click()">
                上传文档（PDF / TXT / MD）
              </button>
              <input
                ref="kbFileRef"
                type="file"
                accept=".pdf,.txt,.md"
                hidden
                @change="onKbUpload"
              />
              <span class="faint" style="font-size: 12.5px">单文件 ≤ 20MB；上传后自动重建 BM25 索引</span>
            </div>
            <div v-if="!kbFiles.length" class="empty" style="padding: 16px">
              还没有入库文件。把产品手册放进 <code class="mono">backend/data/</code>，再点"扫描目录"
            </div>
            <ul v-else style="list-style: none; padding: 0; margin: 0">
              <li
                v-for="f in kbFiles"
                :key="f"
                class="mono"
                :title="f"
                style="font-size: 12px; padding: 6px 0; border-bottom: 1px dashed var(--line-2)"
              >{{ baseName(f) }}</li>
            </ul>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>
