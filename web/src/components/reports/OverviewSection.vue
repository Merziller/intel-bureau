<script setup lang="ts">
/** 今日总览四件套：数据口径块 → 3–4 条今日风向速览 → 编号专题直达目录 → 底部四大全局资源池（无宽表 ul/li + 管道符） */
import { computed } from 'vue'
import type { ArticleDTO, ReportDTO, ResourceDTO, SectionKey } from '@/api/types'
import { enhanceMarkdown } from '@/utils/mdEnhance'
import { safeUrl } from '@/utils/markdown'
import { categoryColor, categoryName } from '@/utils/meta'
import { fmtCompact, fmtInt } from '@/utils/format'
import CopyButton from '../ui/CopyButton.vue'
import MdView from '../ui/MdView.vue'
import RiskBadge from '../ui/RiskBadge.vue'
import { RESOURCE_GROUPS, pad2, stripLeadHeading } from './sections'

const props = defineProps<{ rep: ReportDTO; articles: ArticleDTO[] }>()
const emit = defineEmits<{ open: [seq: number]; go: [tab: SectionKey]; anchor: [hash: string] }>()

const risky = computed(() => {
  const n = props.rep.section_counts?.risks
  return typeof n === 'number' ? n : props.articles.filter((a) => a.risk_flags.length).length
})
const cards = computed(() => {
  const s = props.rep.stats
  const groups = s.by_platform.reduce((a, p) => a + p.groups, 0)
  return [
    { k: '消息', v: fmtInt(s.messages_raw), sub: `有效 ${fmtInt(s.messages_clean)}` },
    { k: '群', v: fmtInt(groups), sub: `发言 ${fmtInt(s.speakers)} 人` },
    { k: '情报', v: fmtInt(props.rep.items_total), sub: `头条 ${props.rep.headlines.length}` },
    { k: '专题文章', v: fmtInt(props.articles.length), sub: '点下方标题直达', tab: 'articles' as SectionKey },
    { k: '资源', v: fmtInt(props.rep.resources?.length ?? 0), sub: `风险标注 ${risky.value} 条`, tab: 'resources' as SectionKey },
  ]
})
const md = computed(() => {
  const raw = props.rep.sections?.overview ?? ''
  return raw.trim() ? enhanceMarkdown(stripLeadHeading(raw, '今日总览'), { fold: false, overview: true, reportId: props.rep.id }).html : ''
})

const PROVIDER: Record<string, string> = {
  baidu: '百度网盘', quark: '夸克网盘', uc: 'UC 网盘', aliyun: '阿里云盘', alipan: '阿里云盘',
  '115': '115 网盘', lanzou: '蓝奏云', '123pan': '123 云盘', tianyi: '天翼云盘',
  xunlei: '迅雷云盘', caiyun: '移动云盘', google_drive: 'Google Drive',
}
const metaStr = (r: ResourceDTO, ...keys: string[]) => {
  for (const k of keys) {
    const v = r.meta?.[k]
    if (v !== undefined && v !== null && v !== '') return String(v)
  }
  return ''
}
const metaNum = (r: ResourceDTO, k: string) => {
  const v = Number(r.meta?.[k])
  return Number.isFinite(v) && r.meta?.[k] !== undefined && r.meta?.[k] !== null ? fmtCompact(v) : ''
}
const providerName = (r: ResourceDTO) => {
  const raw = metaStr(r, 'provider')
  return PROVIDER[raw.toLowerCase()] ?? (raw || '网盘')
}
const isReadyNetdisk = (r: ResourceDTO) => (
  r.monetize_status === 'ready'
  || r.monetize_status === 'monetize_ready'
  || Boolean(r.meta?.monetize_ready || r.meta?.monetized || r.meta?.relayed || r.meta?.own_link)
)
const monetizeLabel = (r: ResourceDTO) => r.monetize_label || (isReadyNetdisk(r) ? '创收可用' : '待洗内阅线索')

const FOUR_POOL_KEYS = ['github', 'x', 'wechat_article', 'netdisk'] as const
const resourcePools = computed(() => {
  const all = props.rep.resources ?? []
  return FOUR_POOL_KEYS.map((key) => {
    const g = RESOURCE_GROUPS.find((x) => x.key === key)!
    const rows = all.filter((r) => g.kinds.includes(r.kind))
    return { key, title: g.title, rows: rows.slice(0, 8), total: rows.length }
  }).filter((p) => p.total > 0)
})
</script>

