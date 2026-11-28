<!-- 我的订单：展示当前登录用户的订单列表
     数据来源 GET /order/get_orders，后端按 token 里的 user_id 过滤，
     前端拿不到也传不了别人的 user_id —— 越权在接口层就已经被挡住了。 -->
<script setup>
import { computed, onMounted, ref } from 'vue'

import { api } from '../api'
import { toast } from '../store'
import { shortDate } from '../utils'
import KpiCard from '../components/KpiCard.vue'

const orders = ref([])
const loading = ref(false)
const creating = ref(false)
const filter = ref('all')

// 状态码 → 中文 + 徽章配色（与后端 modules/order/tools.py 的 _STATUS_TEXT 保持一致）
const STATUS = {
  pending_payment: { label: '待支付', cls: 'badge-warn' },
  paid: { label: '已支付', cls: 'badge-brand' },
  shipped: { label: '已发货', cls: 'badge-brand' },
  completed: { label: '已完成', cls: 'badge-ok' },
  cancelled: { label: '已取消', cls: '' },
  refunding: { label: '退款中', cls: 'badge-warn' },
  refunded: { label: '已退款', cls: 'badge-danger' },
}

function statusLabel(status) {
  return STATUS[status]?.label || status
}

function statusClass(status) {
  return STATUS[status]?.cls || ''
}

// 筛选标签只列出数据里真实出现的状态，避免出现一排点进去永远是空的选项
const filters = computed(() => {
  const counts = {}
  for (const o of orders.value) counts[o.status] = (counts[o.status] || 0) + 1
  return [
    { key: 'all', label: '全部', count: orders.value.length },
    ...Object.keys(counts).map((key) => ({
      key,
      label: statusLabel(key),
      count: counts[key],
    })),
  ]
})

const visible = computed(() =>
  filter.value === 'all'
    ? orders.value
    : orders.value.filter((o) => o.status === filter.value)
)

const totalAmount = computed(() =>
  orders.value.reduce((sum, o) => sum + Number(o.total || 0), 0)
)

function money(value) {
  return Number(value || 0).toFixed(2)
}

async function load() {
  loading.value = true
  try {
    const data = await api.orders()
    orders.value = data?.list_orders || []
  } catch (e) {
    // 401 已由全局处理器跳登录，这里只提示业务错误
    if (e.status !== 401) toast(e.message || '订单加载失败', 'err')
  } finally {
    loading.value = false
  }
}

onMounted(load)

/** 演示下单：后端随机生成一笔属于当前用户的订单，成功后重新拉列表 */
async function createMock() {
  if (creating.value) return
  creating.value = true
  try {
    const res = await api.mockOrder()
    toast(res?.message || '已生成演示订单', 'ok')
    // 新订单大概率是待支付/已支付，切回"全部"，否则停在某个筛选下会以为没下单成功
    filter.value = 'all'
    await load()
  } catch (e) {
    if (e.status !== 401) toast(e.message || '下单失败', 'err')
  } finally {
    creating.value = false
  }
}
</script>

<template>
  <div class="page">
    <div class="ops-head">
      <div>
        <h1>我的订单</h1>
        <p>这里只显示当前账号名下的订单；售后问题可直接在对话页把订单号发给客服</p>
      </div>
      <div class="row">
        <button class="btn btn-sm btn-primary" :disabled="creating" @click="createMock">
          {{ creating ? '下单中…' : '🎲 下一单（演示）' }}
        </button>
        <button class="btn btn-sm" :disabled="loading" @click="load">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>

    <div class="kpi-grid" style="margin-bottom: 16px">
      <KpiCard label="订单总数" :value="orders.length" suffix="笔" icon="📦" />
      <KpiCard
        label="订单总金额"
        :value="money(totalAmount)"
        suffix="元"
        icon="💰"
        foot="含全部状态，仅供参考"
      />
      <KpiCard
        label="物流中"
        :value="orders.filter((o) => o.status === 'shipped').length"
        suffix="笔"
        icon="🚚"
        tone="warn"
        foot="已发货、运输中的订单"
      />
    </div>

    <div class="card">
      <div class="card-pad">
        <div class="section-title">
          <h2>订单列表</h2>
          <div class="seg">
            <button
              v-for="f in filters"
              :key="f.key"
              :class="{ active: filter === f.key }"
              @click="filter = f.key"
            >
              {{ f.label }} <span v-if="f.count" class="faint" style="font-size: 11.5px">{{ f.count }}</span>
            </button>
          </div>
        </div>

        <div v-if="!visible.length && !loading" class="empty">
          <span class="emoji">📦</span>
          {{ orders.length ? '当前筛选下没有订单' : '还没有订单记录' }}
        </div>

        <div v-else style="overflow-x: auto">
          <table class="table">
            <thead>
              <tr>
                <th>订单号</th>
                <th>商品</th>
                <th style="text-align: right">单价</th>
                <th style="text-align: right">数量</th>
                <th style="text-align: right">金额</th>
                <th>状态</th>
                <th>物流单号</th>
                <th>下单时间</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="o in visible" :key="o.order_no">
                <td class="mono nowrap">{{ o.order_no }}</td>
                <td>{{ o.product_name }}</td>
                <td class="mono nowrap" style="text-align: right">¥{{ money(o.price) }}</td>
                <td class="nowrap" style="text-align: right">{{ o.quantity }}</td>
                <td class="mono nowrap" style="text-align: right">¥{{ money(o.total) }}</td>
                <td class="nowrap">
                  <span class="badge" :class="statusClass(o.status)">{{ statusLabel(o.status) }}</span>
                </td>
                <td class="mono nowrap">{{ o.tracking_no || '—' }}</td>
                <td class="faint nowrap">{{ shortDate(o.created_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>
