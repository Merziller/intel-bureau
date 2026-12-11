<script setup lang="ts">
/** 公开白名单群「求资源缺货热词榜」（含引用 +1/同求 加权 + 可选网盘工作台库存比对） */
import { onMounted, ref, watch } from 'vue'
import { request } from '@/api/client'
import { notify } from '@/stores/toast'
import { copyText } from '@/utils/clipboard'
import HudPanel from '@/components/hud/HudPanel.vue'
import SegPicker from '@/components/ui/SegPicker.vue'
import Icon from '@/components/Icon.vue'

interface DemandGroupItem {
  name: string
  count: number
}

interface DemandSampleItem {
  group: string
  sent_at: string
  text: string
  kind: string
}

interface DemandRadarItem {
  topic: string
  topic_key: string
  heat_score: number
  direct_mentions: number
  reply_boosts: number
  unique_requesters: number
  stock_status: 'missing' | 'in_stock' | 'unknown'
  matched_library_titles: string[]
  groups: DemandGroupItem[]
  samples: DemandSampleItem[]
  last_seen_ts: number
}

interface DemandRadarResponse {
  ok: boolean
  hours: number
  platform: string
  generated_at: string
  truncated?: boolean
  total_messages_scanned: number
  total_request_messages: number
  total_reply_boosts: number
  total_topics_found: number
  pan_stock_checked: boolean
  missing_in_top: number
  items: DemandRadarItem[]
}

const emit = defineEmits<{ close: [] }>()

const platform = ref<'qq' | 'all'>('qq')
const hoursStr = ref<'24' | '72' | '168'>('24')
const loading = ref(false)
const data = ref<DemandRadarResponse | null>(null)
const copiedKey = ref('')

async function load(): Promise<void> {
  loading.value = true
  try {
    data.value = await request<DemandRadarResponse>('GET', '/v2/demand-radar', {
      query: {
        hours: Number(hoursStr.value),
        limit: 10,
        platform: platform.value,
        check_stock: true,
      },
      silent: true,
    })
  } catch {
    notify.warn('读取求资源缺货榜失败，请稍后重试')
  } finally {
    loading.value = false
  }
}

async function copyTopic(topic: string, key: string): Promise<void> {
  try {
    await copyText(topic)
    copiedKey.value = key
    notify.ok(`已复制「${topic}」，可直接前往外部网盘工作台检索备货`)
    setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = ''
    }, 1800)
  } catch { /* ignore */ }
}

function stockBadgeLabel(st: DemandRadarItem['stock_status']): string {
  if (st === 'missing') return '缺货待备'
  if (st === 'in_stock') return '库内已有'
  return '未连库存'
}

watch([platform, hoursStr], () => { void load() })
onMounted(() => { void load() })
</script>

