<script setup lang="ts">
/**
 * 公开群导出授权管理弹窗（NDA 双闸）：
 * - 覆盖所有分类（网盘 / GitHub / 公众号与 X / 网站）有资料的白名单群
 * - high_risk_hint=true 自动标红警示
 * - confidential=1 涉密群硬锁定禁用开关
 * - 严禁任何“一键全选放行”按钮，必须逐群显式确认
 */
import { computed, reactive, ref, watch } from 'vue'
import { request } from '@/api/client'
import type {
  ExportSafeGroupDTO,
  ExportSafeGroupsDTO,
  ExportSafeGroupsSaveResult,
  ExportSafeGroupUpdate,
} from '@/api/types'
import { notify } from '@/stores/toast'
import { PLATFORM } from '@/utils/meta'
import Modal from '../ui/Modal.vue'
import HudSwitch from '../ui/HudSwitch.vue'
import Icon from '../Icon.vue'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: []; saved: [] }>()

const loading = ref(false)
const saving = ref(false)
const groups = ref<ExportSafeGroupDTO[]>([])
const draft = reactive<Record<string, boolean>>({})
const original = reactive<Record<string, boolean>>({})
const q = ref('')
const scope = ref<'all' | 'has_links' | 'risk' | 'safe'>('all')

const isConf = (g: ExportSafeGroupDTO): boolean => Boolean(g.confidential)
const isSafe = (g: ExportSafeGroupDTO): boolean => Boolean(g.export_safe)
const getTotalLinks = (g: ExportSafeGroupDTO): number =>
  Number(g.total_link_count ?? g.link_count ?? g.netdisk_count ?? 0)

function formatKindSummary(g: ExportSafeGroupDTO): string[] {
  const kc = g.kind_counts
  if (!kc || typeof kc !== 'object') return []
  const wxCnt = Number(kc.wechat_article ?? 0)
  const xCnt = Number(kc.x ?? 0)
  const labels: [string, string][] = [
    ['netdisk', '网盘'],
    ['github', '开源'],
    ['wechat_article', '公众号'],
    ['x', 'X'],
    ...(wxCnt === 0 && xCnt === 0 ? [['articles', '文章'] as [string, string]] : []),
    ['sites', '网站'],
    ['manual_lead', '线索'],
  ]
  const out: string[] = []
  for (const [k, lbl] of labels) {
    const v = Number(kc[k] ?? 0)
    if (v > 0) out.push(`${lbl} ${v}`)
  }
  return out
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const res = await request<ExportSafeGroupsDTO>('GET', '/links/export-safe-groups')
    const raw = res.groups ?? res.items ?? []
    const sorted = [...raw].sort((a, b) => {
      const aTotal = getTotalLinks(a)
      const bTotal = getTotalLinks(b)
      if ((aTotal > 0) !== (bTotal > 0)) return bTotal > 0 ? 1 : -1
      if (b.netdisk_count !== a.netdisk_count) return b.netdisk_count - a.netdisk_count
      if (bTotal !== aTotal) return bTotal - aTotal
      return a.group_name.localeCompare(b.group_name)
    })
    groups.value = sorted
    for (const k of Object.keys(draft)) delete draft[k]
    for (const k of Object.keys(original)) delete original[k]
    for (const g of sorted) {
      const val = isConf(g) ? false : isSafe(g)
      draft[g.group_key] = val
      original[g.group_key] = val
    }
  } catch {
    /* 错误由 client toast 提示 */
  } finally {
    loading.value = false
  }
}

watch(
  () => props.open,
  (v) => {
    if (v) {
      q.value = ''
      scope.value = 'all'
      void load()
    }
  },
)

function setGroupSafe(g: ExportSafeGroupDTO, val: boolean): void {
  if (isConf(g)) return
  draft[g.group_key] = val
}

const filteredGroups = computed(() => {
  const kw = q.value.trim().toLowerCase()
  return groups.value.filter((g) => {
    if (scope.value === 'has_links' && getTotalLinks(g) <= 0) return false
    if (scope.value === 'risk' && !g.high_risk_hint && !isConf(g)) return false
    if (scope.value === 'safe' && !draft[g.group_key]) return false
    if (!kw) return true
    const hay = `${g.group_name} ${g.alias ?? ''} ${g.group_key} ${(g.tags ?? []).join(' ')}`.toLowerCase()
    return hay.includes(kw)
  })
})

const pendingUpdates = computed<ExportSafeGroupUpdate[]>(() => {
  const out: ExportSafeGroupUpdate[] = []
  for (const g of groups.value) {
    if (isConf(g)) continue
    const next = Boolean(draft[g.group_key])
    const prev = Boolean(original[g.group_key])
    if (next !== prev) out.push({ group_key: g.group_key, export_safe: next })
  }
  return out
})

