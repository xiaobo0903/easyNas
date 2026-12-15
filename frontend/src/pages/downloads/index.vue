<script setup>
import { computed, ref } from 'vue'
import { useMessage } from 'naive-ui'
import { useTaskStore } from '../../stores/tasks'
import TaskTable from '../../components/TaskTable.vue'
import AddTaskModal from '../../components/AddTaskModal.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'

const store = useTaskStore()
const message = useMessage()
const showModal = ref(false)
const bulkDeleteDialogRef = ref(null)

const selectedHere = computed(() =>
  store.activeTasks.filter(t => store.selectedIds.has(t.id))
)
const canFinish = computed(() => selectedHere.value.some(t =>
  t.status === 'seeding' || (['bt', 'magnet'].includes(t.type) && (t.progress || 0) >= 100)
))

async function handleBulkDelete() {
  if (selectedHere.value.length === 0) return
  if (!store.settings.deleteConfirm) {
    store.bulkRemove()
    return
  }
  const result = await bulkDeleteDialogRef.value.show(`确定要删除选中的 ${selectedHere.value.length} 个任务吗？`)
  if (!result.confirmed) return
  if (result.dontAskAgain) store.updateSettings({ deleteConfirm: false })
  store.bulkRemove()
}

async function handleBulkFinish() {
  const targets = selectedHere.value.filter(t =>
    t.status === 'seeding' || (['bt', 'magnet'].includes(t.type) && (t.progress || 0) >= 100)
  )
  if (!targets.length) return
  let failed = 0
  for (const task of targets) {
    try {
      await store.finishTask(task.id)
    } catch (e) {
      failed++
    }
  }
  store.clearSelection()
  if (failed) message.error(`${failed} 个任务未能停止做种`)
  else message.success('已停止做种，文件可以使用')
}
</script>

<template>
  <div class="page">
    <div class="toolbar">
      <div class="group">
        <span class="count">{{ store.activeTasks.length }} 个任务</span>
        <button type="button" :disabled="!selectedHere.length" @click="store.bulkPause">暂停</button>
        <button type="button" :disabled="!selectedHere.length" @click="store.bulkResume">继续</button>
        <button type="button" class="accent" :disabled="!canFinish" @click="handleBulkFinish">完成</button>
        <button type="button" class="danger" :disabled="!selectedHere.length" @click="handleBulkDelete">删除</button>
      </div>
      <button type="button" class="primary" @click="showModal = true">新增任务</button>
    </div>

    <TaskTable
      :tasks="store.activeTasks"
      @finish-error="(text) => message.error(text)"
    />

    <AddTaskModal v-if="showModal" @close="showModal = false" @added="store.fetchTasks" />
    <ConfirmDialog
      ref="bulkDeleteDialogRef"
      title="确认删除"
      confirm-text="删除"
      cancel-text="取消"
      :show-dont-ask-again="true"
    />
  </div>
</template>

<style scoped>
.page {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.toolbar { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-shrink: 0; }
.group { display: flex; align-items: center; gap: 8px; }
.count { font-size: 13px; color: var(--muted); margin-right: 6px; font-variant-numeric: tabular-nums; }
button {
  height: 34px;
  padding: 0 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--fg);
  font-size: 13px;
  cursor: pointer;
}
button:hover:not(:disabled) { border-color: #b7c5d1; }
button:disabled { opacity: 0.45; cursor: not-allowed; }
.primary, .accent {
  background: var(--accent);
  border-color: var(--accent);
  color: white;
  font-weight: 650;
}
.primary:hover:not(:disabled), .accent:hover:not(:disabled) { background: var(--accent-hover); }
.danger { color: var(--danger); }
.danger:hover:not(:disabled) { background: rgba(197, 54, 54, 0.06); border-color: #e7b4b4; }
</style>
