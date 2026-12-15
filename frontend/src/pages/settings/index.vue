<script setup>
import { computed, ref, watch } from 'vue'
import { NSlider, NSwitch, NButton, NCard, NInputNumber, useMessage } from 'naive-ui'
import { useTaskStore } from '../../stores/tasks'

const store = useTaskStore()
const message = useMessage()

const editing = ref(false)
const uploadLimit = ref(0)
const schedules = ref([])
const autoFinish = ref(true)

const DAY_LABELS = ['一', '二', '三', '四', '五', '六', '日']

function syncFromSettings() {
  uploadLimit.value = store.settings.uploadLimit || 0
  schedules.value = (store.settings.downloadSchedules || []).map(s => ({
    ...s,
    days: [...(s.days || [0, 1, 2, 3, 4, 5, 6])]
  }))
  autoFinish.value = store.settings.autoFinish !== false
}

watch(() => store.settings, syncFromSettings, { immediate: true, deep: true })

const uploadLimitMB = computed({
  get: () => uploadLimit.value / (1024 * 1024),
  set: (v) => { uploadLimit.value = Math.round((v || 0) * 1024 * 1024) }
})

function addSchedule() {
  schedules.value.push({
    start: '09:00',
    end: '12:00',
    limit: 1024 * 1024,
    days: [0, 1, 2, 3, 4, 5, 6]
  })
}

function removeSchedule(index) {
  schedules.value.splice(index, 1)
}

function toggleDay(rule, day) {
  const at = rule.days.indexOf(day)
  if (at >= 0) rule.days.splice(at, 1)
  else rule.days.push(day)
  rule.days.sort()
}

function ruleLimitMB(rule) {
  return Math.round((rule.limit || 0) / (1024 * 1024))
}

function setRuleLimit(rule, mb) {
  rule.limit = Math.round((mb || 0) * 1024 * 1024)
}

function isValid(rule) {
  return /^\d{1,2}:\d{2}$/.test(rule.start) && /^\d{1,2}:\d{2}$/.test(rule.end)
}

async function handleSave() {
  const bad = schedules.value.find(s => !isValid(s))
  if (bad) {
    message.error('时间格式应为 HH:MM，例如 09:00')
    return
  }
  editing.value = true
  try {
    await store.saveSettings()
    message.success('设置已保存')
  } catch (e) {
    message.error('保存失败')
  } finally {
    editing.value = false
  }
}

function handleReset() {
  store.resetPendingSettings()
  syncFromSettings()
  message.info('已重置')
}
</script>

