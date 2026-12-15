<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { useTaskStore } from '../stores/tasks'
import { versionAPI } from '../api'

const router = useRouter()
const route = useRoute()
const auth = useAuthStore()
const store = useTaskStore()
const appVersion = ref('')

const nav = [
  { label: '下载任务', path: '/downloads', icon: 'down' },
  { label: '已完成', path: '/completed', icon: 'done' },
  { label: '文件', path: '/files', icon: 'files' },
  { label: '共享', path: '/share', icon: 'share' },
  { label: '设置', path: '/settings', icon: 'settings' },
  { label: '密码', path: '/change-password', icon: 'key' },
  { label: '关于', path: '/about', icon: 'info' },
]

const pageTitle = computed(() => route.meta.title || 'EasyNAS')
const activeCount = computed(() => store.activeTasks.length)
const seedingCount = computed(() => store.seedingTasks.length)
const completedCount = computed(() => store.completedTasks.length)

const downSpeed = computed(() => store.tasks.reduce((sum, t) => sum + (Number(t.speed) || 0), 0))
const upSpeed = computed(() => store.tasks.reduce((sum, t) => sum + (Number(t.uploadSpeed) || 0), 0))

const uploadCap = computed(() => Number(store.bandwidth.uploadLimit) || 0)
const downloadCap = computed(() => Number(store.bandwidth.downloadLimit) || 0)

function formatCap(bytes) {
  if (!bytes) return ''
  const units = ['B/s', 'KB/s', 'MB/s', 'GB/s']
  let i = 0
  let n = bytes
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`
}

function formatSpeed(bytes) {
  if (!bytes) return '0 B/s'
  const units = ['B/s', 'KB/s', 'MB/s', 'GB/s']
  let i = 0
  let n = bytes
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`
}

let pollInterval = null
onMounted(() => {
  store.fetchTasks()
  store.fetchSettings()
  store.fetchBandwidth()
  versionAPI.get()
    .then(res => { appVersion.value = res.data.version })
    .catch(() => { /* version is optional */ })
  pollInterval = setInterval(() => {
    store.fetchTasks()
    store.fetchBandwidth()
  }, 2000)
})
onUnmounted(() => {
  if (pollInterval) clearInterval(pollInterval)
})

router.afterEach(() => store.clearSelection())

async function handleLogout() {
  await auth.logout()
  router.push('/login')
}
</script>

<template>
  <div class="shell">
    <aside class="sider">
      <div class="brand">
        <span class="mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <rect x="3" y="3" width="18" height="7" rx="1.5"/>
            <rect x="3" y="14" width="18" height="7" rx="1.5"/>
            <path d="M7 6.5h.01M7 17.5h.01" stroke-linecap="round"/>
          </svg>
        </span>
        <span>
          <strong>EasyNAS</strong>
          <em>家庭存储</em>
        </span>
      </div>

      <nav class="nav">
        <router-link
          v-for="item in nav"
          :key="item.path"
          :to="item.path"
          class="nav-item"
          :class="{ active: route.path === item.path }"
        >
          <svg v-if="item.icon === 'down'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M12 4v11"/><path d="M7 11l5 5 5-5"/><path d="M5 20h14"/>
          </svg>
          <svg v-else-if="item.icon === 'done'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <circle cx="12" cy="12" r="8"/><path d="M8.5 12.5l2.5 2.5 4.5-5"/>
          </svg>
          <svg v-else-if="item.icon === 'files'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M4 7.5A2.5 2.5 0 0 1 6.5 5H10l2 2h5.5A2.5 2.5 0 0 1 20 9.5v7A2.5 2.5 0 0 1 17.5 19h-11A2.5 2.5 0 0 1 4 16.5v-9z"/>
          </svg>
          <svg v-else-if="item.icon === 'share'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <circle cx="6" cy="12" r="2.2"/><circle cx="17" cy="6.5" r="2.2"/><circle cx="17" cy="17.5" r="2.2"/>
            <path d="M8 11.2l7-3.6M8 12.8l7 3.6"/>
          </svg>
          <svg v-else-if="item.icon === 'settings'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <circle cx="12" cy="12" r="3"/><path d="M12 3.5v2.2M12 18.3v2.2M3.5 12h2.2M18.3 12h2.2M6 6l1.6 1.6M16.4 16.4L18 18M18 6l-1.6 1.6M7.6 16.4L6 18"/>
          </svg>
          <svg v-else-if="item.icon === 'info'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5" stroke-linecap="round"/>
            <circle cx="12" cy="7.8" r="1" fill="currentColor" stroke="none"/>
          </svg>
          <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <circle cx="8" cy="15" r="3.2"/><path d="M11 15h8.5v-2.2a2 2 0 0 0-2-2H14"/><path d="M17.5 10.8V9"/>
          </svg>
          <span>{{ item.label }}</span>
          <em v-if="item.path === '/downloads' && activeCount" class="badge" :class="{ warn: seedingCount }">{{ activeCount }}</em>
          <em v-else-if="item.path === '/completed' && completedCount" class="badge quiet">{{ completedCount }}</em>
        </router-link>
      </nav>

      <div class="sider-foot">
        <span class="who">admin</span>
        <span class="ver" v-if="appVersion">v{{ appVersion }}</span>
        <button type="button" @click="handleLogout">退出</button>
      </div>
    </aside>

    <div class="main">
      <header class="topbar">
        <div>
          <h1>{{ pageTitle }}</h1>
          <p v-if="seedingCount">{{ seedingCount }} 个任务仍在做种，点「完成」后即可使用</p>
        </div>
        <div class="meters">
          <span :title="downloadCap ? `当前限速 ${formatCap(downloadCap)}` : '下载不限速'">
            <i class="down"></i>下载 {{ formatSpeed(downSpeed) }}
            <em v-if="downloadCap" class="cap">{{ formatCap(downloadCap) }}</em>
          </span>
          <span :title="uploadCap ? `当前限速 ${formatCap(uploadCap)}` : '上传不限速'">
            <i class="up"></i>上传 {{ formatSpeed(upSpeed) }}
            <em v-if="uploadCap" class="cap">{{ formatCap(uploadCap) }}</em>
          </span>
        </div>
      </header>
      <main class="stage">
        <router-view />
      </main>
    </div>
  </div>
