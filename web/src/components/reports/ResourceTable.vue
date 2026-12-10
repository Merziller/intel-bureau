<script setup lang="ts">
/**
 * 资源库（无宽表响应式清单视图，零 <table>）：
 * 按类型分组（GitHub / X / 公众号 / 网盘 / 视频 / 文档 / 其它），每条用 <ul><li> + 管道符「｜」紧凑呈现。
 * 保留 GitHub 3 色协议灯/星数、X 赞转、公众号字数、网盘平台/提取码一键复制/待洗内阅线索标签，以及「打开资源金库全量视图」按钮。
 */
import { computed, ref } from 'vue'
import type { ResourceDTO } from '@/api/types'
import { safeUrl } from '@/utils/markdown'
import { fmtCompact } from '@/utils/format'
import CopyButton from '../ui/CopyButton.vue'
import Icon from '../Icon.vue'
import { RESOURCE_GROUPS, fmtAt } from './sections'

const props = defineProps<{ resources: ResourceDTO[] }>()
const groups = computed(() => RESOURCE_GROUPS.map((g) => ({ ...g, rows: props.resources.filter((r) => g.kinds.includes(r.kind)) }))
  .filter((g) => g.rows.length))
const root = ref<HTMLElement | null>(null)

const str = (r: ResourceDTO, ...keys: string[]): string => {
  for (const k of keys) {
    const v = r.meta?.[k]
    if (v !== undefined && v !== null && v !== '') return String(v)
  }
  return ''
}
const num = (r: ResourceDTO, k: string): string => {
  const v = Number(r.meta?.[k])
  return Number.isFinite(v) && r.meta?.[k] !== undefined && r.meta?.[k] !== null ? fmtCompact(v) : ''
}
const desc = (r: ResourceDTO) => str(r, 'description', 'summary', 'summary_cn', 'text') || r.note || ''
const extraNote = (r: ResourceDTO) => (r.note && r.note !== desc(r) ? r.note : '')

const GREEN_SPDX = new Set(['MIT', 'APACHE-2.0', 'BSD-2-CLAUSE', 'BSD-3-CLAUSE', 'ISC', 'UNLICENSE', '0BSD', 'MPL-2.0', 'CC0-1.0'])
const YELLOW_PREFIX = ['GPL', 'AGPL', 'LGPL', 'CC-BY-SA', 'EPL', 'SUSTAINABLE']
const RED_PREFIX = ['CC-BY-NC', 'SSPL', 'BSL', 'PROPRIETARY']

const licenseInfo = (r: ResourceDTO): { cls: string; label: string; dot: string } => {
  const spdxRaw = str(r, 'license_spdx', 'license', 'spdx').trim()
  const spdxUp = spdxRaw.toUpperCase()
  const gradeRaw = str(r, 'license_grade').toLowerCase()
  let grade = gradeRaw === 'green' || gradeRaw === 'yellow' || gradeRaw === 'red' ? gradeRaw : ''
  if (!grade && spdxUp && spdxUp !== 'NOASSERTION' && spdxUp !== 'NONE') {
    if (GREEN_SPDX.has(spdxUp)) grade = 'green'
    else if (RED_PREFIX.some((p) => spdxUp.includes(p))) grade = 'red'
    else if (YELLOW_PREFIX.some((p) => spdxUp.includes(p))) grade = 'yellow'
  }
  const suffix = spdxRaw && spdxUp !== 'NOASSERTION' ? ` ${spdxRaw}` : ''
  if (grade === 'green') return { cls: 'green', label: `绿灯${suffix || ' 可商用'}`, dot: '#2bff9a' }
  if (grade === 'yellow') return { cls: 'amber', label: `黄灯${suffix || ' 慎商用'}`, dot: '#ffb020' }
  if (grade === 'red') return { cls: 'red', label: `红灯${suffix || ' 禁商用'}`, dot: '#ff4d5e' }
  return { cls: 'grey', label: `待核验${suffix}`, dot: '#8aa4c2' }
}