<template>
  <div class="ov">
    <div class="cards">
      <component :is="c.tab ? 'button' : 'div'" v-for="c in cards" :key="c.k" class="card" :class="{ link: !!c.tab }" @click="c.tab && emit('go', c.tab)">
        <span class="k">{{ c.k }}</span>
        <b class="v num">{{ c.v }}</b>
        <span class="sub">{{ c.sub }}</span>
      </component>
    </div>

    <MdView v-if="md" :html="md" @anchor="emit('anchor', $event)" />
    <div v-else-if="rep.judgments.length" class="md read">
      <h2>今日风向速览</h2>
      <ol><li v-for="(j, i) in rep.judgments.slice(0, 4)" :key="i"><strong>{{ j.text }}</strong><br /><span class="dim">依据：{{ j.basis }}</span></li></ol>
    </div>

    <section v-if="articles.length" class="feat">
      <div class="fh">
        <h4>今日 {{ articles.length }} 篇专题直达目录</h4>
        <button class="btn sm ghost" @click="emit('go', 'articles')">卡片视图</button>
      </div>
      <ol class="list-reset fl">
        <li v-for="a in articles" :key="a.id">
          <button class="fi" :style="{ '--cc': categoryColor(a.category) }" @click="emit('open', a.seq)">
            <span class="sq num">{{ pad2(a.seq) }}</span>
            <span class="ft">
              {{ a.title }}
              <span v-if="a.is_memo" class="memo-tag">备忘录</span>
            </span>
            <span class="fc">{{ categoryName(a.category) }}</span>
            <RiskBadge :flags="a.risk_flags" :max="2" sm />
          </button>
        </li>
      </ol>
    </section>

    <section v-if="resourcePools.length" class="res">
      <div class="fh">
        <h4>底部四大全局资源池</h4>
        <button class="btn sm ghost" @click="emit('go', 'resources')">进入完整资源库</button>
      </div>
      <div class="pools">
        <div v-for="p in resourcePools" :key="p.key" class="pool">
          <h5>{{ p.title }}<span class="num">{{ p.total }}</span></h5>
          <ul class="pool-ul">
            <li v-for="(r, idx) in p.rows" :key="r.url + idx" class="pool-li">
              <a v-if="safeUrl(r.url)" :href="safeUrl(r.url)!" target="_blank" rel="noopener noreferrer" class="pl-title">{{ r.title || r.url }}</a>
              <span v-else class="pl-title">{{ r.title || r.url }}</span>
              <template v-if="p.key === 'github'">
                <span v-if="metaNum(r, 'stars')" class="pl-sep">｜</span>
                <span v-if="metaNum(r, 'stars')" class="pl-meta num">Star {{ metaNum(r, 'stars') }}</span>
                <span v-if="metaStr(r, 'language')" class="pl-sep">｜</span>
                <span v-if="metaStr(r, 'language')" class="pl-meta">{{ metaStr(r, 'language') }}</span>
                <span v-if="metaStr(r, 'description') || r.note" class="pl-sep">｜</span>
                <span v-if="metaStr(r, 'description') || r.note" class="pl-desc">{{ metaStr(r, 'description') || r.note }}</span>
              </template>
              <template v-else-if="p.key === 'x'">
                <span v-if="metaStr(r, 'author', 'screen_name')" class="pl-sep">｜</span>
                <span v-if="metaStr(r, 'author', 'screen_name')" class="pl-meta">{{ metaStr(r, 'author', 'screen_name') }}</span>
                <span v-if="metaNum(r, 'likes')" class="pl-sep">｜</span>
                <span v-if="metaNum(r, 'likes')" class="pl-meta num">赞 {{ metaNum(r, 'likes') }}</span>
                <span v-if="metaNum(r, 'retweets')" class="pl-sep">｜</span>
                <span v-if="metaNum(r, 'retweets')" class="pl-meta num">转 {{ metaNum(r, 'retweets') }}</span>
                <span v-if="metaStr(r, 'summary', 'text') || r.note" class="pl-sep">｜</span>
                <span v-if="metaStr(r, 'summary', 'text') || r.note" class="pl-desc">{{ metaStr(r, 'summary', 'text') || r.note }}</span>
              </template>
              <template v-else-if="p.key === 'wechat_article'">
                <span v-if="metaStr(r, 'author')" class="pl-sep">｜</span>
                <span v-if="metaStr(r, 'author')" class="pl-meta">{{ metaStr(r, 'author') }}</span>
                <span v-if="metaNum(r, 'words')" class="pl-sep">｜</span>
                <span v-if="metaNum(r, 'words')" class="pl-meta num">{{ metaNum(r, 'words') }} 字</span>
                <span v-if="metaStr(r, 'summary') || r.note" class="pl-sep">｜</span>
                <span v-if="metaStr(r, 'summary') || r.note" class="pl-desc">{{ metaStr(r, 'summary') || r.note }}</span>
              </template>
              <template v-else-if="p.key === 'netdisk'">
                <span class="pl-sep">｜</span>
                <span class="pl-meta">{{ providerName(r) }}</span>
                <template v-if="r.code">
                  <span class="pl-sep">｜</span>
                  <span class="pl-code">提取码 <b class="num">{{ r.code }}</b> <CopyButton :text="r.code" what="提取码" /></span>
                </template>
                <span class="pl-sep">｜</span>
                <span class="pl-flag" :class="isReadyNetdisk(r) ? 'ok' : 'pending'">{{ monetizeLabel(r) }}</span>
                <span v-if="r.note" class="pl-sep">｜</span>
                <span v-if="r.note" class="pl-desc">{{ r.note }}</span>
              </template>
            </li>
          </ul>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.ov { display: flex; flex-direction: column; gap: 24px; max-width: 960px; }