const safeGroupsCount = computed(() =>
  groups.value.filter((g) => !isConf(g) && draft[g.group_key]).length,
)
const unauthGroupsWithLinksCount = computed(() =>
  groups.value.filter((g) => !isConf(g) && getTotalLinks(g) > 0 && !draft[g.group_key]).length,
)

async function save(): Promise<void> {
  if (saving.value) return
  if (!pendingUpdates.value.length) {
    emit('saved')
    emit('close')
    return
  }
  saving.value = true
  try {
    const res = await request<ExportSafeGroupsSaveResult>('PUT', '/links/export-safe-groups', {
      body: { updates: pendingUpdates.value },
    })
    notify.ok(`已保存 ${res.updated ?? pendingUpdates.value.length} 个公开群的导出授权`)
    emit('saved')
    emit('close')
  } catch {
    /* toast */
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Modal :open="open" title="管理允许导出的公开群" code="EXPORT GATE" :width="780" @close="emit('close')">
    <div class="gate">
      <div class="gate-notice">
        <Icon name="shield" :size="16" class="n-ico" />
        <div class="n-txt">
          <strong>导出前确认说明：</strong>
          只有开启「允许导出」的公开群里的资料（网盘、GitHub、文章、网站），才会打进导出包；付费课或私密交流群保持关闭即可，不导出也不会丢记录。涉密群已永久锁定无法开启。
        </div>
      </div>

      <div class="gate-stats">
        <span class="pill green"><i class="dot-s" />已允许导出 <b>{{ safeGroupsCount }}</b> 个群</span>
        <span class="pill" :class="unauthGroupsWithLinksCount > 0 ? 'amber' : 'dim'">
          有资料但暂未允许导出 <b>{{ unauthGroupsWithLinksCount }}</b> 个群
        </span>
        <span class="pill dim">白名单总数 <b>{{ groups.length }}</b></span>
        <span v-if="pendingUpdates.length" class="pill cyan">待保存变更 <b>{{ pendingUpdates.length }}</b></span>
      </div>

      <div class="gate-bar">
        <div class="search-box">
          <Icon name="search" :size="14" />
          <input v-model="q" class="input" placeholder="搜索群名、别名或标签" aria-label="搜索白名单群" />
        </div>
        <div class="seg" role="tablist" aria-label="筛选群组">
          <button type="button" :class="{ on: scope === 'all' }" @click="scope = 'all'">全部</button>
          <button type="button" :class="{ on: scope === 'has_links' }" @click="scope = 'has_links'">有资料的群</button>
          <button type="button" :class="{ on: scope === 'risk' }" @click="scope = 'risk'">需谨慎核对</button>
          <button type="button" :class="{ on: scope === 'safe' }" @click="scope = 'safe'">已允许导出</button>
        </div>
      </div>

      <div v-if="loading" class="empty">正在读取群授权状态…</div>
      <div v-else-if="!filteredGroups.length" class="empty">没有符合当前条件的白名单群</div>
      <div v-else class="g-list">
        <div
          v-for="g in filteredGroups"
          :key="g.group_key"
          class="g-row"
          :class="{
            locked: isConf(g),
            highrisk: !isConf(g) && g.high_risk_hint,
            authorized: !isConf(g) && draft[g.group_key],
            pinned: getTotalLinks(g) > 0,
          }"
        >
          <div class="g-main">
            <div class="g-title">
              <span class="plat-tag">
                <i class="pdot" :style="{ background: PLATFORM[g.platform as keyof typeof PLATFORM]?.color ?? '#6c86a3' }" />
                {{ PLATFORM[g.platform as keyof typeof PLATFORM]?.label ?? g.platform }}
              </span>
              <span class="g-name">{{ g.alias || g.group_name }}</span>
              <span v-if="g.alias" class="g-sub">（{{ g.group_name }}）</span>
              <span v-if="g.netdisk_count > 0" class="badge cyan">含 {{ g.netdisk_count }} 条网盘</span>
              <span v-if="isConf(g)" class="badge red">
                <Icon name="lock" :size="11" />涉密群（已锁死）
              </span>
              <span v-else-if="g.high_risk_hint" class="badge red">
                <Icon name="alert" :size="11" />含敏感词提醒
              </span>
            </div>
            <div class="g-meta">
              <span class="num">共 {{ getTotalLinks(g) }} 条资料</span>
              <span v-for="ks in formatKindSummary(g)" :key="ks" class="chip num">{{ ks }}</span>
              <span v-for="t in (g.tags ?? []).slice(0, 3)" :key="t" class="chip">{{ t }}</span>
              <span v-if="!isConf(g) && g.high_risk_hint" class="risk-hint">
                {{ g.risk_reasons?.[0] || (g.high_risk_matched?.length ? `含提醒词（${g.high_risk_matched.join('/')}），开启导出前请核对` : '群名含疑似付费或内部关键词，开启前请确认') }}
              </span>
              <span v-if="isConf(g)" class="risk-hint">该群为内部涉密群，永久禁止对外导出</span>
            </div>
          </div>

          <div class="g-ctrl">
            <span class="ctrl-lbl" :class="{ on: !isConf(g) && draft[g.group_key], lock: isConf(g) }">
              {{ isConf(g) ? '已锁死' : draft[g.group_key] ? '允许导出' : '暂不导出' }}
            </span>
            <HudSwitch
              :model-value="!isConf(g) && Boolean(draft[g.group_key])"
              :disabled="isConf(g)"
              :label="`${g.group_name} 导出授权`"
              sr-only
              @update:model-value="setGroupSafe(g, $event)"
            />
          </div>
        </div>
      </div>
    </div>

    <template #foot>
      <span class="foot-tip">已变更 {{ pendingUpdates.length }} 项</span>
      <span class="spacer" />
      <button type="button" class="btn" :disabled="saving" @click="emit('close')">取消</button>
      <button type="button" class="btn primary" :disabled="saving || loading" @click="save">
        <Icon name="check" :size="14" />
        {{ saving ? '保存中…' : pendingUpdates.length ? `保存设置 (${pendingUpdates.length})` : '确认并关闭' }}
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.gate { display: flex; flex-direction: column; gap: 12px; }
.gate-notice {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid rgba(255, 176, 32, 0.42);
  border-radius: 3px;
  background: rgba(255, 176, 32, 0.08);
  color: var(--text-0);
  font-size: 12.5px;
  line-height: 1.65;
}
.n-ico { color: var(--amber); flex: none; margin-top: 2px; }
.gate-stats { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 24px;
  padding: 0 10px;
  border-radius: 12px;
  font-size: 12px;
  border: 1px solid var(--line);
  background: rgba(6, 14, 32, 0.65);
  color: var(--text-1);
}
.pill b { font-family: var(--font-num); color: var(--text-0); }
.pill.green { border-color: rgba(43, 255, 154, 0.4); color: #8fffa8; }
.pill.amber { border-color: rgba(255, 176, 32, 0.45); color: #ffd27d; }
.pill.cyan { border-color: rgba(34, 228, 255, 0.45); color: var(--cyan); }
.dot-s { width: 6px; height: 6px; border-radius: 50%; background: currentColor; }

.gate-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.search-box { position: relative; flex: 1; min-width: 220px; }
.search-box :deep(svg) { position: absolute; left: 10px; top: 50%; transform: translateY(-50%); color: var(--text-2); pointer-events: none; }
.search-box .input { padding-left: 30px; }

.g-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 410px;
  overflow-y: auto;
  padding-right: 4px;
}
.g-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(6, 14, 32, 0.58);
  transition: border-color var(--t-fast), background var(--t-fast);
}
.g-row.authorized { border-color: rgba(43, 255, 154, 0.35); background: rgba(43, 255, 154, 0.04); }
.g-row.highrisk { border-color: rgba(255, 77, 94, 0.55); background: rgba(255, 77, 94, 0.07); }
.g-row.locked { border-color: rgba(255, 77, 94, 0.45); background: rgba(255, 77, 94, 0.1); opacity: 0.9; }
.g-main { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 5px; }
.g-title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.plat-tag { display: inline-flex; align-items: center; gap: 5px; font-size: 11.5px; color: var(--text-1); padding: 1px 7px; border-radius: 2px; background: rgba(169, 196, 221, 0.1); }
.pdot { width: 6px; height: 6px; border-radius: 50%; }
.g-name { font-size: 13.5px; font-weight: 600; color: var(--text-0); }
.g-sub { font-size: 12px; color: var(--text-1); }
.g-meta { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 12px; color: var(--text-1); }
.risk-hint { color: #ff9aa3; font-size: 12px; }
.g-ctrl { display: flex; align-items: center; gap: 10px; flex: none; }
.ctrl-lbl { font-size: 12px; color: var(--text-1); min-width: 58px; text-align: right; }
.ctrl-lbl.on { color: #8fffa8; font-weight: 600; }
.ctrl-lbl.lock { color: #ff9aa3; font-weight: 600; }
.foot-tip { font-size: 12px; color: var(--text-1); align-self: center; }
.spacer { flex: 1; }
</style>