const PROVIDER: Record<string, string> = {
  baidu: '百度网盘', quark: '夸克网盘', uc: 'UC 网盘', aliyun: '阿里云盘', alipan: '阿里云盘',
  '115': '115 网盘', lanzou: '蓝奏云', '123pan': '123 云盘', tianyi: '天翼云盘',
  xunlei: '迅雷云盘', caiyun: '移动云盘', google_drive: 'Google Drive', guangya: '光鸭云盘',
  wukong: '悟空网盘', pikpak: 'PikPak', other_netdisk: '其他网盘',
}
const provider = (r: ResourceDTO) => { const p = str(r, 'provider'); return PROVIDER[p.toLowerCase()] ?? (p || '网盘') }
const isReadyNetdisk = (r: ResourceDTO) => (
  r.monetize_status === 'ready'
  || r.monetize_status === 'monetize_ready'
  || Boolean(r.meta?.monetize_ready || r.meta?.monetized || r.meta?.relayed || r.meta?.own_link)
)
const monetizeLabel = (r: ResourceDTO) => r.monetize_label || (isReadyNetdisk(r) ? '创收可用' : '待洗内阅线索')
const href = (r: ResourceDTO) => safeUrl(r.url)
const jump = (k: string) => root.value?.querySelector<HTMLElement>(`[data-g="${k}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
</script>

<template>
  <div ref="root" class="rt">
    <div class="rt-head">
      <div class="jumps">
        <button v-for="g in groups" :key="g.key" class="chip" @click="jump(g.key)">{{ g.title }} <b class="num">{{ g.rows.length }}</b></button>
      </div>
      <RouterLink to="/resources?view=vault" class="btn sm primary vault-btn">
        <Icon name="archive" :size="13" />打开资源金库全量视图
      </RouterLink>
    </div>

    <section v-for="g in groups" :key="g.key" class="grp" :data-g="g.key">
      <h4>{{ g.title }}<span class="num">{{ g.rows.length }}</span></h4>
      <ul class="rlist list-reset">
        <li v-for="(r, i) in g.rows" :key="r.url + i" class="ritem">
          <div class="rline-main">
            <a v-if="href(r)" :href="href(r)!" target="_blank" rel="noopener noreferrer" class="rtitle">{{ r.title || r.url }}</a>
            <span v-else class="rtitle">{{ r.title || r.url }}</span>

            <template v-if="g.key === 'github'">
              <span class="sep">｜</span>
              <span class="badge" :class="licenseInfo(r).cls">
                <i class="lic-dot" :style="{ background: licenseInfo(r).dot }" />
                {{ licenseInfo(r).label }}
              </span>
              <template v-if="num(r, 'stars')">
                <span class="sep">｜</span>
                <span class="st num">
                  <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
                    <path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9z" />
                  </svg>
                  {{ num(r, 'stars') }}
                </span>
              </template>
              <template v-if="str(r, 'language')">
                <span class="sep">｜</span>
                <span class="meta-v">{{ str(r, 'language') }}</span>
              </template>
            </template>

            <template v-else-if="g.key === 'x'">
              <template v-if="str(r, 'author', 'screen_name')">
                <span class="sep">｜</span>
                <span class="meta-v">{{ str(r, 'author', 'screen_name') }}</span>
              </template>
              <template v-if="num(r, 'likes')">
                <span class="sep">｜</span>
                <span class="meta-v num">赞 {{ num(r, 'likes') }}</span>
              </template>
              <template v-if="num(r, 'retweets')">
                <span class="sep">｜</span>
                <span class="meta-v num">转 {{ num(r, 'retweets') }}</span>
              </template>
            </template>

            <template v-else-if="g.key === 'wechat_article'">
              <template v-if="str(r, 'author')">
                <span class="sep">｜</span>
                <span class="meta-v">{{ str(r, 'author') }}</span>
              </template>
              <template v-if="num(r, 'words')">
                <span class="sep">｜</span>
                <span class="meta-v num">{{ num(r, 'words') }} 字</span>
              </template>
            </template>

            <template v-else-if="g.key === 'netdisk'">
              <span class="sep">｜</span>
              <span class="meta-v">{{ provider(r) }}</span>
              <template v-if="r.code">
                <span class="sep">｜</span>
                <span class="code">提取码 <b class="num">{{ r.code }}</b><CopyButton :text="r.code" what="提取码" /></span>
              </template>
              <span class="sep">｜</span>
              <span class="mflag" :class="isReadyNetdisk(r) ? 'ok' : 'pending'">{{ monetizeLabel(r) }}</span>
            </template>
          </div>

          <p v-if="desc(r)" class="rdesc">
            {{ desc(r) }}
            <em v-if="extraNote(r)">｜群友：{{ extraNote(r) }}</em>
          </p>

          <div class="rfoot">
            <span v-if="g.key === 'github' || g.key === 'x'" class="u num">{{ r.url.replace(/^https?:\/\/(www\.)?/, '') }}</span>
            <span v-if="r.shared_by || r.group_name || r.sent_at" class="who">
              {{ [r.shared_by, r.group_name, r.sent_at ? fmtAt(r.sent_at) : ''].filter(Boolean).join(' · ') }}
            </span>
          </div>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.rt { display: flex; flex-direction: column; gap: 24px; max-width: 1100px; }
.rt-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: -4px; }
.jumps { display: flex; flex-wrap: wrap; gap: 8px; }
.jumps .chip { height: 26px; padding: 0 12px; font-size: 13px; border-radius: 13px; }
.jumps .chip b { color: var(--cyan); margin-left: 4px; }
.jumps .chip:hover { color: var(--text-0); border-color: var(--line-strong); }
.vault-btn, .vault-btn:hover { text-decoration: none; }
.grp { scroll-margin-top: 12px; }
.grp h4 { display: flex; align-items: baseline; gap: 8px; margin: 0 0 10px; font-size: 16px; color: var(--text-0); }
.grp h4 .num { font-size: 13px; color: var(--text-2); font-weight: 400; }
.rlist { display: flex; flex-direction: column; gap: 8px; }
.ritem { display: flex; flex-direction: column; gap: 6px; padding: 12px 14px; border: 1px solid var(--line); background: rgba(10, 22, 46, 0.48); border-radius: 4px; }
.ritem:hover { border-color: var(--line-strong); }
.rline-main { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; font-size: 14px; line-height: 1.6; }
.rtitle { color: var(--text-0); font-weight: 600; word-break: break-word; }
.rtitle:hover { color: var(--cyan); }
.sep { color: var(--text-2); margin: 0 2px; }
.meta-v { color: var(--text-1); font-size: 13px; }
.st { display: inline-flex; align-items: center; gap: 4px; color: #f2c879; font-size: 13px; }
.lic-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
.code { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: var(--text-1); }
.code b { font-size: 14px; letter-spacing: 1px; color: var(--cyan); padding: 0 6px; border: 1px dashed rgba(34, 228, 255, 0.4); border-radius: 3px; }
.mflag { display: inline-block; padding: 0 7px; font-size: 11.5px; border-radius: 10px; border: 1px solid var(--line); }
.mflag.pending { color: #f2c879; border-color: rgba(255, 176, 32, 0.42); background: rgba(255, 176, 32, 0.08); }
.mflag.ok { color: var(--green); border-color: rgba(43, 255, 154, 0.42); background: rgba(43, 255, 154, 0.08); }
.rdesc { margin: 0; font-size: 13.5px; line-height: 1.65; color: var(--text-1); }
.rdesc em { font-style: normal; color: var(--text-2); }
.rfoot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; font-size: 12px; color: var(--text-2); }
.rfoot .u { word-break: break-all; color: var(--text-2); }
</style>
