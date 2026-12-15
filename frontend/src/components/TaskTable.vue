<script setup>
import { computed, ref } from 'vue'
import { useTaskStore } from '../stores/tasks'
import ConfirmDialog from './ConfirmDialog.vue'

const props = defineProps({
  tasks: { type: Array, default: () => [] },
  showCompletedActions: { type: Boolean, default: false },
})

const emit = defineEmits(['finish-error'])
const store = useTaskStore()
const deleteDialogRef = ref(null)
const finishing = ref(new Set())

const allChecked = computed(() =>
  props.tasks.length > 0 && props.tasks.every(t => store.selectedIds.has(t.id))
)

function formatSize(bytes) {
  if (!bytes || bytes === 0) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let n = bytes
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return `${n.toFixed(n >= 10 || i === 0 ? 0 : 1)} ${units[i]}`
}

function formatSpeed(bytesPerSec) {
  if (!bytesPerSec) return ''
  return `${formatSize(bytesPerSec)}/s`
}

function formatEta(task) {
  if (task.status === 'seeding') return '做种中'
  if (task.status === 'completed' || props.showCompletedActions) return formatCompletedTime(task.completedAt)
  const remain = (task.totalSize || 0) - (task.downloaded || 0)
  if (remain <= 0 || !task.speed) return '—'
  const seconds = Math.ceil(remain / task.speed)
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  if (h > 48) return `${Math.floor(h / 24)} 天`
  if (h > 0) return `${h} 小时 ${m} 分`
  if (m > 0) return `${m} 分`
  return `${seconds} 秒`
}

function formatCompletedTime(timestamp) {
  if (!timestamp) return '—'
  const date = new Date(timestamp * 1000)
  const p = (n) => String(n).padStart(2, '0')
  return `${p(date.getMonth() + 1)}-${p(date.getDate())} ${p(date.getHours())}:${p(date.getMinutes())}`
}

function statusText(status) {
  return {
    downloading: '下载中',
    active: '下载中',
    paused: '已暂停',
    completed: '已完成',
    failed: '失败',
    error: '失败',
    idle: '排队',
    seeding: '做种中',
  }[status] || status
}

function canFinish(task) {
  if (task.status === 'seeding') return true
  return ['bt', 'magnet'].includes(task.type)
    && (task.progress || 0) >= 100
    && !['completed', 'failed', 'paused'].includes(task.status)
}

function typeText(type) {
  return { bt: 'BT', magnet: '磁力', http: 'HTTP', ftp: 'FTP' }[type] || (type || '').toUpperCase()
}

function handleSelectAll(e) {
  if (e.target.checked) store.selectAll(props.tasks)
  else store.clearSelection()
}

async function handleDelete(taskId) {
  if (!store.settings.deleteConfirm) {
    store.removeTask(taskId)
    return
  }
  const result = await deleteDialogRef.value.show('确定要删除这个任务吗？')
  if (!result.confirmed) return
  if (result.dontAskAgain) store.updateSettings({ deleteConfirm: false })
  store.removeTask(taskId)
}

async function handleFinish(task) {
  if (finishing.value.has(task.id)) return
  finishing.value = new Set([...finishing.value, task.id])
  try {
    await store.finishTask(task.id)
  } catch (e) {
    emit('finish-error', e.response?.data?.error || '停止做种失败')
  } finally {
    const next = new Set(finishing.value)
    next.delete(task.id)
    finishing.value = next
  }
}
</script>

<template>
  <div class="list" v-if="tasks.length">
    <div class="head">
      <label class="check">
        <input type="checkbox" :checked="allChecked" @change="handleSelectAll" />
        <span>全选</span>
      </label>
      <span>任务</span>
      <span>进度</span>
      <span>状态</span>
      <span>{{ showCompletedActions ? '完成时间' : '剩余' }}</span>
      <span>操作</span>
    </div>

    <article v-for="task in tasks" :key="task.id" class="row" :class="{ on: store.selectedIds.has(task.id) }">
      <label class="check">
        <input type="checkbox" :checked="store.selectedIds.has(task.id)" @change="store.toggleSelect(task.id)" />
      </label>

      <div class="identity">
        <div class="title-line">
          <span class="type">{{ typeText(task.type) }}</span>
          <h3 :title="task.name">{{ task.name || '未命名' }}</h3>
        </div>
        <p class="url" :title="task.url">{{ task.url }}</p>
        <p class="meta">
          <span>{{ formatSize(task.downloaded) }} / {{ formatSize(task.totalSize) }}</span>
          <span v-if="task.speed > 0" class="dl">↓ {{ formatSpeed(task.speed) }}</span>
          <span v-if="task.uploadSpeed > 0" class="ul">↑ {{ formatSpeed(task.uploadSpeed) }}</span>
        </p>
        <p v-if="task.errorMsg && task.status !== 'completed'" class="hint">{{ task.errorMsg }}</p>
      </div>

      <div class="progress">
        <div class="bar">
          <i :class="task.status" :style="{ width: Math.min(100, task.progress || 0) + '%' }"></i>
        </div>
        <b>{{ Math.round(task.progress || 0) }}%</b>
      </div>

      <div>
        <span class="chip" :class="task.status">{{ statusText(task.status) }}</span>
      </div>

      <div class="eta">{{ formatEta(task) }}</div>

      <div class="ops">
        <button
          v-if="canFinish(task)"
          class="finish"
          :disabled="finishing.has(task.id)"
          title="停止对外做种，并把文件归入下载目录"
          @click="handleFinish(task)"
        >{{ finishing.has(task.id) ? '处理中' : '完成' }}</button>
        <button
          v-if="!showCompletedActions && ['downloading', 'active', 'idle', 'seeding'].includes(task.status)"
          class="icon"
          title="暂停"
          @click="store.pauseTask(task.id)"
        >
          <svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg>
        </button>
        <button
          v-if="!showCompletedActions && task.status === 'paused'"
          class="icon"
          title="继续"
          @click="store.resumeTask(task.id)"
        >
          <svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5.5v13l11-6.5-11-6.5z"/></svg>
        </button>
        <button class="icon danger" title="删除" @click="handleDelete(task.id)">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
            <path d="M4 7h16M9 7V5h6v2M7 7l1 13h8l1-13"/>
          </svg>
        </button>
      </div>
    </article>

    <ConfirmDialog
      ref="deleteDialogRef"
      title="确认删除"
      confirm-text="删除"
      cancel-text="取消"
      :show-dont-ask-again="true"
    />
  </div>

  <div class="empty" v-else>
    <div class="empty-mark">↓</div>
    <p>{{ showCompletedActions ? '还没有完成的任务' : '没有进行中的任务' }}</p>
    <span>{{ showCompletedActions ? '下载结束并停止做种后，会出现在这里。' : '添加链接后，任务会显示在这里。' }}</span>
  </div>
