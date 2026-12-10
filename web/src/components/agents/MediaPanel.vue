<script setup lang="ts">
/** 图片与文档（V2_KNOWLEDGE §6 media.*）：支持 Windows 本机 OCR 与视觉模型（默认跟随主模型/CLI + 自由单独覆盖） */
import { computed, ref, watch } from 'vue'
import type { ConfigField, LlmOverrideConfig, SettingsDTO, VisionMode } from '@/api/types'
import { api } from '@/api/endpoints'
import { MEDIA_DEFAULTS, SP, getAt, mediaPath, patchAt, readFirst } from '@/api/settingsPaths'
import { notify } from '@/stores/toast'
import HudPanel from '../hud/HudPanel.vue'
import SchemaForm from '../ui/SchemaForm.vue'
import SegPicker from '../ui/SegPicker.vue'
import Icon from '../Icon.vue'
import OverrideLlmForm from './OverrideLlmForm.vue'
import { initForm, serializeForm } from '../ui/schemaForm'
import {
  CLI_PROVIDERS,
  formatActiveMainLlm,
  isMainLlmCloud,
  isProviderConfigCloud,
  normalizeOverrideConfig,
} from './llmMeta'

const props = defineProps<{ settings: SettingsDTO }>()
const emit = defineEmits<{ saved: [s: SettingsDTO] }>()
const D = MEDIA_DEFAULTS
const FIELDS: ConfigField[] = [
  { key: 'enabled', label: '提取群里的图片和文档', type: 'bool', default: D.enabled },
  { key: 'ocr', label: '图片文字识别（OCR）', type: 'select', default: D.ocr, options: [
    { value: 'windows', label: 'Windows 本机 OCR（离线，默认）' },
    { value: 'llm', label: '视觉模型（跟随主模型或单独指定）' },
    { value: 'off', label: '关闭' },
  ] },
  { key: 'max_images', label: '每次最多图片', type: 'number', default: D.max_images, help: '只处理被情报引用的图片，默认 40' },
  { key: 'max_files', label: '每次最多文档', type: 'number', default: D.max_files, help: '默认 15' },
  { key: 'max_file_mb', label: '单个文件上限（MB）', type: 'number', default: D.max_file_mb, help: '超过的只记文件名，不下载，默认 20' },
]
const RANGE: Record<string, [number, number]> = { max_images: [0, 500], max_files: [0, 200], max_file_mb: [1, 200] }
const VISION_MODE_OPTIONS: { value: VisionMode; label: string }[] = [
  { value: 'follow_llm', label: '跟随上方主模型 / CLI（默认）' },
  { value: 'custom', label: '自定义单独指定视觉模型 / CLI' },
]

const values = ref<Record<string, unknown>>({})
const visionMode = ref<VisionMode>('follow_llm')
const visionLlm = ref<LlmOverrideConfig>({
  provider: 'openai_compat',
  preset: 'magpie',
  base_url: '',
  model: '',
  api_key: '',
  cli_command: '',
})
const visionKeyMask = ref('')
const clearVisionKey = ref(false)
const form = ref<InstanceType<typeof SchemaForm> | null>(null)
const busy = ref(false)

const consent = computed(() => readFirst<boolean>(props.settings, SP.cloudConsent, false) === true)
const activeMainLlmLabel = computed(() => formatActiveMainLlm(props.settings))
const visionIsCloud = computed(() => {
  if (values.value.ocr !== 'llm') return false
  if (visionMode.value === 'follow_llm') return isMainLlmCloud(props.settings)
  return isProviderConfigCloud(String(visionLlm.value.provider || 'openai_compat'), visionLlm.value)
})

watch(() => props.settings, (s) => {
  const mediaSec = (getAt(s, mediaPath) ?? {}) as Record<string, unknown>
  values.value = initForm(FIELDS, { ...D, ...mediaSec }).values
  visionMode.value = mediaSec.vision_mode === 'custom' ? 'custom' : 'follow_llm'
  const norm = normalizeOverrideConfig(mediaSec.vision_llm)
  visionLlm.value = norm.config
  visionKeyMask.value = norm.apiKeyMask
  clearVisionKey.value = false
}, { immediate: true })

