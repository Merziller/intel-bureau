<script setup lang="ts">
/** 可复用覆盖模型/CLI 子表单：支持 OpenAI 兼容 / Anthropic / Codex / Claude Code / Antigravity CLI */
import { computed, ref, watch } from 'vue'
import type { LlmModelItemDTO, LlmOverrideConfig, SettingsDTO } from '@/api/types'
import { api } from '@/api/endpoints'
import { notify } from '@/stores/toast'
import Icon from '../Icon.vue'
import {
  CLI_PROVIDERS,
  DEFAULT_CLI_COMMANDS,
  OVERRIDE_PROVIDER_OPTIONS,
  getOpenAICompatPresets,
  getPresetBaseUrl,
} from './llmMeta'

const props = withDefaults(defineProps<{
  settings: SettingsDTO
  apiKeyMask?: string
  secretScope: 'media_vision' | 'research_override'
  testIdPrefix?: string
  modelPlaceholder?: string
}>(), {
  apiKeyMask: '',
  testIdPrefix: 'override',
  modelPlaceholder: '必填具体模型名，例如 gpt-5.4 / claude-sonnet-4-5',
})

const model = defineModel<LlmOverrideConfig>({ required: true })
const clearApiKey = defineModel<boolean>('clearApiKey', { default: false })

const revealKey = ref(false)
const fetchingModels = ref(false)
const fetchedModels = ref<LlmModelItemDTO[]>([])
const fetchModelsErr = ref('')
const presetNotice = ref(false)
const detectingCli = ref(false)

const presetEntries = computed(() => Object.entries(getOpenAICompatPresets(props.settings)))
const curProvider = computed(() => String(model.value.provider || 'openai_compat').trim() || 'openai_compat')
const isOpenAi = computed(() => curProvider.value === 'openai_compat')
const isAnthropic = computed(() => curProvider.value === 'anthropic')
const isCli = computed(() => CLI_PROVIDERS.has(curProvider.value))

const currentPresetUrlHint = computed(() => {
  if (!isOpenAi.value) return '默认 https://api.anthropic.com'
  const p = String(model.value.preset || 'magpie').trim()
  const url = getPresetBaseUrl(props.settings, p)
  return url ? `留空则用预设地址：${url}` : '请填写完整 https:// 接口地址（如 https://api.example.com/v1）'
})

const cliPlaceholder = computed(() => DEFAULT_CLI_COMMANDS[curProvider.value] ?? 'codex')

function updateField(patch: Partial<LlmOverrideConfig>): void {
  model.value = { ...model.value, ...patch }
}

function onProviderChange(nextProv: string): void {
  fetchedModels.value = []
  fetchModelsErr.value = ''
  presetNotice.value = false
  const next: LlmOverrideConfig = {
    ...model.value,
    provider: nextProv,
  }
  if (CLI_PROVIDERS.has(nextProv) && !String(next.cli_command ?? '').trim()) {
    next.cli_command = DEFAULT_CLI_COMMANDS[nextProv] ?? ''
  }
  model.value = next
}

function onPresetChange(nextPreset: string): void {
  const nextUrl = getPresetBaseUrl(props.settings, nextPreset)
  fetchedModels.value = []
  fetchModelsErr.value = ''
  presetNotice.value = true
  const hasSavedMask = Boolean(props.apiKeyMask)
  if (hasSavedMask) {
    clearApiKey.value = true
  }
  updateField({
    preset: nextPreset,
    base_url: nextPreset === 'custom' ? '' : nextUrl,
    model: '',
    ...(hasSavedMask ? { api_key: '' } : {}),
  })
}

function onModelInput(val: string): void {
  if (val.trim()) presetNotice.value = false
  updateField({ model: val })
}

function onKeyInput(val: string): void {
  if (val.trim()) clearApiKey.value = false
  updateField({ api_key: val })
}

function toggleClearKey(): void {
  if (clearApiKey.value) {
    clearApiKey.value = false
  } else {
    clearApiKey.value = true
    updateField({ api_key: '' })
  }
}