.cards { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; }
.card { display: flex; flex-direction: column; gap: 2px; padding: 12px 14px; text-align: left; border: 1px solid var(--line); background: rgba(10, 22, 46, 0.5); min-width: 0; }
.card.link:hover { border-color: var(--line-strong); background: rgba(34, 228, 255, 0.05); }
.card .k { font-size: 12.5px; color: var(--text-2); }
.card .v { font-size: 26px; font-weight: 600; color: var(--text-0); line-height: 1.3; }
.card .sub { font-size: 12px; color: var(--text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.feat h4, .res h4 { margin: 0; font-size: 17px; color: var(--text-0); }
.fh { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.fl { display: flex; flex-direction: column; border-top: 1px solid var(--line); }
.fi { display: grid; grid-template-columns: 34px minmax(0, 1fr) auto auto; align-items: center; gap: 12px; width: 100%; padding: 10px 8px; text-align: left; border-bottom: 1px solid rgba(80, 200, 255, 0.08); }
.fi:hover { background: rgba(34, 228, 255, 0.04); }
.fi:hover .ft { color: var(--cyan); }
.fi .sq { font-size: 14px; font-weight: 600; color: var(--cc); }
.fi .ft { font-size: 15.5px; color: var(--text-0); line-height: 1.5; }
.fi .fc { font-size: 12px; color: var(--cc); white-space: nowrap; }
.memo-tag { display: inline-block; margin-left: 6px; padding: 0 6px; font-size: 11px; color: var(--cyan); border: 1px solid rgba(34, 228, 255, 0.35); border-radius: 9px; vertical-align: 1px; }
.pools { display: flex; flex-direction: column; gap: 14px; }
.pool { padding: 12px 14px; border: 1px solid var(--line); background: rgba(10, 22, 46, 0.45); border-radius: 4px; }
.pool h5 { display: flex; align-items: baseline; gap: 8px; margin: 0 0 8px; font-size: 14.5px; color: var(--text-0); }
.pool h5 .num { font-size: 12px; color: var(--cyan); font-weight: 500; }
.pool-ul { margin: 0; padding-left: 18px; display: flex; flex-direction: column; gap: 6px; font-size: 13.5px; line-height: 1.65; }
.pool-li { color: var(--text-1); word-break: break-word; }
.pl-title { color: var(--text-0); font-weight: 600; }
.pl-title:hover { color: var(--cyan); }
.pl-sep { margin: 0 4px; color: var(--text-2); }
.pl-meta { color: var(--cyan); font-size: 12.5px; }
.pl-desc { color: var(--text-2); font-size: 13px; }
.pl-code { display: inline-flex; align-items: center; gap: 4px; font-size: 12.5px; color: var(--text-1); }
.pl-code b { color: var(--cyan); }
.pl-flag { display: inline-block; padding: 0 6px; font-size: 11.5px; border-radius: 9px; border: 1px solid var(--line); }
.pl-flag.pending { color: #f2c879; border-color: rgba(255, 176, 32, 0.38); background: rgba(255, 176, 32, 0.08); }
.pl-flag.ok { color: var(--green); border-color: rgba(43, 255, 154, 0.38); background: rgba(43, 255, 154, 0.08); }
@media (max-width: 720px) { .cards { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
