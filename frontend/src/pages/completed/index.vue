<script setup>
import { computed, ref } from 'vue'
import { useTaskStore } from '../../stores/tasks'
import TaskTable from '../../components/TaskTable.vue'
import ConfirmDialog from '../../components/ConfirmDialog.vue'

const store = useTaskStore()
const bulkDeleteDialogRef = ref(null)
const selectedHere = computed(() => store.completedTasks.filter(t => store.selectedIds.has(t.id)))

async function handleBulkDelete() {
  if (!selectedHere.value.length) return
  if (!store.settings.deleteConfirm) {
    store.bulkRemove()
    return
  }
  const result = await bulkDeleteDialogRef.value.show(`确定要删除选中的 ${selectedHere.value.length} 个任务吗？`)
  if (!result.confirmed) return
  if (result.dontAskAgain) store.updateSettings({ deleteConfirm: false })
  store.bulkRemove()
}
</script>

<template>
  <div class="page">
    <div class="toolbar">
      <button type="button" class="danger" :disabled="!selectedHere.length" @click="handleBulkDelete">删除</button>
      <button type="button" @click="store.clearCompletedTasks">清除已完成记录</button>
    </div>
    <TaskTable :tasks="store.completedTasks" :show-completed-actions="true" />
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
.toolbar { display: flex; justify-content: space-between; flex-shrink: 0; }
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
button:disabled { opacity: 0.45; cursor: not-allowed; }
.danger { color: var(--danger); }
</style>