</template>

<style scoped>
.shell {
  height: 100vh;
  display: flex;
  background:
    radial-gradient(900px 420px at 100% -10%, rgba(14, 124, 102, 0.08), transparent 60%),
    var(--bg);
  color: var(--fg);
}

.sider {
  width: 228px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  background: linear-gradient(180deg, var(--ink) 0%, #0e1a24 100%);
  color: var(--ink-text);
  padding: 18px 12px 14px;
}

.brand {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 4px 10px 18px;
}
.mark {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  background: #1e8f78;
  color: white;
  box-shadow: inset 0 0 0 1px rgba(255,255,255,0.16);
}
.mark svg { width: 20px; height: 20px; }
.brand strong {
  display: block;
  font-size: 15px;
  letter-spacing: 0.02em;
}
.brand em {
  display: block;
  margin-top: 1px;
  font-style: normal;
  font-size: 11px;
  color: var(--ink-muted);
  letter-spacing: 0.12em;
}

.nav {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  height: 40px;
  padding: 0 12px;
  border-radius: 9px;
  color: #c5d2de;
  text-decoration: none;
  font-size: 13.5px;
}
.nav-item svg { width: 17px; height: 17px; flex-shrink: 0; opacity: 0.85; }
.nav-item:hover { background: rgba(255,255,255,0.05); color: white; }
.nav-item.active {
  background: rgba(30, 143, 120, 0.22);
  color: white;
  box-shadow: inset 0 0 0 1px rgba(94, 201, 176, 0.28);
}
.badge {
  margin-left: auto;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 99px;
  background: #1e8f78;
  color: white;
  font-style: normal;
  font-size: 11px;
  line-height: 18px;
  text-align: center;
  font-variant-numeric: tabular-nums;
}
.badge.warn { background: #c4842a; }
.badge.quiet { background: rgba(255,255,255,0.12); }

.sider-foot {
  margin-top: auto;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 10px 2px;
  border-top: 1px solid var(--ink-line);
  color: var(--ink-muted);
  font-size: 12px;
}
.sider-foot button {
  border: 0;
  background: transparent;
  color: #d5e0ea;
  cursor: pointer;
  font-size: 12px;
  padding: 4px 8px;
  border-radius: 6px;
}
.sider-foot button:hover { background: rgba(255,255,255,0.06); }
.ver {
  font-size: 11px;
  color: var(--ink-muted);
  font-variant-numeric: tabular-nums;
  margin-left: auto;
  margin-right: 6px;
}

.main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}
.topbar {
  height: 72px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 28px;
  border-bottom: 1px solid rgba(19, 32, 44, 0.06);
}
.topbar h1 {
  margin: 0;
  font-size: 18px;
  font-weight: 640;
  letter-spacing: -0.02em;
}
.topbar p {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--warning);
}
.meters {
  display: flex;
  gap: 16px;
  font-variant-numeric: tabular-nums;
  font-size: 13px;
  color: var(--muted);
}
.meters span { display: flex; align-items: center; gap: 7px; }
.meters i {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  display: inline-block;
}
.meters .down { background: var(--accent); }
.meters .up { background: #c4842a; }
.cap {
  font-style: normal;
  font-size: 11px;
  color: var(--warning);
  background: rgba(184, 110, 0, 0.1);
  border-radius: 4px;
  padding: 1px 5px;
}

.stage {
  flex: 1;
  min-height: 0;
  padding: 18px 28px 24px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
</style>
