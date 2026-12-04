<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const POLL_MS = 5000

const summary = ref({ total: 0, online: 0, offline: 0, updated_at: null })
const nodes = ref([])
const alerts = ref([])
const notifiers = ref([])
const alertsEnabled = ref(true)
const loading = ref(true)
const error = ref(null)
const testing = ref(false)
const toast = ref(null)
let timer = null

const severityColor = {
  critical: 'text-red-400 border-red-500/40 bg-red-500/10',
  warning: 'text-amber-300 border-amber-500/40 bg-amber-500/10',
  info: 'text-sky-300 border-sky-500/40 bg-sky-500/10',
}
const severityDot = { critical: 'bg-red-500', warning: 'bg-amber-400', info: 'bg-sky-400' }

const onlineNodes = computed(() => nodes.value.filter((n) => n.online).length)
const maxDisk = (node) => {
  if (!node.disk || !node.disk.length) return null
  return node.disk.reduce((a, b) => (a.usage_percent >= b.usage_percent ? a : b))
}

function barColor(value) {
  if (value == null) return 'bg-slate-700'
  if (value >= 90) return 'bg-red-500'
  if (value >= 75) return 'bg-amber-400'
  return 'bg-emerald-500'
}

function fmtUptime(seconds) {
  if (!seconds && seconds !== 0) return '-'
  const d = Math.floor(seconds / 86400)
  const h = Math.floor((seconds % 86400) / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  if (d > 0) return `${d} 天 ${h} 小时`
  if (h > 0) return `${h} 小时 ${m} 分`
  return `${m} 分钟`
}

function fmtTime(iso) {
  if (!iso) return '-'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', { hour12: false })
}

function showToast(message, ok = true) {
  toast.value = { message, ok }
  setTimeout(() => (toast.value = null), 4000)
}

async function fetchStatus() {
  try {
    const res = await fetch('/api/status')
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const data = await res.json()
    summary.value = data.summary
    nodes.value = data.nodes
    alerts.value = data.alerts || []
    notifiers.value = data.notifiers || []
    alertsEnabled.value = data.alerts_enabled !== false
    error.value = null
  } catch (e) {
    error.value = e.message || 'network error'
  } finally {
    loading.value = false
  }
}

async function sendTest() {
  testing.value = true
  try {
    const res = await fetch('/api/alerts/test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
    const data = await res.json()
    const failed = (data.results || []).filter((r) => !r.ok)
    if (!data.sent) showToast('没有启用的通知渠道', false)
    else if (failed.length) showToast(`${failed.length} 个渠道失败：${failed.map((f) => f.channel).join(', ')}`, false)
    else showToast(`已发送到 ${data.sent} 个渠道`)
  } catch (e) {
    showToast(`测试失败：${e.message}`, false)
  } finally {
    testing.value = false
  }
}

function onVisibility() {
  if (document.hidden) {
    if (timer) clearInterval(timer)
    timer = null
  } else if (!timer) {
    fetchStatus()
    timer = setInterval(fetchStatus, POLL_MS)
  }
}

onMounted(() => {
  fetchStatus()
  timer = setInterval(fetchStatus, POLL_MS)
  document.addEventListener('visibilitychange', onVisibility)
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
  document.removeEventListener('visibilitychange', onVisibility)
})
</script>

<template>
  <div class="min-h-screen bg-slate-950 text-slate-200 p-6 font-sans">
    <div class="max-w-7xl mx-auto">
      <header class="flex flex-wrap justify-between items-end gap-4 mb-6">
        <div>
          <h1 class="text-2xl font-bold text-slate-100 font-mono tracking-tight">Edge Monitor</h1>
          <p class="text-xs text-slate-500 font-mono mt-1">
            {{ summary.total }} 节点 · {{ onlineNodes }} 在线 · 每 {{ POLL_MS / 1000 }} 秒刷新
            <span v-if="summary.updated_at"> · {{ fmtTime(summary.updated_at) }}</span>
          </p>
        </div>
        <div class="flex items-center gap-2 text-[11px] font-mono">
          <span class="px-2 py-1 rounded-md border border-slate-800 text-slate-400">mode: pull</span>
          <span v-if="alerts.length" class="px-2 py-1 rounded-md border border-red-500/40 text-red-300 bg-red-500/10">
            {{ alerts.length }} 条告警
          </span>
          <span v-else class="px-2 py-1 rounded-md border border-emerald-500/30 text-emerald-300 bg-emerald-500/10">
            运行正常
          </span>
          <span :class="error ? 'text-red-400' : 'text-emerald-400'" class="flex items-center gap-1">
            <span class="w-2 h-2 rounded-full" :class="error ? 'bg-red-500' : 'bg-emerald-500'"></span>
            {{ error ? '聚合端异常' : '已连接' }}
          </span>
        </div>
      </header>

      <!-- 告警横幅 -->
      <section v-if="alerts.length" class="mb-6 space-y-2">
        <div
          v-for="alert in alerts"
          :key="alert.node_id + alert.rule_id"
          class="flex flex-wrap items-center gap-2 text-xs font-mono rounded-lg border px-3 py-2"
          :class="severityColor[alert.severity] || severityColor.warning"
        >
          <span class="w-2 h-2 rounded-full animate-pulse" :class="severityDot[alert.severity] || severityDot.warning"></span>
          <b>{{ alert.rule_name }}</b>
          <span class="opacity-80">· {{ alert.node_id }}</span>
          <span class="opacity-60">{{ alert.metric }} {{ alert.op }} {{ alert.threshold }}</span>
          <span class="ml-auto opacity-60">since {{ fmtTime(alert.since) }}</span>
        </div>
      </section>

      <div v-if="loading" class="flex flex-col items-center justify-center py-24">
        <div class="w-10 h-10 border-4 border-slate-800 border-t-slate-500 rounded-full animate-spin mb-4"></div>
        <p class="text-slate-500 font-mono text-sm">正在连接聚合端…</p>
      </div>

      <div v-else class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
        <div
          v-for="node in nodes"
          :key="node.node_id"
          class="bg-slate-900/70 border border-slate-800 rounded-2xl p-5 transition-colors hover:border-slate-600"
        >
          <div class="flex justify-between items-start gap-2 mb-4">
            <div class="min-w-0">
              <h2 class="text-base font-semibold text-slate-100 truncate">{{ node.node_name }}</h2>
              <code class="text-[10px] text-slate-500 font-mono break-all">{{ node.node_id }}</code>
            </div>
            <span
              class="shrink-0 text-[10px] font-mono px-2 py-1 rounded-md border"
              :class="node.online ? 'text-emerald-300 border-emerald-500/30 bg-emerald-500/10' : 'text-slate-400 border-slate-700 bg-slate-800/60'"
            >
              {{ node.online ? `${node.latency_ms} ms` : 'offline' }}
            </span>
          </div>

          <template v-if="node.online">
            <div class="space-y-3">
              <div>
                <div class="flex justify-between text-[11px] font-mono mb-1">
                  <span class="text-slate-400">CPU</span>
                  <span class="text-slate-100">{{ node.cpu.usage_percent }}% · {{ node.cpu.cores }} 核</span>
                </div>
                <div class="h-1.5 w-full bg-slate-800 rounded-full overflow-hidden">
                  <div class="h-full transition-all duration-700" :class="barColor(node.cpu.usage_percent)" :style="{ width: (node.cpu.usage_percent || 0) + '%' }"></div>
                </div>
              </div>

              <div>
                <div class="flex justify-between text-[11px] font-mono mb-1">
                  <span class="text-slate-400">内存</span>
                  <span class="text-slate-100">{{ node.memory.usage_percent }}%</span>
                </div>
                <div class="h-1.5 w-full bg-slate-800 rounded-full overflow-hidden">
                  <div class="h-full transition-all duration-700" :class="barColor(node.memory.usage_percent)" :style="{ width: (node.memory.usage_percent || 0) + '%' }"></div>
                </div>
                <div class="mt-1 flex justify-between text-[10px] font-mono text-slate-500">
                  <span>{{ node.memory.used_gb }} / {{ node.memory.total_gb }} GB</span>
                  <span v-if="node.cpu.load1 != null">load {{ node.cpu.load1 }}</span>
                </div>
              </div>

              <div v-if="maxDisk(node)">
                <div class="flex justify-between text-[11px] font-mono mb-1">
                  <span class="text-slate-400">磁盘 {{ maxDisk(node).mountpoint }}</span>
                  <span class="text-slate-100">{{ maxDisk(node).usage_percent }}%</span>
                </div>
                <div class="h-1.5 w-full bg-slate-800 rounded-full overflow-hidden">
                  <div class="h-full transition-all duration-700" :class="barColor(maxDisk(node).usage_percent)" :style="{ width: maxDisk(node).usage_percent + '%' }"></div>
                </div>
                <div class="mt-1 flex justify-between text-[10px] font-mono text-slate-500">
                  <span>{{ maxDisk(node).used_gb }} / {{ maxDisk(node).total_gb }} GB</span>
                  <span>{{ node.disk.length }} 个分区</span>
                </div>
              </div>
            </div>

            <div class="mt-4 pt-3 border-t border-slate-800 flex flex-wrap gap-x-4 gap-y-1 text-[10px] font-mono text-slate-500">
              <span class="truncate max-w-[60%]">{{ node.system.hostname || node.node_id }}</span>
              <span>uptime {{ fmtUptime(node.system.uptime_seconds) }}</span>
            </div>
          </template>

          <div v-else class="h-32 flex flex-col justify-center text-[11px] font-mono text-slate-500 border border-dashed border-slate-800 rounded-xl px-3">
            <div class="text-slate-400">无法连接</div>
            <div class="mt-1 break-all">{{ node.error || 'timeout' }}</div>
          </div>
        </div>
      </div>

      <footer class="mt-8 flex flex-wrap items-center justify-between gap-3 text-[11px] font-mono text-slate-500">
        <div class="flex flex-wrap items-center gap-2">
          <span>通知：</span>
          <span v-if="!notifiers.length" class="text-slate-600">未配置</span>
          <span
            v-for="n in notifiers"
            :key="n.name"
            class="px-2 py-0.5 rounded border"
            :class="n.enabled ? 'text-sky-300 border-sky-500/30' : 'text-slate-600 border-slate-800'"
          >{{ n.name }}</span>
          <span v-if="!alertsEnabled" class="text-amber-400/80">告警已关闭</span>
        </div>
        <button
          v-if="notifiers.some((n) => n.enabled)"
          class="px-3 py-1 rounded-md border border-slate-700 hover:border-slate-500 hover:text-slate-300 transition-colors disabled:opacity-50"
          :disabled="testing"
          @click="sendTest"
        >
          {{ testing ? '发送中…' : '发送测试通知' }}
        </button>
        <span class="text-slate-600">PULL via FastAPI aggregator</span>
      </footer>

      <transition name="fade">
        <div
          v-if="toast"
          class="fixed bottom-6 right-6 px-4 py-2 rounded-lg text-xs font-mono border shadow-lg"
          :class="toast.ok ? 'bg-emerald-500/10 border-emerald-500/40 text-emerald-200' : 'bg-red-500/10 border-red-500/40 text-red-200'"
        >
          {{ toast.message }}
        </div>
      </transition>
    </div>
  </div>
</template>

<style>
body {
  cursor: default;
}
.fade-enter-active,
.fade-leave-active {
  transition: opacity 0.2s ease;
}
.fade-enter-from,
.fade-leave-to {
  opacity: 0;
}
</style>
