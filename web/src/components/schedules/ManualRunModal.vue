<script setup lang="ts">
/** 手动补采 / 自定义窗口运行弹窗：支持固定回溯小时（24/48/72/168/自定义，不走游标）、平台筛选与仅预览 */
import { computed, ref, watch } from 'vue'
import type { Platform, RunCreate, RunDTO } from '@/api/types'
import { PLATFORM, REAL_PLATFORMS } from '@/utils/meta'
import { live, runNow, running } from '@/stores/live'
import { notify } from '@/stores/toast'
import Modal from '../ui/Modal.vue'
import HudSwitch from '../ui/HudSwitch.vue'
import Icon from '../Icon.vue'

type WindowPreset = 'since_last' | '24' | '48' | '72' | '168' | 'custom'

const props = withDefaults(defineProps<{
  open: boolean
  defaultPreset?: WindowPreset
}>(), {
  defaultPreset: '72',
})

const emit = defineEmits<{ close: []; started: [run: RunDTO] }>()

const PRESETS: { value: WindowPreset; label: string; hint?: string }[] = [
  { value: 'since_last', label: '自上次运行' },
  { value: '24', label: '近 24 小时' },
  { value: '48', label: '近 48 小时' },
  { value: '72', label: '近 72 小时', hint: '推荐补采' },
  { value: '168', label: '近 7 天' },
  { value: 'custom', label: '自定义' },
]

const preset = ref<WindowPreset>('72')
const customHours = ref<number | string>(72)
const selectedPlatforms = ref<Platform[]>([])
const dryRun = ref(false)
const busy = ref(false)

const FIXED_PRESET_MAP: Record<number, WindowPreset> = { 24: '24', 48: '48', 72: '72', 168: '168' }

const hasPlatformStatus = computed(() => (live.overview?.platforms?.length ?? 0) > 0)
const platformEnabledMap = computed<Partial<Record<Platform, boolean>>>(() => {
  const map: Partial<Record<Platform, boolean>> = {}
  for (const p of live.overview?.platforms ?? []) {
    map[p.platform] = p.enabled
  }
  return map
})
const isPlatformDisabled = (p: Platform): boolean => hasPlatformStatus.value && platformEnabledMap.value[p] !== true

watch(() => props.open, (isOpen) => {
  if (!isOpen) return
  preset.value = props.defaultPreset
  if (props.defaultPreset !== 'since_last' && props.defaultPreset !== 'custom') {
    customHours.value = Number(props.defaultPreset)
  } else {
    const cur = Number(customHours.value)
    if (!Number.isFinite(cur) || cur < 1) customHours.value = 72
  }
  selectedPlatforms.value = []
  dryRun.value = false
})

watch(customHours, (val) => {
  if (preset.value === 'since_last') return
  const n = typeof val === 'number' ? val : Number(val)
  if (Number.isInteger(n) && FIXED_PRESET_MAP[n]) {
    preset.value = FIXED_PRESET_MAP[n]
  } else {
    preset.value = 'custom'
  }
})

function pickPreset(p: WindowPreset): void {
  preset.value = p
  if (p !== 'since_last' && p !== 'custom') {
    customHours.value = Number(p)
  }
}

function togglePlatform(p: Platform): void {
  selectedPlatforms.value = selectedPlatforms.value.includes(p)
    ? selectedPlatforms.value.filter((x) => x !== p)
    : [...selectedPlatforms.value, p]
}

const isFixedWindow = computed(() => preset.value !== 'since_last')
const parsedHours = computed(() => {
  const raw = customHours.value
  if (raw === '' || raw === null || raw === undefined) return Number.NaN
  return typeof raw === 'number' ? raw : Number(raw)
})
const hoursValid = computed(() => (
  !isFixedWindow.value
  || (Number.isFinite(parsedHours.value) && Number.isInteger(parsedHours.value) && parsedHours.value >= 1 && parsedHours.value <= 744)
))
const effectiveHours = computed(() => parsedHours.value)

const summaryText = computed(() => {
  const win = isFixedWindow.value
    ? `回溯近 ${hoursValid.value ? effectiveHours.value : '?'} 小时（固定窗口，不走游标）`
    : '自上次成功运行起（最多回溯 72 小时，不走游标）'
  const plat = selectedPlatforms.value.length
    ? selectedPlatforms.value.map((p) => PLATFORM[p].label).join(' / ')
    : '全部已启用平台'
  const mode = dryRun.value ? '仅预览（不推送外发通道）' : '正式出报并按启用通道投递'
  return `${win} · ${plat} · ${mode}`
})