async function save(): Promise<void> {
  if (form.value && !form.value.validate()) return
  const out = serializeForm(FIELDS, values.value)
  for (const [k, [lo, hi]] of Object.entries(RANGE)) {
    const v = out[k]
    out[k] = typeof v === 'number' && Number.isFinite(v) ? Math.min(hi, Math.max(lo, Math.round(v))) : (D as Record<string, unknown>)[k]
  }

  const vProv = String(visionLlm.value.provider || 'openai_compat').trim()
  if (out.ocr === 'llm' && visionMode.value === 'custom') {
    if ((vProv === 'openai_compat' || vProv === 'anthropic') && !String(visionLlm.value.model ?? '').trim()) {
      notify.warn('请填写自定义视觉模型名', { detail: '所选即所用，不会私自替你挑模型；或切回「跟随上方主模型 / CLI」' })
      return
    }
    if (vProv === 'openai_compat' && visionLlm.value.preset === 'custom' && !String(visionLlm.value.base_url ?? '').trim()) {
      notify.warn('自定义网关请填写接口地址（Base URL）')
      return
    }
  }

  const vPayload: Record<string, unknown> = {
    provider: vProv,
    preset: vProv === 'openai_compat' ? String(visionLlm.value.preset || 'magpie').trim() : '',
    base_url: vProv === 'openai_compat' || vProv === 'anthropic' ? String(visionLlm.value.base_url ?? '').trim() : '',
    model: String(visionLlm.value.model ?? '').trim(),
    cli_command: CLI_PROVIDERS.has(vProv) ? String(visionLlm.value.cli_command ?? '').trim() : '',
  }
  const enteredKey = String(visionLlm.value.api_key ?? '').trim()
  if (clearVisionKey.value && !enteredKey) {
    vPayload.api_key = null
    out.clear_vision_api_key = true
  } else if (enteredKey) {
    vPayload.api_key = enteredKey
  }

  out.vision_mode = visionMode.value
  out.vision_llm = vPayload

  busy.value = true
  try {
    const s = await api.updateSettings(patchAt(mediaPath, out))
    clearVisionKey.value = false
    emit('saved', s)
    notify.ok('图片与文档设置已保存', { detail: '下一次运行开始生效' })
  } catch { /* toast */ } finally { busy.value = false }
}
</script>

<template>
  <HudPanel lite title="图片与文档" code="MEDIA" :accent="values.enabled ? 'var(--cyan)' : 'var(--text-2)'">
    <div class="mp">
      <div v-if="visionIsCloud && !consent" class="callout warn" data-testid="media-consent-warn">
        当前所选视觉模型属于云端服务，但尚未开启「云端同意」：运行时会自动回退免费的 Windows 本机 OCR（非 Windows 环境则跳过），绝不擅自发送图片。
      </div>

      <SchemaForm ref="form" v-model="values" :fields="FIELDS" />

      <div v-if="values.ocr === 'llm'" class="vision-box" data-testid="media-vision-box">
        <div class="vb-head">
          <span class="lbl">视觉模型通道</span>
          <SegPicker v-model="visionMode" :options="VISION_MODE_OPTIONS" data-testid="media-vision-mode" />
        </div>

        <div v-if="visionMode === 'follow_llm'" class="follow-card" data-testid="media-vision-follow">
          <div class="fc-row">
            <Icon name="agents" :size="14" />
            <span>当前跟随：<b class="c-cyan">{{ activeMainLlmLabel }}</b></span>
          </div>
          <p class="fc-hint">若主模型为离线或不支持看图，自动回退免费 Windows OCR。</p>
        </div>

        <div v-else class="custom-wrap" data-testid="media-vision-custom">
          <OverrideLlmForm
            v-model="visionLlm"
            v-model:clear-api-key="clearVisionKey"
            :settings="props.settings"
            :api-key-mask="visionKeyMask"
            secret-scope="media_vision"
            test-id-prefix="media-vision"
            model-placeholder="必填具体看图模型名，如 gpt-5.4 / claude-sonnet-4-5"
          />
        </div>
      </div>

      <ul class="list-reset pts">
        <li><Icon name="image" :size="14" />有用的图片做 OCR，要点写进专题和「图片与文档」板块；表情包照旧丢弃</li>
        <li><Icon name="reports" :size="14" />文档读取正文后提炼要点：PDF、Word、Excel、PPT、TXT、Markdown、CSV、HTML</li>
        <li><Icon name="lock" :size="14" />Windows 本机 OCR 完全离线；选「视觉模型」时默认跟随上方主模型/CLI，也可自由指定其他看图模型或 CLI</li>
      </ul>
      <div class="row"><span class="spacer" /><button class="btn primary" :disabled="busy" data-testid="btn-save-media" @click="save"><Icon name="check" />{{ busy ? '保存中…' : '保存' }}</button></div>
    </div>
  </HudPanel>
</template>

<style scoped>
.mp { display: flex; flex-direction: column; gap: 14px; padding-top: 4px; }
.vision-box {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid rgba(34, 228, 255, 0.25);
  border-radius: 3px;
  background: rgba(5, 13, 30, 0.58);
}
.vb-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.vb-head .lbl { font-size: 12.5px; color: var(--text-0); font-weight: 600; }
.follow-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 9px 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(3, 8, 20, 0.55);
}
.fc-row { display: flex; align-items: center; gap: 7px; font-size: 13px; color: var(--text-0); }
.fc-row :deep(svg) { color: var(--cyan); flex: none; }
.fc-hint { margin: 0; font-size: 12px; color: var(--text-1); line-height: 1.55; }
.custom-wrap { padding-top: 2px; }
.pts { display: flex; flex-direction: column; gap: 6px; font-size: 12.5px; color: var(--text-1); line-height: 1.6; }
.pts li { display: flex; gap: 8px; align-items: flex-start; }
.pts li :deep(svg) { color: var(--cyan); margin-top: 3px; flex: none; }
</style>