<template>
  <div class="settings-page">
    <NCard title="下载设置" class="settings-card">
      <div class="setting-item">
        <div class="setting-header">
          <span class="setting-label">当前最大并发数: {{ store.pendingSettings.maxConcurrent }}</span>
        </div>
        <div class="setting-desc">同时下载的任务数量（5-15）</div>
        <NSlider
          :value="store.pendingSettings.maxConcurrent"
          :min="5"
          :max="15"
          :step="1"
          :marks="{ 5: '5', 10: '10', 15: '15' }"
          @update:value="(v) => store.updatePendingSettings({ maxConcurrent: v })"
        />
      </div>
    </NCard>

    <NCard title="带宽限制" class="settings-card">
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">上传限速</span>
          <span class="setting-desc">所有 BT / 磁力任务对外上传的总速度上限，全天生效，不分时段。0 表示不限速。</span>
        </div>
        <div class="limit-input">
          <NInputNumber v-model:value="uploadLimitMB" :min="0" :step="1" :show-button="false" placeholder="0">
            <template #suffix>MB/s</template>
          </NInputNumber>
        </div>
      </div>

      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">下载完成后自动停止上传</span>
          <span class="setting-desc">开启后，BT / 磁力任务下载完成即停止对外上传并归档到下载目录；关闭则需手动点「完成」。</span>
        </div>
        <NSwitch v-model:value="autoFinish" @update:value="(v) => store.updatePendingSettings({ autoFinish: v })" />
      </div>
    </NCard>

    <NCard title="下载限速时段" class="settings-card">
      <div class="schedule-head">
        <div class="setting-info">
          <span class="setting-label">按时段限制下载速度</span>
          <span class="setting-desc">
            在指定时间段内按限额下载，超出时间后自动放开限制、不限速。上传不受时段影响。
          </span>
        </div>
        <NButton size="small" @click="addSchedule">添加时段</NButton>
      </div>

      <div v-if="schedules.length === 0" class="no-schedule">
        还没有限速时段，当前下载不限速。
      </div>

      <div v-for="(rule, i) in schedules" :key="i" class="rule">
        <div class="rule-line">
          <input v-model="rule.start" class="time-input" placeholder="09:00" />
          <span class="tilde">→</span>
          <input v-model="rule.end" class="time-input" placeholder="12:00" />
          <span class="limit-label">限速</span>
          <NInputNumber
            :value="ruleLimitMB(rule)"
            :min="0"
            :step="1"
            :show-button="false"
            class="rule-limit"
            @update:value="(v) => setRuleLimit(rule, v)"
          >
            <template #suffix>MB/s</template>
          </NInputNumber>
          <button class="remove" title="删除时段" @click="removeSchedule(i)">×</button>
        </div>
        <div class="days">
          <button
            v-for="(label, d) in DAY_LABELS"
            :key="d"
            class="day"
            :class="{ on: rule.days.includes(d) }"
            @click="toggleDay(rule, d)"
          >{{ label }}</button>
          <span class="day-hint">星期</span>
        </div>
      </div>
    </NCard>

    <NCard title="删除设置" class="settings-card">
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">删除确认</span>
          <span class="setting-desc">删除任务时显示确认对话框</span>
        </div>
        <NSwitch
          :value="store.pendingSettings.deleteConfirm"
          @update:value="(v) => store.updatePendingSettings({ deleteConfirm: v })"
        />
      </div>

      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">删除时删除文件</span>
          <span class="setting-desc">删除任务时同时删除已下载的文件</span>
        </div>
        <NSwitch
          :value="store.pendingSettings.deleteWithFiles"
          @update:value="(v) => store.updatePendingSettings({ deleteWithFiles: v })"
        />
      </div>
    </NCard>

    <NCard title="存储设置" class="settings-card">
      <div class="setting-row">
        <div class="setting-info">
          <span class="setting-label">保存路径</span>
          <span class="setting-desc">下载完成并停止做种后，文件所在的目录。由安装时指定，不能在这里修改。</span>
        </div>
        <span class="setting-value">downloads</span>
      </div>
    </NCard>

    <div class="settings-actions">
      <NButton @click="handleReset" :disabled="!store.hasPendingChanges">重置</NButton>
      <NButton type="primary" @click="handleSave" :disabled="!store.hasPendingChanges" :loading="editing">保存设置</NButton>
    </div>
  </div>
</template>

<style scoped>
.settings-page {
  flex: 1;
  min-height: 0;
  width: 100%;
  overflow: auto;
  padding: 4px 0 24px;
  max-width: 960px;
  margin: 0 auto;
}

.settings-card {
  text-align: left;
  margin-bottom: 16px;
}

.setting-item {
  margin-bottom: 16px;
  text-align: left;
}
.setting-item:last-child { margin-bottom: 0; }

.setting-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
  gap: 12px;
}

.setting-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 0;
  border-bottom: 1px solid var(--border);
  gap: 16px;
}
.setting-row:last-child { border-bottom: none; }

.setting-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  text-align: left;
  min-width: 0;
}

.setting-label {
  font-size: 14px;
  font-weight: 500;
  color: var(--fg);
}
.setting-desc {
  font-size: 12px;
  color: var(--muted);
}
.setting-value {
  font-size: 14px;
  font-weight: 600;
  color: var(--accent);
  flex-shrink: 0;
}

.limit-input { width: 130px; flex-shrink: 0; }

.schedule-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}

.no-schedule {
  font-size: 13px;
  color: var(--muted);
  padding: 14px;
  background: var(--surface-2);
  border-radius: 8px;
  text-align: left;
}

.rule {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
  margin-bottom: 10px;
  background: var(--surface-2);
}
.rule-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.time-input {
  width: 82px;
  height: 30px;
  padding: 0 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--surface);
  color: var(--fg);
  font-size: 13px;
  font-family: var(--mono);
  text-align: center;
}
.time-input:focus { outline: none; border-color: var(--accent); }
.tilde { color: var(--muted); }
.limit-label { font-size: 12px; color: var(--muted); margin-left: 6px; }
.rule-limit { width: 120px; }
.remove {
  width: 28px;
  height: 28px;
  margin-left: auto;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}
.remove:hover { background: rgba(197, 54, 54, 0.1); color: var(--danger); }

.days {
  display: flex;
  align-items: center;
  gap: 5px;
  margin-top: 10px;
}
.day {
  width: 26px;
  height: 26px;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--muted);
  font-size: 12px;
  cursor: pointer;
}
.day.on {
  background: var(--accent);
  border-color: var(--accent);
  color: white;
}
.day-hint { font-size: 11px; color: var(--muted); margin-left: 4px; }

.settings-actions {
  display: flex;
  justify-content: flex-end;
  gap: 12px;
  margin-top: 16px;
}
</style>
