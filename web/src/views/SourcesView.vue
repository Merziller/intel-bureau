<script setup lang="ts">
/** 情报源（UI_DESIGN §5 /sources）：五大平台标签页 + 右侧就地同步对照配置教程 */
import { computed, onMounted, ref } from 'vue'
import type { Platform, PlatformDTO } from '@/api/types'
import { api } from '@/api/endpoints'
import { live } from '@/stores/live'
import { HEALTH, PLATFORM, REAL_PLATFORMS } from '@/utils/meta'
import { getSourceGuideTopic } from '@/data/guideContent'
import PlatformConfig from '@/components/sources/PlatformConfig.vue'
import GroupTable from '@/components/sources/GroupTable.vue'
import ImportBox from '@/components/sources/ImportBox.vue'
import InlineGuideCard from '@/components/guide/InlineGuideCard.vue'

const tab = ref<Platform>('wechat')
const dtos = ref<PlatformDTO[]>([])
const version = ref(0)
const dto = computed(() => dtos.value.find((d) => d.platform === tab.value) ?? null)
const guideTopic = computed(() => getSourceGuideTopic(tab.value))

async function load(): Promise<void> {
  try { dtos.value = await api.platforms() } catch { /* toast */ }
  if (!live.settings) live.settings = await api.settings({ silent: true }).catch(() => null)
}
function onUpdated(d: PlatformDTO): void {
  const i = dtos.value.findIndex((x) => x.platform === d.platform)
  if (i >= 0) dtos.value.splice(i, 1, d)
  else dtos.value.push(d)
}
onMounted(load)
</script>

<template>
  <div class="page">
    <div class="tabs" role="tablist">
      <button v-for="p in REAL_PLATFORMS" :key="p" role="tab" :aria-selected="tab === p" :class="{ on: tab === p }" @click="tab = p">
        <i class="pd" :style="{ background: PLATFORM[p].color }" />{{ PLATFORM[p].label }}
        <span v-if="dtos.find((d) => d.platform === p)" class="hs" :style="{ color: HEALTH[dtos.find((d) => d.platform === p)!.health].color }">●</span>
      </button>
    </div>
    <div class="nda-callout">
      <b>涉密四闸物理级隔离：</b>在下方群列表中将签约 / 内部群标记为「涉密 NDA」后，其消息、热词、FTS5 检索、SSE 实时流、Word 导出与公开网盘进货流均强制隔离，绝不混入公开渠道。
    </div>
    <div class="top">
      <div class="left-col">
        <PlatformConfig :platform="tab" :dto="dto" @updated="onUpdated" />
        <ImportBox :platform="tab" @imported="version++" />
      </div>
      <div v-if="guideTopic" class="guide-col">
        <InlineGuideCard :key="tab" :topic="guideTopic" :accent="PLATFORM[tab].color" :default-open="true" />
      </div>
    </div>
    <GroupTable :platform="tab" :version="version" />
  </div>
</template>

<style scoped>
.pd { width: 8px; height: 8px; border-radius: 50%; box-shadow: 0 0 6px currentColor; }
.hs { font-size: 9px; }
.nda-callout { padding: 9px 14px; border: 1px solid rgba(255, 77, 94, 0.42); background: rgba(255, 77, 94, 0.08); color: var(--text-1); font-size: 12.5px; border-radius: 3px; }
.nda-callout b { color: #ff7b88; }
.top { display: grid; grid-template-columns: minmax(0, 1.05fr) minmax(0, 1fr); gap: 18px; align-items: start; }
.left-col { display: flex; flex-direction: column; gap: 18px; min-width: 0; }
.guide-col { position: sticky; top: 12px; min-width: 0; }
@media (max-width: 1120px) {
  .top { grid-template-columns: minmax(0, 1fr); }
  .guide-col { position: static; }
}
</style>