async function fetchModels(): Promise<void> {
  if (fetchingModels.value) return
  fetchingModels.value = true
  fetchModelsErr.value = ''
  try {
    const res = await api.fetchLlmModels({
      provider: curProvider.value,
      preset: String(model.value.preset ?? ''),
      base_url: String(model.value.base_url ?? ''),
      api_key: String(model.value.api_key ?? ''),
      secret_scope: props.secretScope,
      clear_api_key: Boolean(clearApiKey.value),
    })
    if (res.ok && res.models.length) {
      fetchedModels.value = res.models
      notify.ok(`已拉取 ${res.count} 个可用模型`, { detail: `来源：${res.endpoint}` })
    } else {
      fetchedModels.value = []
      fetchModelsErr.value = res.detail || '未能获取到可用模型列表，可直接手动填写模型名'
    }
  } catch (e) {
    fetchModelsErr.value = e instanceof Error ? e.message : '拉取模型列表失败'
  } finally {
    fetchingModels.value = false
  }
}

async function detectCliPath(): Promise<void> {
  if (detectingCli.value || !isCli.value) return
  detectingCli.value = true
  try {
    const res = await api.detectLlmClis()
    const item = res.clis?.[curProvider.value]
    if (item?.found && item.best) {
      updateField({ cli_command: item.best })
      notify.ok(`已填入本机 ${item.kind} 路径`, { detail: item.best })
    } else {
      notify.warn(`未探测到本机 ${cliPlaceholder.value} 可执行文件`, { detail: '可保留默认命令名或手动填绝对路径' })
    }
  } catch { /* toast */ } finally {
    detectingCli.value = false
  }
}

watch(() => props.apiKeyMask, (m) => {
  if (!m) clearApiKey.value = false
})
</script>

