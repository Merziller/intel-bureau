<script setup lang="ts">
import { computed } from 'vue'
import type { IntelItemDTO } from '@/api/types'
import { useDecode } from '@/composables/useTextFx'
import { TREND, categoryColor, categoryName, platformColor } from '@/utils/meta'
import { isSevereRisk } from '@/utils/risk'
import ScoreBars from '../ui/ScoreBars.vue'

const props = defineProps<{ item: IntelItemDTO }>()
defineEmits<{ open: [] }>()
const title = useDecode(() => props.item.title, 600)
const col = computed(() => categoryColor(props.item.category))
</script>

<template>
  <button class="hc" :style="{ '--cc': col }" :aria-label="`查看情报：${item.title}`" @click="$emit('open')">
    <span class="cbar" aria-hidden="true" />
    <div class="main">
      <div class="tags">
        <span class="rank num">#{{ item.rank }}</span>
        <span class="cat">{{ categoryName(item.category) }}</span>
        <span class="badge grey">{{ item.kind }}</span>
        <span class="badge disp" :class="TREND[item.trend].cls">{{ TREND[item.trend].label }}</span>
        <span v-for="r in item.risk_flags" :key="r" class="badge risk" :class="isSevereRisk(r) ? 'red' : 'amber'">{{ r }}</span>
      </div>
      <h3 class="ttl" :title="item.title">{{ title }}</h3>
      <p class="hook" :title="item.hook">{{ item.hook }}</p>
      <div class="src">
        <span v-for="s in item.sources.slice(0, 3)" :key="s.group_key" class="chip" :title="`${s.group_name}（${s.count} 条）`"><i class="pdot" :style="{ background: platformColor(s.platform) }" /><span class="gname">{{ s.group_name }}</span><b class="num">{{ s.count }}</b></span>
        <span v-if="item.participants.length" class="who" :title="item.participants.join(' · ')">{{ item.participants.slice(0, 3).join(' · ') }}</span>
      </div>
    </div>
    <div class="side">
      <div class="score"><b class="num">{{ item.score.toFixed(1) }}</b><span>综合分</span></div>
      <div v-if="item.arbitrage_score != null || item.compliance_risk_score != null" class="dual">
        <span class="db arb">商业热度 <b class="num">{{ (item.arbitrage_score ?? 0).toFixed(0) }}</b></span>
        <span class="db comp" :class="{ high: (item.compliance_risk_score ?? 0) >= 60 }">合规风险 <b class="num">{{ (item.compliance_risk_score ?? 0).toFixed(0) }}</b></span>
      </div>
      <ScoreBars :scores="item.scores" :color="col" compact />
    </div>
  </button>
</template>

<style scoped>
.hc {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1fr) 204px;
  grid-template-rows: minmax(0, 1fr);
  align-items: stretch;
  gap: 14px;
  width: 100%;
  height: 100%;
  padding: 10px 14px 10px 18px;
  overflow: hidden;
  text-align: left;
  background: linear-gradient(100deg, color-mix(in srgb, var(--cc) 12%, transparent), rgba(4, 12, 28, 0.4) 46%);
  border: 1px solid rgba(80, 200, 255, 0.12);
  cursor: pointer;
}
.hc:hover { border-color: color-mix(in srgb, var(--cc) 55%, transparent); }
.cbar { position: absolute; left: 0; top: 0; bottom: 0; width: 3px; background: var(--cc); box-shadow: 0 0 12px var(--cc); }
.main { min-width: 0; min-height: 0; height: 100%; display: flex; flex-direction: column; gap: 6px; overflow: hidden; }
.tags { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; flex: none; min-width: 0; overflow: hidden; }
.rank { font-size: 12px; color: var(--cc); font-weight: 600; white-space: nowrap; flex: none; }
.cat { font-size: 12px; color: var(--cc); margin-right: 2px; white-space: nowrap; flex: none; }
.risk { border-style: solid; background: transparent; }
.ttl { margin: 0; flex: none; font-size: 17px; font-weight: 700; line-height: 1.3; color: var(--text-0); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-shadow: 0 0 14px color-mix(in srgb, var(--cc) 30%, transparent); }
.hook { margin: 0; font-size: 12.5px; color: var(--text-1); line-height: 1.48; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; word-break: break-word; }
.src { display: flex; align-items: center; gap: 6px; margin-top: auto; flex: none; min-width: 0; overflow: hidden; }
.src .chip { flex: 0 1 auto; min-width: 0; max-width: 210px; }
.src .gname { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.src .chip b { flex: none; margin-left: 4px; color: var(--text-0); font-weight: 600; font-size: 10.5px; }
.who { flex: 1 1 48px; min-width: 0; font-size: 11px; color: var(--text-2); margin-left: 2px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.side { display: flex; flex-direction: column; justify-content: center; gap: 5px; min-width: 0; min-height: 0; height: 100%; padding-left: 14px; border-left: 1px solid rgba(80, 200, 255, 0.1); }
.score { display: flex; align-items: baseline; gap: 6px; flex: none; }
.score b { font-size: 22px; font-weight: 600; color: var(--cc); line-height: 1; text-shadow: 0 0 12px var(--cc); }
.score span { font-size: 11px; color: var(--text-2); }
.dual { display: flex; flex-wrap: nowrap; gap: 5px; flex: none; }
.db { display: inline-flex; align-items: center; gap: 3px; height: 18px; padding: 0 5px; font-size: 10.5px; border-radius: 2px; border: 1px solid var(--line); line-height: 1; white-space: nowrap; }
.db.arb { color: var(--green); border-color: rgba(43, 255, 154, 0.4); background: rgba(43, 255, 154, 0.08); }
.db.comp { color: var(--amber); border-color: rgba(255, 176, 32, 0.4); background: rgba(255, 176, 32, 0.08); }
.db.comp.high { color: var(--red); border-color: rgba(255, 77, 94, 0.55); background: rgba(255, 77, 94, 0.12); }
.db b { font-weight: 700; }
</style>