async function submit(): Promise<void> {
  if (busy.value || running.value) return
  if (!hoursValid.value) {
    notify.warn('回溯小时数必须是 1~744 之间的整数')
    return
  }
  const body: RunCreate = { dry_run: dryRun.value }
  if (isFixedWindow.value) body.window_hours = effectiveHours.value
  if (selectedPlatforms.value.length) body.platforms = [...selectedPlatforms.value]

  busy.value = true
  try {
    const r = await runNow(body)
    const detail = [
      isFixedWindow.value ? `固定回溯 ${effectiveHours.value} 小时（不走游标）` : '自上次运行起重拉（不走游标）',
      dryRun.value ? '仅预览，不会投递外发通道' : undefined,
    ].filter(Boolean).join(' · ')
    notify.ok('已启动手动运行', { detail })
    emit('started', r)
    emit('close')
  } catch {
    /* 错误由 client 弹出 toast */
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :open="open" title="手动补采 / 指定窗口运行" code="MANUAL RUN" :width="580" @close="emit('close')">
    <div class="mr">
      <div class="callout info">
        手动运行会按所选时间窗口<b>完整重拉消息（不走群游标）</b>，已入库消息自动去重跳过，适合微信解密恢复或补采漏采时段（如近 72 小时）。
      </div>

      <div class="field">
        <span class="lbl">采集窗口</span>
        <div class="preset-grid" role="radiogroup" aria-label="采集窗口预设">
          <button
            v-for="p in PRESETS"
            :key="p.value"
            type="button"
            role="radio"
            class="pbtn"
            :class="{ on: preset === p.value }"
            :aria-checked="preset === p.value"
            :data-testid="`manual-window-${p.value}`"
            @click="pickPreset(p.value)"
          >
            <span>{{ p.label }}</span>
            <em v-if="p.hint">{{ p.hint }}</em>
          </button>
        </div>

        <div v-if="isFixedWindow" class="hours-row">
          <label class="hlbl" for="manual-window-hours">回溯小时数</label>
          <input
            id="manual-window-hours"
            v-model.number="customHours"
            class="input num hinput"
            :class="{ invalid: !hoursValid }"
            type="number"
            min="1"
            max="744"
            step="1"
            data-testid="manual-window-hours-input"
          />
          <span class="dim">小时（1~744，最大 31 天；固定窗口，不受上次运行游标限制）</span>
        </div>
        <div v-else class="help">从上次成功运行的结束时间开始，最多回溯 72 小时（不走群游标）。</div>
      </div>

      <div class="field">
        <span class="lbl">平台范围</span>
        <div class="row wrap">
          <button
            type="button"
            class="pill"
            :class="{ on: selectedPlatforms.length === 0 }"
            @click="selectedPlatforms = []"
          >全部已启用平台</button>
          <button
            v-for="p in REAL_PLATFORMS"
            :key="p"
            type="button"
            class="pill"
            :class="{ on: selectedPlatforms.includes(p), dis: isPlatformDisabled(p) }"
            :style="{ '--c': PLATFORM[p].color }"
            :title="isPlatformDisabled(p) ? '该平台当前未启用采集（仅读取已入库消息）' : ''"
            @click="togglePlatform(p)"
          >{{ PLATFORM[p].label }}<small v-if="isPlatformDisabled(p)" class="pdis">未启用</small></button>
        </div>
        <span class="help">可只勾选「微信」单独补采漏采微信群，留默认则采集全部已启用平台的白名单群。</span>
      </div>

      <div class="field">
        <div class="switch-row">
          <HudSwitch v-model="dryRun" label="仅预览（不推送外发通道）" />
          <span class="dim">开启后仍会采数、分析并归档本地报告，但不会向飞书群/邮箱等外部通道推送</span>
        </div>
      </div>

      <div class="preview-bar" data-testid="manual-run-summary">
        <Icon name="pulse" :size="14" />
        <span>{{ summaryText }}</span>
      </div>

      <div v-if="running" class="callout warn">
        当前已有运行正在进行，请先等待结束或在大屏顶栏取消后再启动新的手动补采。
      </div>
    </div>

    <template #foot>
      <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
      <button
        type="button"
        class="btn primary"
        :disabled="busy || running || !hoursValid"
        data-testid="btn-confirm-manual-run"
        @click="submit"
      >
        <Icon name="play" :size="14" />{{ busy ? '启动中…' : '开始手动运行' }}
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.mr { display: flex; flex-direction: column; gap: 16px; }
.callout.info {
  padding: 10px 12px;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-1);
  border: 1px solid rgba(34, 228, 255, 0.28);
  background: rgba(34, 228, 255, 0.06);
  border-radius: 3px;
}
.callout.info b { color: var(--cyan); }
.preset-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
.pbtn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 36px;
  padding: 0 10px;
  font-size: 12.5px;
  color: var(--text-1);
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.6);
  cursor: pointer;
  transition: border-color var(--t-fast), background var(--t-fast), color var(--t-fast);
}
.pbtn:hover { border-color: var(--cyan); color: var(--text-0); }
.pbtn.on {
  color: var(--cyan);
  border-color: var(--cyan);
  background: rgba(34, 228, 255, 0.14);
  font-weight: 600;
}
.pbtn em {
  font-style: normal;
  font-size: 10.5px;
  padding: 1px 5px;
  border-radius: 2px;
  background: rgba(43, 255, 154, 0.16);
  color: var(--green);
}
.hours-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 6px; }
.hlbl { font-size: 12.5px; color: var(--text-1); }
.hinput { width: 96px; }
.pill { height: 28px; padding: 0 12px; font-size: 12.5px; color: var(--text-2); border: 1px solid var(--line); border-radius: 14px; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; }
.pill.on { color: var(--text-0); border-color: color-mix(in srgb, var(--c, var(--cyan)) 70%, transparent); background: color-mix(in srgb, var(--c, var(--cyan)) 14%, transparent); }
.pill.dis { opacity: 0.6; }
.pdis { font-size: 10px; color: var(--text-2); }
.switch-row { display: flex; flex-direction: column; gap: 6px; }
.preview-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  font-size: 12px;
  color: var(--text-1);
  background: rgba(3, 8, 20, 0.72);
  border: 1px solid var(--line);
  border-radius: 3px;
}
.preview-bar :deep(svg) { color: var(--cyan); flex: none; }
</style>