<template>
  <HudPanel
    lite
    title="群聊求资源 Top 10 缺货热词榜"
    code="DEMAND RADAR"
    accent="var(--amber)"
    data-testid="demand-radar-panel"
  >
    <template #actions>
      <div class="dr-acts">
        <SegPicker
          v-model="platform"
          :options="[
            { value: 'qq', label: 'QQ 公开群' },
            { value: 'all', label: '全部公开群' },
          ]"
        />
        <SegPicker
          v-model="hoursStr"
          :options="[
            { value: '24', label: '近 24h' },
            { value: '72', label: '近 72h' },
            { value: '168', label: '近 7 天' },
          ]"
        />
        <button type="button" class="btn sm ghost" :disabled="loading" @click="load">
          <Icon name="refresh" :size="12" :class="{ spin: loading }" /><span>刷新</span>
        </button>
        <button type="button" class="btn sm ghost icon" aria-label="收起求资源热榜" @click="emit('close')">
          <Icon name="close" :size="13" />
        </button>
      </div>
    </template>

    <div class="dr-body">
      <div v-if="data" class="dr-meta">
        <span>扫描白名单公开消息 <b class="num">{{ data.total_messages_scanned }}</b> 条</span>
        <span>显式求资源 <b class="num">{{ data.total_request_messages }}</b> 条</span>
        <span>引用 +1/同求加权 <b class="num">{{ data.total_reply_boosts }}</b> 次</span>
        <span v-if="data.pan_stock_checked" class="ok-txt">已实时比对外部网盘工作台库存（缺货 <b class="num">{{ data.missing_in_top }}</b> 项）</span>
        <span v-else class="dim">开启外部网盘工作台连接器后自动标注「缺货待备 / 库内已有」</span>
        <span v-if="data.truncated" class="dim">（消息量较大，已按最新 20,000 条截断统计）</span>
      </div>

      <div v-if="loading && !data" class="dr-empty">正在聚合群内求资源需求与引用跟帖热度…</div>

      <div v-else-if="!data || !data.items.length" class="dr-empty">
        近 {{ hoursStr }} 小时在「{{ platform === 'qq' ? 'QQ 公开白名单群' : '全部公开白名单群' }}」内暂未命中求资源记录。
        <template v-if="platform === 'qq'">接入 QQ 只读采集（OneBot 11）并勾选白名单资料群后，将按时间窗自动统计求资源热词并支持输出定时简报；也可先切「全部公开群」查看微信/飞书群现状。</template>
      </div>

      <ol v-else class="dr-list">
        <li v-for="(it, idx) in data.items" :key="it.topic_key" class="dr-row" :class="it.stock_status">
          <span class="dr-rank num">{{ String(idx + 1).padStart(2, '0') }}</span>
          <div class="dr-main">
            <div class="dr-title-line">
              <b class="dr-topic">{{ it.topic }}</b>
              <span class="badge" :class="it.stock_status === 'missing' ? 'amber' : it.stock_status === 'in_stock' ? 'green' : 'grey'">
                {{ stockBadgeLabel(it.stock_status) }}
              </span>
              <span v-if="it.groups.length" class="dr-grp">{{ it.groups[0].name }}</span>
            </div>
            <div class="dr-sub">
              <span>热度 <b class="num">{{ it.heat_score }}</b></span>
              <span><b class="num">{{ it.unique_requesters }}</b> 人在求</span>
              <span>直提 <b class="num">{{ it.direct_mentions }}</b> · 引用跟帖 +1 <b class="num">{{ it.reply_boosts }}</b></span>
              <span v-if="it.matched_library_titles.length" class="dr-match">库内命中：{{ it.matched_library_titles[0] }}</span>
            </div>
          </div>
          <button
            type="button"
            class="btn sm"
            @click="copyTopic(it.topic, it.topic_key)"
          >
            <Icon :name="copiedKey === it.topic_key ? 'check' : 'copy'" :size="12" />
            <span>{{ copiedKey === it.topic_key ? '已复制' : '复制搜盘词' }}</span>
          </button>
        </li>
      </ol>
    </div>
  </HudPanel>
</template>

<style scoped>
.dr-acts { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.dr-body { display: flex; flex-direction: column; gap: 10px; padding-top: 2px; }
.dr-meta { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; font-size: 12px; color: var(--text-1); padding: 7px 10px; border: 1px solid var(--line); background: rgba(4, 12, 28, 0.45); border-radius: 3px; }
.dr-meta b { color: var(--text-0); }
.dr-meta .ok-txt { color: var(--green); }
.dr-empty { padding: 18px 14px; text-align: center; font-size: 12.5px; color: var(--text-2); border: 1px dashed var(--line); border-radius: 3px; line-height: 1.7; }
.dr-list { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: 6px; }
.dr-row { display: flex; align-items: center; gap: 12px; padding: 9px 12px; border: 1px solid var(--line); background: rgba(4, 12, 28, 0.48); border-radius: 3px; }
.dr-row.missing { border-left: 3px solid var(--amber); }
.dr-row.in_stock { border-left: 3px solid var(--green); }
.dr-rank { font-size: 13px; font-weight: 700; color: var(--amber); min-width: 22px; }
.dr-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.dr-title-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.dr-topic { font-size: 13.5px; color: var(--text-0); }
.dr-grp { font-size: 11.5px; color: var(--text-2); }
.dr-sub { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; font-size: 12px; color: var(--text-2); }
.dr-sub b { color: var(--text-1); }
.dr-match { color: var(--green); }
</style>
