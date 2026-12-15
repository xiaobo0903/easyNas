<script setup>
import { NMessageProvider, NDialogProvider, NNotificationProvider, NConfigProvider } from 'naive-ui'
import { computed } from 'vue'

const themeOverrides = {
  common: {
    primaryColor: '#0e7c66',
    primaryColorHover: '#0b6553',
    primaryColorPressed: '#095446',
    primaryColorSuppl: '#0e7c66',
    successColor: '#1c7c45',
    warningColor: '#b86e00',
    errorColor: '#c53636',
    borderRadius: '10px',
    fontFamily: '"SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Segoe UI", system-ui, sans-serif'
  }
}
</script>

<template>
  <NConfigProvider :theme-overrides="themeOverrides">
    <NMessageProvider>
      <NDialogProvider>
        <NNotificationProvider>
          <router-view />
        </NNotificationProvider>
      </NDialogProvider>
    </NMessageProvider>
  </NConfigProvider>
</template>
