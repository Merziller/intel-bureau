<script setup lang="ts">
/** 就地内嵌的配置教程卡片：与 /guide 共用同一份 guideContent.ts 数据，支持一边对照教程一边填表单 */
import { computed, ref } from 'vue'
import type { GuideTopic } from '@/data/guideContent'
import { notify } from '@/stores/toast'
import { copyText } from '@/utils/clipboard'
import HudPanel from '@/components/hud/HudPanel.vue'
import Icon from '@/components/Icon.vue'

const props = withDefaults(defineProps<{
  topic: GuideTopic
  accent?: string
  compact?: boolean
  defaultOpen?: boolean
  hideFullLink?: boolean
}>(), {
  accent: 'var(--cyan)',
  compact: false,
  defaultOpen: true,
  hideFullLink: false,
})

const open = ref(props.defaultOpen)
const copiedKey = ref('')

const tables = computed(() => [
  ...(props.topic.table ? [props.topic.table] : []),
  ...(props.topic.tables ?? []),
])

const callouts = computed(() => [
  ...(props.topic.callout ? [props.topic.callout] : []),
  ...(props.topic.callouts ?? []),
])

async function copySnippet(key: string, code: string): Promise<void> {
  const ok = await copyText(code)
  if (!ok) {
    notify.warn('复制失败', { detail: '浏览器拒绝访问剪贴板，请手动选中后复制' })
    return
  }
  copiedKey.value = key
  notify.ok('已复制到剪贴板')
  setTimeout(() => {
    if (copiedKey.value === key) copiedKey.value = ''
  }, 1800)
}
</script>

<template>
  <HudPanel
    lite
    :title="`配置指南 · ${topic.shortLabel ?? topic.title}`"
    :code="compact ? '' : 'INLINE GUIDE'"
    :accent="accent"
    class="ig-panel"
    :class="{ compact }"
    :data-testid="`inline-guide-${topic.id}`"
  >
    <template #actions>
      <div class="ig-acts">
        <span v-if="topic.badge && !compact" class="badge cyan">{{ topic.badge }}</span>
        <RouterLink v-if="!hideFullLink" to="/guide" class="btn sm ghost" title="打开完整新手操作手册">
          <Icon name="book" :size="12" /><span>完整手册</span>
        </RouterLink>
        <button
          v-if="!compact"
          type="button"
          class="btn sm ghost"
          :aria-expanded="open"
          :data-testid="`inline-guide-toggle-${topic.id}`"
          @click="open = !open"
        >
          <Icon :name="open ? 'chevronDown' : 'chevronRight'" :size="13" />
          <span>{{ open ? '收起' : '展开教程' }}</span>
        </button>
      </div>
    </template>

    <div v-show="open" class="ig-scroll">
      <div v-if="!(tables.length === 1 && tables[0].title === topic.title)" class="ig-head-title">{{ topic.title }}</div>
      <p class="ig-sum">{{ topic.summary }}</p>

      <ol v-if="topic.steps?.length" class="ig-steps">
        <li v-for="(st, i) in topic.steps" :key="i">
          <span class="st-idx num">{{ String(i + 1).padStart(2, '0') }}</span>
          <span class="st-txt">{{ st }}</span>
        </li>
      </ol>

      <ul v-if="topic.bullets?.length" class="ig-bullets list-reset">
        <li v-for="(bl, i) in topic.bullets" :key="i">
          <i class="b-dot" />
          <span class="st-txt">{{ bl }}</span>
        </li>
      </ul>

      <div v-for="(tbl, ti) in tables" :key="ti" class="ig-tbl-block">
        <div v-if="tbl.title" class="ig-tbl-title">{{ tbl.title }}</div>
        <div class="ig-tbl-wrap">
          <table class="tbl ig-tbl">
            <thead>
              <tr><th v-for="h in tbl.headers" :key="h">{{ h }}</th></tr>
            </thead>
            <tbody>
              <tr v-for="(row, ri) in tbl.rows" :key="ri">
                <td v-for="(cell, ci) in row" :key="ci" :class="{ 'cell-key': ci === 0 }">{{ cell }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div v-for="(sn, si) in topic.snippets ?? []" :key="si" class="ig-snip">
        <div class="ig-snip-head">
          <span>{{ sn.title }}</span>
          <button type="button" class="btn sm ghost" @click="copySnippet(`${topic.id}-${si}`, sn.code)">
            <Icon :name="copiedKey === `${topic.id}-${si}` ? 'check' : 'copy'" :size="12" />
            <span>{{ copiedKey === `${topic.id}-${si}` ? '已复制' : '复制' }}</span>
          </button>
        </div>
        <pre class="ig-snip-code"><code>{{ sn.code }}</code></pre>
      </div>

      <div v-for="(co, ci) in callouts" :key="ci" class="callout" :class="co.kind === 'warn' ? 'warn' : co.kind === 'ok' ? 'ok' : ''">
        <b>{{ co.title }}：</b>{{ co.text }}
      </div>
    </div>

    <div v-show="!open" class="ig-folded">
      <span>已折叠「{{ topic.title }}」，填写表单有疑问时点右上角「展开教程」即可对照查看。</span>
    </div>
  </HudPanel>
</template>

<style scoped>
.ig-acts { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; white-space: nowrap; }
.ig-scroll {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 660px;
  overflow-y: auto;
  padding: 4px 4px 4px 2px;
}
.ig-panel.compact .ig-scroll {
  max-height: min(60vh, 520px);
}
.ig-head-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-0);
  line-height: 1.45;
}
.ig-sum {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--text-1);
}
.ig-steps {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ig-steps li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid rgba(34, 228, 255, 0.14);
  background: rgba(4, 12, 28, 0.45);
  border-radius: 3px;
}
.st-idx {
  flex: none;
  font-size: 11px;
  font-weight: 700;
  color: var(--cyan);
  padding: 1px 5px;
  border: 1px solid rgba(34, 228, 255, 0.35);
  background: rgba(34, 228, 255, 0.08);
  border-radius: 2px;
  margin-top: 2px;
}
.st-txt {
  flex: 1;
  min-width: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--text-0);
  white-space: pre-line;
  word-break: break-word;
}
.ig-bullets {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.ig-bullets li {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}
.b-dot {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--cyan);
  margin-top: 8px;
}
.ig-tbl-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ig-tbl-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cyan);
}
.ig-tbl-wrap {
  overflow-x: auto;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.48);
}
.ig-tbl {
  width: 100%;
  font-size: 12px;
}
.ig-tbl th {
  white-space: nowrap;
  font-size: 11.5px;
  color: var(--text-1);
}
.ig-tbl td {
  vertical-align: top;
  line-height: 1.6;
  color: var(--text-0);
  word-break: break-word;
}
.ig-tbl .cell-key {
  font-weight: 600;
  color: var(--cyan);
  min-width: 110px;
}
.ig-tbl td:nth-child(2) {
  min-width: 120px;
  word-break: normal;
  overflow-wrap: anywhere;
}
.ig-snip {
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(2, 8, 20, 0.72);
  overflow: hidden;
}
.ig-snip-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--line);
  font-size: 12px;
  color: var(--text-1);
  background: rgba(12, 28, 56, 0.55);
}
.ig-snip-code {
  margin: 0;
  padding: 10px 12px;
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--text-0);
  overflow-x: auto;
  font-family: var(--font-mono);
}
.ig-folded {
  padding: 4px 2px;
  font-size: 12.5px;
  color: var(--text-2);
}
</style>