</template>

<style scoped>
.list {
  flex: 1;
  min-height: 0;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--shadow);
  overflow: auto;
}
.head {
  position: sticky;
  top: 0;
  z-index: 1;
}
.head, .row {
  display: grid;
  grid-template-columns: 36px minmax(220px, 1.6fr) 150px 92px 108px 148px;
  gap: 12px;
  align-items: center;
  padding: 0 16px;
}
.head {
  height: 40px;
  background: var(--surface-2);
  color: var(--muted);
  font-size: 11px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  border-bottom: 1px solid var(--border);
}
.row {
  min-height: 84px;
  border-bottom: 1px solid var(--border);
}
.row:last-of-type { border-bottom: 0; }
.row:hover, .row.on { background: #f8fbfa; }
.check {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: 12px;
  letter-spacing: 0;
  text-transform: none;
}
.check input { accent-color: var(--accent); }
.identity { min-width: 0; padding: 12px 0; }
.title-line { display: flex; align-items: center; gap: 8px; min-width: 0; }
.title-line h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.type {
  flex-shrink: 0;
  font-size: 10px;
  letter-spacing: 0.06em;
  color: var(--accent);
  background: var(--accent-soft);
  border-radius: 4px;
  padding: 1px 5px;
  font-weight: 650;
}
.url, .meta, .hint { margin: 3px 0 0; font-size: 12px; color: var(--muted); }
.url {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  font-family: var(--mono);
  font-size: 11px;
}
.meta { display: flex; gap: 10px; font-variant-numeric: tabular-nums; }
.dl { color: var(--accent); }
.ul { color: var(--warning); }
.hint { color: #8a5a12; }
.progress { display: flex; align-items: center; gap: 8px; }
.bar {
  flex: 1;
  height: 6px;
  border-radius: 99px;
  background: #e6edf2;
  overflow: hidden;
}
.bar i { display: block; height: 100%; border-radius: inherit; background: var(--accent); }
.bar i.completed { background: var(--success); }
.bar i.seeding { background: var(--warning); }
.bar i.failed, .bar i.error { background: var(--danger); }
.bar i.paused, .bar i.idle { background: #98a6b5; }
.progress b {
  width: 36px;
  font-size: 12px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
}
.chip {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 8px;
  border-radius: 99px;
  font-size: 12px;
  font-weight: 600;
  background: var(--surface-2);
  color: var(--muted);
}
.chip.downloading, .chip.active { background: var(--accent-soft); color: var(--accent); }
.chip.seeding { background: rgba(184, 110, 0, 0.12); color: var(--warning); }
.chip.completed { background: rgba(28, 124, 69, 0.12); color: var(--success); }
.chip.failed, .chip.error { background: rgba(197, 54, 54, 0.1); color: var(--danger); }
.chip.paused, .chip.idle { background: #f3eee4; color: #8a6230; }
.eta { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.ops { display: flex; justify-content: flex-end; align-items: center; gap: 6px; }
.finish {
  height: 30px;
  padding: 0 12px;
  border: 0;
  border-radius: 8px;
  background: var(--accent);
  color: white;
  font-size: 13px;
  font-weight: 650;
  cursor: pointer;
}
.finish:hover { background: var(--accent-hover); }
.finish:disabled { opacity: 0.6; cursor: wait; }
.icon {
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.icon svg { width: 16px; height: 16px; }
.icon:hover { background: var(--surface-hover); color: var(--fg); }
.icon.danger:hover { background: rgba(197, 54, 54, 0.1); color: var(--danger); }
.empty {
  min-height: 320px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  background: var(--surface);
  border: 1px dashed var(--border);
  border-radius: 14px;
  color: var(--muted);
}
.empty-mark {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  display: grid;
  place-items: center;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 20px;
  margin-bottom: 12px;
}
.empty p { margin: 0; color: var(--fg); font-weight: 600; }
.empty span { margin-top: 4px; font-size: 13px; }

@media (max-width: 980px) {
  .head { display: none; }
  .row {
    grid-template-columns: 28px 1fr;
    grid-template-areas: "check identity" "check progress" "check status" "check ops";
    padding: 8px 12px;
  }
  .eta { display: none; }
  .ops { grid-area: ops; justify-content: flex-start; }
}
</style>