<template>
  <div class="ov-form" :data-testid="`${testIdPrefix}-form`">
    <div class="grid-2">
      <label class="field">
        <span class="lbl">模型提供方</span>
        <select
          class="select"
          :value="curProvider"
          :data-testid="`${testIdPrefix}-provider`"
          @change="onProviderChange(($event.target as HTMLSelectElement).value)"
        >
          <option v-for="op in OVERRIDE_PROVIDER_OPTIONS" :key="op.value" :value="op.value">
            {{ op.label }}
          </option>
        </select>
        <span class="help">{{ OVERRIDE_PROVIDER_OPTIONS.find((o) => o.value === curProvider)?.hint }}</span>
      </label>

      <label v-if="isOpenAi" class="field">
        <span class="lbl">服务商预设</span>
        <select
          class="select"
          :value="String(model.preset || 'magpie')"
          :data-testid="`${testIdPrefix}-preset`"
          @change="onPresetChange(($event.target as HTMLSelectElement).value)"
        >
          <option v-for="[k, info] in presetEntries" :key="k" :value="k">{{ info.label }}</option>
        </select>
        <span class="help">切换预设时自动同步默认地址并清空旧模型名</span>
      </label>

      <div v-else-if="isCli" class="field">
        <span class="lbl">CLI 命令或路径</span>
        <div class="act-row">
          <input
            class="input mono"
            type="text"
            spellcheck="false"
            :value="String(model.cli_command ?? '')"
            :placeholder="`默认 ${cliPlaceholder}（可填绝对路径）`"
            :data-testid="`${testIdPrefix}-cli-cmd`"
            @input="updateField({ cli_command: ($event.target as HTMLInputElement).value })"
          />
          <button
            type="button"
            class="btn sm"
            :disabled="detectingCli"
            @click="detectCliPath"
          >
            <Icon name="search" :size="12" />{{ detectingCli ? '探测…' : '自动探测' }}
          </button>
        </div>
        <span class="help">留空或保持默认名将自动从系统 PATH 解析</span>
      </div>
    </div>

    <div v-if="presetNotice && isOpenAi" class="callout warn compact">
      切换服务商后请重新选择或填写对应模型名，避免把旧模型发往新网关<template v-if="clearApiKey">；旧密钥已标记待清除，若新网关复用同一密钥可点「撤销清除」或直接输入新密钥</template>。
    </div>

    <div v-if="isOpenAi || isAnthropic" class="grid-2">
      <label class="field">
        <span class="lbl">接口地址（Base URL）</span>
        <input
          class="input mono"
          type="url"
          spellcheck="false"
          :value="String(model.base_url ?? '')"
          :placeholder="currentPresetUrlHint"
          :data-testid="`${testIdPrefix}-base-url`"
          @input="updateField({ base_url: ($event.target as HTMLInputElement).value })"
        />
      </label>

      <div class="field">
        <span class="lbl">模型名 <span class="req">*</span></span>
        <div class="act-row">
          <input
            class="input mono"
            type="text"
            spellcheck="false"
            :value="String(model.model ?? '')"
            :placeholder="modelPlaceholder"
            :data-testid="`${testIdPrefix}-model`"
            @input="onModelInput(($event.target as HTMLInputElement).value)"
          />
          <button
            v-if="isOpenAi"
            type="button"
            class="btn sm primary"
            :disabled="fetchingModels"
            :data-testid="`${testIdPrefix}-fetch-models`"
            @click="fetchModels"
          >
            <Icon name="refresh" :size="12" />{{ fetchingModels ? '拉取…' : '拉取列表' }}
          </button>
        </div>
        <span v-if="fetchModelsErr" class="err">{{ fetchModelsErr }}</span>
        <span v-else class="help">严格按此模型名调用，绝不私自切换其他模型</span>
      </div>
    </div>

    <div v-else-if="isCli" class="field">
      <label class="lbl">指定模型名（可选）</label>
      <input
        class="input mono"
        type="text"
        spellcheck="false"
        :value="String(model.model ?? '')"
        placeholder="留空则使用本机 CLI 默认配置模型"
        :data-testid="`${testIdPrefix}-model`"
        @input="onModelInput(($event.target as HTMLInputElement).value)"
      />
    </div>

    <div v-if="isOpenAi && fetchedModels.length" class="field">
      <span class="lbl">从拉取结果快速挑选（共 {{ fetchedModels.length }} 个）</span>
      <select
        class="select mono-sel"
        :value="fetchedModels.some((m) => m.id === String(model.model ?? '').trim()) ? String(model.model ?? '').trim() : ''"
        :data-testid="`${testIdPrefix}-models-select`"
        @change="onModelInput(($event.target as HTMLSelectElement).value)"
      >
        <option value="" disabled>点此挑选模型…</option>
        <option v-for="m in fetchedModels" :key="m.id" :value="m.id">
          {{ m.id }}{{ m.owned_by ? ` [${m.owned_by}]` : '' }}
        </option>
      </select>
    </div>

    <div v-if="isOpenAi || isAnthropic" class="field">
      <div class="lbl-row">
        <label class="lbl">
          访问密钥（API Key，{{ isOpenAi ? '本机网关可留空' : '必填或已保存' }}）
          <span class="badge grey">密钥</span>
        </label>
        <button
          v-if="apiKeyMask && !clearApiKey"
          type="button"
          class="btn sm danger"
          :data-testid="`${testIdPrefix}-clear-key`"
          @click="toggleClearKey"
        >清除已存密钥</button>
        <button
          v-else-if="clearApiKey"
          type="button"
          class="btn sm ghost"
          @click="toggleClearKey"
        >撤销清除</button>
      </div>
      <div class="act-row">
        <input
          class="input mono"
          :type="revealKey ? 'text' : 'password'"
          autocomplete="new-password"
          spellcheck="false"
          :value="String(model.api_key ?? '')"
          :placeholder="clearApiKey ? '保存后将清空已存密钥（点右上角「撤销清除」可恢复）' : (apiKeyMask ? `已设置 ${apiKeyMask}（留空保持不变）` : '留空则不使用或复用已保存密钥')"
          :data-testid="`${testIdPrefix}-api-key`"
          @input="onKeyInput(($event.target as HTMLInputElement).value)"
        />
        <button type="button" class="btn sm ghost" @click="revealKey = !revealKey">
          {{ revealKey ? '隐藏' : '显示' }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.ov-form { display: flex; flex-direction: column; gap: 12px; }
.act-row { display: flex; align-items: center; gap: 6px; }
.act-row .input { flex: 1; min-width: 0; }
.lbl-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.compact { padding: 8px 10px; font-size: 12px; }
.mono-sel { font-family: var(--font-num); font-size: 12.5px; }
</style>
