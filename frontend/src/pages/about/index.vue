<script setup>
import { ref, onMounted } from 'vue'
import { versionAPI } from '../../api'

const info = ref({
  name: 'EasyNAS',
  version: '',
  tagline: '',
  features: [],
  changelog: []
})
const loading = ref(true)

onMounted(async () => {
  try {
    const res = await versionAPI.get()
    info.value = res.data
  } catch (e) {
    // keep the defaults
  } finally {
    loading.value = false
  }
})
</script>

<template>
  <div class="about-page">
    <section class="hero">
      <div class="mark" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
          <rect x="3" y="3" width="18" height="7" rx="1.5"/>
          <rect x="3" y="14" width="18" height="7" rx="1.5"/>
          <path d="M7 6.5h.01M7 17.5h.01" stroke-linecap="round"/>
        </svg>
      </div>
      <div class="hero-text">
        <h2>{{ info.name }}</h2>
        <p>{{ info.tagline }}</p>
      </div>
      <div class="version">
        <span>版本</span>
        <b>{{ info.version || '—' }}</b>
      </div>
    </section>

    <section class="block">
      <h3>基础功能</h3>
      <div class="features">
        <div v-for="f in info.features" :key="f.name" class="feature">
          <div class="feature-name">{{ f.name }}</div>
          <div class="feature-desc">{{ f.desc }}</div>
        </div>
      </div>
    </section>

    <section class="block">
      <h3>最近更新</h3>
      <div v-if="loading" class="loading">加载中…</div>
      <div v-for="release in info.changelog" :key="release.version" class="release">
        <div class="release-head">
          <span class="tag">v{{ release.version }}</span>
          <span class="date">{{ release.date }}</span>
        </div>
        <ul>
          <li v-for="(item, i) in release.items" :key="i">{{ item }}</li>
        </ul>
      </div>
    </section>
  </div>
</template>

<style scoped>
.about-page {
  flex: 1;
  min-height: 0;
  width: 100%;
  overflow: auto;
  padding: 4px 0 24px;
  max-width: 960px;
  margin: 0 auto;
}

.hero {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 22px 24px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--shadow);
  margin-bottom: 16px;
}
.mark {
  width: 48px;
  height: 48px;
  flex-shrink: 0;
  border-radius: 12px;
  display: grid;
  place-items: center;
  background: var(--accent);
  color: white;
}
.mark svg { width: 26px; height: 26px; }
.hero-text { flex: 1; min-width: 0; }
.hero-text h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 680;
  letter-spacing: -0.02em;
  color: var(--fg);
}
.hero-text p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--muted);
}
.version {
  flex-shrink: 0;
  text-align: right;
}
.version span {
  display: block;
  font-size: 11px;
  color: var(--muted);
  letter-spacing: 0.08em;
  text-transform: uppercase;
}
.version b {
  font-size: 18px;
  color: var(--accent);
  font-variant-numeric: tabular-nums;
}

.block {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--shadow);
  padding: 20px 24px;
  margin-bottom: 16px;
}
.block h3 {
  margin: 0 0 16px;
  font-size: 14px;
  font-weight: 650;
  color: var(--fg);
}

.features {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 10px;
}
.feature {
  padding: 12px 14px;
  background: var(--surface-2);
  border-radius: 10px;
}
.feature-name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--fg);
  margin-bottom: 3px;
}
.feature-desc {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.6;
}

.release + .release {
  margin-top: 18px;
  padding-top: 18px;
  border-top: 1px solid var(--border);
}
.release-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}
.tag {
  font-size: 12px;
  font-weight: 650;
  color: var(--accent);
  background: var(--accent-soft);
  border-radius: 5px;
  padding: 2px 7px;
}
.date {
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}
.release ul {
  margin: 0;
  padding-left: 18px;
}
.release li {
  font-size: 13px;
  color: var(--fg);
  line-height: 1.9;
}
.release li::marker { color: var(--muted); }

.loading {
  font-size: 13px;
  color: var(--muted);
}
</style>
