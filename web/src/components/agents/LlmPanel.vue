<script setup lang="ts">
/** 模型提供方：严格锁模（所选即所用）、防预设串台、CLI 自动探测、OpenAI 实时拉取模型列表、测试调用、并发与预算 */
import { computed, ref, watch } from 'vue'
import type { CliDetectItemDTO, ConfigField, LlmModelItemDTO, LlmTestResult, SettingsDTO } from '@/api/types'
import { api } from '@/api/endpoints'
import { SP, mergePatch, patchAt, providerConfigPaths, readFirst } from '@/api/settingsPaths'
import { notify } from '@/stores/toast'
import HudPanel from '../hud/HudPanel.vue'
import SchemaForm from '../ui/SchemaForm.vue'
import Icon from '../Icon.vue'
import { initForm, serializeForm } from '../ui/schemaForm'
import { CLI_PROVIDERS, getPresetBaseUrl, isProviderConfigCloud } from './llmMeta'

const props = defineProps<{ settings: SettingsDTO }>()
const emit = defineEmits<{ saved: [s: SettingsDTO] }>()
const provider = ref('')
const values = ref<Record<string, unknown>>({})
const masks = ref<Record<string, string>>({})
const clearedSecrets = ref<Record<string, boolean>>({})
const concurrency = ref(3)
const maxChunks = ref(40)
const budget = ref(5)
const form = ref<InstanceType<typeof SchemaForm> | null>(null)
const busy = ref(false)
const testing = ref(false)
const result = ref<LlmTestResult | null>(null)
const presetSwitchedNotice = ref(false)
let hydrating = false

// ── 本机 CLI 自动探测（codex_cli / agy_cli / claude_code） ──
const detectingCli = ref(false)
const cliDetectMap = ref<Record<string, CliDetectItemDTO>>({})
const cliDetectErr = ref('')

// ── OpenAI 兼容接口模型列表实时拉取 ──
const fetchingModels = ref(false)
const fetchedModels = ref<LlmModelItemDTO[]>([])
const fetchedEndpoint = ref('')
const fetchModelsErr = ref('')
const fetchModelsHint = ref('')
const modelFilter = ref('')

const providers = computed(() => (props.settings.llm_providers ?? []).filter((p) => p.key !== 'auto'))
const isLegacyAuto = computed(() =>
  provider.value === 'auto'
  || (readFirst<string>(props.settings, SP.llmProvider, '') === 'auto' && provider.value === 'auto')
  || Boolean(props.settings.llm_status?.legacy_auto && provider.value === 'auto'),
)

const schema = computed<ConfigField[]>(() => {
  const raw = providers.value.find((p) => p.key === provider.value)?.config_schema ?? []
  if (provider.value === 'openai_compat') {
    return raw.map((f) => {
      if (f.key === 'model') {
        return {
          ...f,
          required: true,
          placeholder: '必填具体模型名，例如 deepseek-chat / gpt-5.4',
          help: '必填具体模型名（可点右侧「拉取列表」一键挑选）；所选即所用——选免费跑免费、选付费跑付费，绝不私自切换其他模型',
        }
      }
      if (f.key === 'base_url') {
        return {
          ...f,
          placeholder: '留空用当前预设默认地址；自定义网关必填完整地址',
        }
      }
      return f
    })
  }
  if (provider.value === 'anthropic') {
    return raw.map((f) =>
      f.key === 'model'
        ? { ...f, required: true, help: '必填具体模型名；所选即所用——选免费跑免费、选付费跑付费，绝不私自切换其他模型' }
        : f,
    )
  }
  return raw
})

const consent = computed(() => readFirst<boolean>(props.settings, SP.cloudConsent, false) === true)
const isCliProvider = computed(() => CLI_PROVIDERS.has(provider.value))
const currentCliDetect = computed<CliDetectItemDTO | null>(() => cliDetectMap.value[provider.value] ?? null)
const configuredCliMissing = computed(() => {
  const cur = currentCliDetect.value
  if (!cur) return false
  const cmd = String(values.value.command ?? '').trim()
  if (!cmd) return false
  if (cur.configured_missing && cmd === cur.configured) return true
  if ((cmd.includes('\\') || cmd.includes('/')) && cur.candidates.length > 0) {
    const low = cmd.toLowerCase()
    const known = cur.candidates.some((c) => c.path.toLowerCase() === low)
    if (!known && cur.configured_valid === false && cmd === cur.configured) return true
  }
  return false
})

const filteredModels = computed(() => {
  const q = modelFilter.value.trim().toLowerCase()
  if (!q) return fetchedModels.value
  return fetchedModels.value.filter((m) =>
    m.id.toLowerCase().includes(q)
    || m.label.toLowerCase().includes(q)
    || (m.owned_by ?? '').toLowerCase().includes(q))
})

const currentModelInList = computed(() => {
  const cur = String(values.value.model ?? '').trim()
  return !!cur && fetchedModels.value.some((m) => m.id === cur)
})

const isCloud = computed(() => isProviderConfigCloud(provider.value, values.value))

const DESC: Record<string, string> = {
  openai_compat: '支持本机 Magpie (:3425)、禾杨算力、DeepSeek、通义、Kimi、智谱、硅基流动、OpenRouter、Ollama 及自定义网关；支持实时拉取模型列表',
  anthropic: 'Anthropic Messages API（接口地址可改，支持官方或兼容中转）',
  claude_code: '调用本机 claude CLI（自动探测系统 PATH / 注册表最新 PATH / npm 目录），提示词经 stdin 传入',
  codex_cli: '调用本机 codex CLI（只读沙盒模式，自动探测系统 PATH / 注册表最新 PATH 与独立安装目录）',
  agy_cli: '调用本机 Antigravity CLI（自动探测安装路径 + 强制独立隔离沙盒，绝不污染 ~/.gemini/）',
  offline: '不调用任何模型：按关键词、线索词和链接打分，只摘录原文',
}

function resetModelFetch(): void {
  fetchedModels.value = []
  fetchedEndpoint.value = ''
  fetchModelsErr.value = ''
  fetchModelsHint.value = ''
  modelFilter.value = ''
}

function initProvider(key: string, keepModels = false): void {
  hydrating = true
  try {
    const cfg = readFirst<Record<string, unknown>>(props.settings, providerConfigPaths(key), {})
    const activeSchema = providers.value.find((p) => p.key === key)?.config_schema ?? []
    const f = initForm(activeSchema, cfg)
    // OpenAI 兼容若配置为预设且 base_url 留空，展示层直接回显该预设默认地址，避免用户误判当前实际请求终点
    if (key === 'openai_compat' && !String(f.values.base_url ?? '').trim()) {
      const presetUrl = getPresetBaseUrl(props.settings, String(f.values.preset ?? ''))
      if (presetUrl) f.values.base_url = presetUrl
    }
    values.value = f.values
    masks.value = f.masks
    clearedSecrets.value = {}
    presetSwitchedNotice.value = false
    if (!keepModels) resetModelFetch()
    if (CLI_PROVIDERS.has(key) && !cliDetectMap.value[key]) {
      void detectClis(true)
    }
  } finally {
    hydrating = false
  }
}

watch(() => props.settings, (s, prev) => {
  const nextProv = readFirst(s, SP.llmProvider, 'offline')
  const sameProv = prev !== undefined && nextProv === provider.value
  provider.value = nextProv
  concurrency.value = Number(readFirst(s, SP.llmConcurrency, 3))
  maxChunks.value = Number(readFirst(s, SP.llmMaxChunks, 40))
  budget.value = Number(readFirst(s, SP.llmBudgetCny, 5))
  initProvider(provider.value, sameProv)
}, { immediate: true })

watch(provider, (k, old) => {
  if (old !== undefined && k !== old) {
    result.value = null
    initProvider(k)
  }
})

// 切换 OpenAI 兼容预设时（仅用户交互触发）：同步重置 base_url，并立刻清空旧 model 防串台
watch(() => values.value.preset, (next, prev) => {
  if (hydrating) return
  if (provider.value === 'openai_compat' && prev !== undefined && next !== prev) {
    const nextPreset = String(next ?? '').trim()
    const prevPreset = String(prev ?? '').trim()
    const nextDefaultUrl = getPresetBaseUrl(props.settings, nextPreset)
    const prevDefaultUrl = getPresetBaseUrl(props.settings, prevPreset)
    const curBaseUrl = String(values.value.base_url ?? '').trim()
    const nextBaseUrl = nextPreset === 'custom'
      ? (curBaseUrl === prevDefaultUrl ? '' : curBaseUrl)
      : nextDefaultUrl
    resetModelFetch()
    const hasSavedMask = Boolean(masks.value.api_key)
    if (hasSavedMask) {
      clearedSecrets.value = { ...clearedSecrets.value, api_key: true }
    }
    values.value = {
      ...values.value,
      base_url: nextBaseUrl,
      model: '',
      ...(hasSavedMask ? { api_key: '' } : {}),
    }
    presetSwitchedNotice.value = true
  }
}, { flush: 'sync' })

watch(() => values.value.model, (next) => {
  if (hydrating) return
  if (String(next ?? '').trim()) {
    presetSwitchedNotice.value = false
  }
}, { flush: 'sync' })

async function detectClis(silent = false): Promise<void> {
  detectingCli.value = true
  cliDetectErr.value = ''
  try {
    const res = await api.detectLlmClis()
    cliDetectMap.value = res.clis ?? {}
    const cur = cliDetectMap.value[provider.value]
    if (!silent && cur) {
      if (cur.found && cur.best) {
        notify.ok(`已探测到 ${cur.candidates.length} 个本机 ${cur.kind} 路径`, { detail: cur.best })
      } else {
        notify.warn(`未探测到本机 ${cur.kind} 可执行文件`, { detail: '请确认已安装并加入系统 PATH，也可手动填写绝对路径' })
      }
    }
  } catch (e) {
    cliDetectErr.value = e instanceof Error ? e.message : '自动探测请求失败'
  } finally {
    detectingCli.value = false
  }
}

function fillCliPath(path: string): void {
  values.value = { ...values.value, command: path }
  notify.ok('已填入命令路径', { detail: '点击右下角「保存」后立即生效' })
}

function resetCliDefault(): void {
  const kind = currentCliDetect.value?.kind
  if (!kind) return
  values.value = { ...values.value, command: kind }
  notify.ok(`已还原默认命令名「${kind}」`, { detail: '点击右下角「保存」后后端将自动探测 PATH / 注册表最新路径' })
}

async function fetchModels(): Promise<void> {
  fetchingModels.value = true
  fetchModelsErr.value = ''
  fetchModelsHint.value = ''
  try {
    const res = await api.fetchLlmModels({
      provider: provider.value,
      preset: String(values.value.preset ?? ''),
      base_url: String(values.value.base_url ?? ''),
      api_key: String(values.value.api_key ?? ''),
      secret_scope: 'llm',
      clear_api_key: Boolean(clearedSecrets.value.api_key),
    })
    if (res.ok && res.models.length) {
      fetchedModels.value = res.models
      fetchedEndpoint.value = res.endpoint
      notify.ok(`已拉取 ${res.count} 个可用模型`, { detail: `来源：${res.endpoint}` })
    } else {
      fetchedModels.value = []
      fetchedEndpoint.value = ''
      fetchModelsErr.value = res.detail || '未能获取到可用模型列表'
      fetchModelsHint.value = res.hint || '可直接在上方的「模型」输入框手动输入具体模型名'
    }
  } catch (e) {
    fetchModelsErr.value = e instanceof Error ? e.message : '拉取模型列表失败'
    fetchModelsHint.value = '请检查接口地址或网络连接，也可直接手动填写模型名'
  } finally {
    fetchingModels.value = false
  }
}

function pickModel(id: string): void {
  if (!id) return
  presetSwitchedNotice.value = false
  values.value = { ...values.value, model: id }
}

async function save(): Promise<void> {
  if (!provider.value || provider.value === 'auto') {
    notify.warn('请先点选下方任一具体模型提供方', { detail: '旧版自动选择已升级为严格锁模，保存前需明确选定提供方' })
    return
  }
  if (form.value && !form.value.validate()) return
  busy.value = true
  try {
    const cfg = serializeForm(schema.value, values.value)
    if (clearedSecrets.value.api_key && !String(cfg.api_key ?? '').trim()) {
      cfg.api_key = null
      cfg.clear_api_key = true
    }
    const parts = [
      patchAt(SP.llmProvider[0], provider.value),
      patchAt(SP.llmConcurrency[0], concurrency.value),
      patchAt(SP.llmMaxChunks[0], maxChunks.value),
      patchAt(SP.llmBudgetCny[0], budget.value),
    ]
    if (schema.value.length) parts.push(patchAt(providerConfigPaths(provider.value)[0]!, cfg))
    const s = await api.updateSettings(mergePatch(...parts))
    presetSwitchedNotice.value = false
    emit('saved', s)
    notify.ok('模型设置已保存', { detail: '系统将严格仅使用当前所选提供方与模型执行' })
  } catch { /* toast */ } finally { busy.value = false }
}

async function test(): Promise<void> {
  if (!provider.value || provider.value === 'auto') {
    notify.warn('请先点选任一模型提供方并保存后再测试')
    return
  }
  testing.value = true
  result.value = null
  try { result.value = await api.testLlm(provider.value || undefined) } catch { /* toast */ } finally { testing.value = false }
}
</script>

<template>
  <HudPanel lite title="模型提供方" code="LLM PROVIDER">
    <div class="lp">
      <div v-if="isLegacyAuto" class="callout warn" data-testid="legacy-auto-banner">
        <b>旧版自动选择已升级为严格锁模</b>，请直接点选下方任一模型提供方并保存，系统将 100% 只跑你选中的模型。
      </div>

      <div class="provs">
        <label v-for="p in providers" :key="p.key" class="pv" :class="{ on: provider === p.key }">
          <input v-model="provider" type="radio" :value="p.key" name="llm-provider" />
          <b>{{ p.label }}</b><span>{{ DESC[p.key] ?? p.key }}</span>
        </label>
      </div>

      <div class="sovereignty-strip" data-testid="strict-mode-banner">
        <Icon name="shield" :size="14" />
        <span>
          <b>所选即所用（严格锁模）：</b>选免费跑免费、选付费跑付费，绝不私自换模或跨服务商跳转；所有 API 与本机 CLI（Claude Code / Codex / AGY）均严格遵守右侧「云端同意」开关，不留暗门。
        </span>
      </div>

      <div v-if="isCloud && !consent" class="callout warn" data-testid="cloud-consent-warn">
        尚未开启右侧「云端同意」：所有云端接口与本机 CLI（Claude Code / Codex / AGY）均严格受此开关约束，未同意前不会发送任何聊天内容，运行时将停留在离线规则。
      </div>

      <div v-if="presetSwitchedNotice && provider === 'openai_compat'" class="callout warn compact" data-testid="preset-switch-notice">
        <b>切换服务商后请重新选择或填写对应模型名</b>（接口地址已同步重置为当前预设默认地址，旧模型名已清空防串台<template v-if="clearedSecrets.api_key">；已切换服务商，旧密钥已标记待清除，若新网关复用同一密钥可点「撤销清除」或直接输入新密钥</template>）。
      </div>

      <SchemaForm
        v-if="schema.length"
        ref="form"
        v-model="values"
        v-model:cleared-secrets="clearedSecrets"
        clearable-secrets
        :fields="schema"
        :masks="masks"
      >
        <template v-if="provider === 'openai_compat'" #action-model>
          <button
            type="button"
            class="btn sm primary"
            :disabled="fetchingModels"
            data-testid="btn-fetch-models-inline"
            @click="fetchModels"
          >
            <Icon name="refresh" :size="12" />{{ fetchingModels ? '拉取中…' : '拉取列表' }}
          </button>
        </template>
      </SchemaForm>

      <!-- 本机 CLI 自动探测面板（Codex / AGY / Claude Code） -->
      <div v-if="isCliProvider" class="assist-box" data-testid="cli-detect-box">
        <div class="assist-head">
          <div class="assist-title">
            <Icon name="terminal" :size="14" />
            <b>本机 CLI 自动探测</b>
            <span v-if="configuredCliMissing" class="badge amber">当前配置路径已失效</span>
            <span v-else-if="currentCliDetect?.found" class="badge green">已发现 {{ currentCliDetect.candidates.length }} 处</span>
            <span v-else-if="currentCliDetect" class="badge amber">未检测到</span>
          </div>
          <div class="row">
            <button v-if="configuredCliMissing" type="button" class="btn sm" data-testid="btn-reset-cli-default" @click="resetCliDefault">
              还原默认名
            </button>
            <button type="button" class="btn sm primary" :disabled="detectingCli" data-testid="btn-detect-cli" @click="detectClis(false)">
              <Icon name="search" :size="13" />{{ detectingCli ? '探测中…' : '自动探测' }}
            </button>
          </div>
        </div>

        <div v-if="configuredCliMissing" class="callout warn compact" data-testid="cli-missing-warn">
          <b>当前命令栏中的旧路径已不存在</b>
          <div class="sub-hint">请点下方「一键填入」或上方「还原默认名」，再点右下角「保存」生效。</div>
        </div>

        <div v-if="cliDetectErr" class="err-line">{{ cliDetectErr }}</div>

        <div v-else-if="currentCliDetect?.candidates?.length" class="cand-list">
          <div v-for="c in currentCliDetect.candidates" :key="c.path" class="cand-row"
            :class="{ active: String(values.command ?? '').trim() === c.path }">
            <div class="cand-meta">
              <div class="cand-tags">
                <span class="badge cyan">{{ c.source }}</span>
                <span v-if="c.version" class="badge grey num">v{{ c.version }}</span>
              </div>
              <code class="cand-path" :title="c.path">{{ c.path }}</code>
            </div>
            <button type="button" class="btn sm" :class="{ primary: String(values.command ?? '').trim() !== c.path }"
              @click="fillCliPath(c.path)">
              {{ String(values.command ?? '').trim() === c.path ? '已填入' : '一键填入' }}
            </button>
          </div>
          <div class="assist-foot">
            即使命令栏保持默认名（<code>{{ currentCliDetect.kind }}</code>），保存与调用时后端也会自动定位探测路径；点击「一键填入」并保存可锁定特定路径。
          </div>
        </div>

        <div v-else-if="currentCliDetect" class="assist-empty">
          已在系统 PATH（含注册表最新 PATH）、npm 全局目录、独立安装目录与常见工具目录中扫描，暂未找到 <code>{{ currentCliDetect.kind }}</code>。
          如已安装在其它位置，请将可执行文件绝对路径直接粘贴到上方命令框。
        </div>
      </div>

      <!-- OpenAI 兼容接口：一键实时拉取模型列表 + 筛选下拉 + 保留手动编辑 -->
      <div v-if="provider === 'openai_compat'" class="assist-box" data-testid="models-fetch-box">
        <div class="assist-head">
          <div class="assist-title">
            <Icon name="bolt" :size="14" />
            <b>在线拉取可用模型列表</b>
            <span v-if="fetchedModels.length" class="badge green num">{{ fetchedModels.length }} 个模型</span>
            <span v-else class="dim-tag">自动请求 &lt;base_url&gt;/models</span>
          </div>
          <button type="button" class="btn sm primary" :disabled="fetchingModels" data-testid="btn-fetch-models" @click="fetchModels">
            <Icon name="refresh" :size="13" />{{ fetchingModels ? '拉取中…' : '拉取模型列表' }}
          </button>
        </div>

        <div v-if="fetchModelsErr" class="callout warn compact">
          <b>{{ fetchModelsErr }}</b>
          <div v-if="fetchModelsHint" class="sub-hint">{{ fetchModelsHint }}</div>
        </div>

        <div v-if="fetchedModels.length" class="models-picker">
          <div class="picker-bar">
            <div class="filter-wrap">
              <Icon name="search" :size="13" class="fi" />
              <input v-model="modelFilter" class="input sm-in" type="text" placeholder="输入关键词筛选模型（如 claude / gpt / deepseek / gemini）" data-testid="models-filter-input" />
            </div>
            <select class="select model-select" :value="currentModelInList ? String(values.model ?? '') : ''"
              data-testid="models-select"
              @change="pickModel(($event.target as HTMLSelectElement).value)">
              <option value="" disabled>从下拉选择模型（匹配 {{ filteredModels.length }} / {{ fetchedModels.length }}）</option>
              <option v-for="m in filteredModels" :key="m.id" :value="m.id">
                {{ m.id }}{{ m.label && m.label !== m.id ? ` · ${m.label}` : '' }}{{ m.owned_by ? ` [${m.owned_by}]` : '' }}
              </option>
            </select>
          </div>
          <div class="model-chips">
            <button v-for="m in filteredModels.slice(0, 24)" :key="m.id" type="button" class="mchip"
              :class="{ on: String(values.model ?? '').trim() === m.id }"
              :title="`${m.id}${m.owned_by ? ' · ' + m.owned_by : ''}`"
              @click="pickModel(m.id)">
              <span class="mono-id">{{ m.id }}</span>
            </button>
            <span v-if="filteredModels.length > 24" class="more-tip">还有 {{ filteredModels.length - 24 }} 个模型，可用上方搜索框或下拉菜单选择</span>
          </div>
          <div class="assist-foot">
            拉取源：<code>{{ fetchedEndpoint }}</code>；选中后会填入上方「模型」栏并严格锁定该模型。点右下角「保存」生效。
          </div>
        </div>

        <div v-else-if="!fetchModelsErr" class="assist-foot">
          点击「拉取列表」可读取当前网关（如本机 Magpie <code>http://127.0.0.1:3425/v1</code> 或云端中转）的真实模型清单；如网关关闭了 <code>/models</code>，直接在上方「模型」框手填具体模型名即可。
        </div>
      </div>

      <div class="grid-3">
        <div class="field"><span class="lbl">并发数</span><input v-model.number="concurrency" class="input num" type="number" min="1" max="8" /><span class="help">同时处理的对话块数，默认 3</span></div>
        <div class="field"><span class="lbl">每次最多块数</span><input v-model.number="maxChunks" class="input num" type="number" min="1" max="200" /><span class="help">超出的块改用离线规则，默认 40</span></div>
        <div class="field"><span class="lbl">单次费用上限（元）</span><input v-model.number="budget" class="input num" type="number" min="0" step="0.5" /><span class="help">按 token 估算；达到后剩余部分改用离线规则，0 表示不限</span></div>
      </div>
      <div v-if="result" class="res" :class="result.ok ? 'ok' : 'bad'" data-testid="llm-test-result">
        <b>{{ result.ok ? '✓ 调用成功' : '✗ 调用失败' }}</b>
        <span class="num">{{ result.provider }}{{ result.model ? ' · ' + result.model : '' }}{{ result.ok ? ` · ${result.latency_ms} ms` : '' }}</span>
        <span class="dt">{{ result.detail }}</span>
      </div>
      <div class="row">
        <button class="btn" :disabled="testing" data-testid="btn-test-llm" @click="test"><Icon name="beaker" />{{ testing ? '调用中…' : '测试调用' }}</button>
        <span class="dim">测试当前所选提供方（使用已保存配置；修改表单后请先保存）</span>
        <span class="spacer" />
        <button class="btn primary" :disabled="busy" data-testid="btn-save-llm" @click="save"><Icon name="check" />{{ busy ? '保存中…' : '保存' }}</button>
      </div>
    </div>
  </HudPanel>
</template>

<style scoped>
.lp { display: flex; flex-direction: column; gap: 14px; padding-top: 4px; }
.provs { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 8px; }
.pv { display: flex; flex-direction: column; gap: 3px; padding: 10px 12px; border: 1px solid var(--line); border-radius: 3px; cursor: pointer; position: relative; }
.pv input { position: absolute; opacity: 0; pointer-events: none; }
.pv b { font-size: 13.5px; color: var(--text-0); }
.pv span { font-size: 11.5px; color: var(--text-2); line-height: 1.5; }
.pv.on { border-color: var(--cyan); background: rgba(34, 228, 255, 0.07); box-shadow: inset 0 0 0 1px rgba(34, 228, 255, 0.2); }
.pv:focus-within { outline: 1px solid var(--cyan); }

.sovereignty-strip {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 12px;
  border: 1px solid rgba(34, 228, 255, 0.25);
  border-radius: 3px;
  background: rgba(34, 228, 255, 0.045);
  font-size: 12px;
  color: var(--text-1);
  line-height: 1.6;
}
.sovereignty-strip :deep(svg) { color: var(--cyan); flex: none; margin-top: 2px; }
.sovereignty-strip b { color: var(--text-0); }

.assist-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid rgba(34, 228, 255, 0.24);
  border-radius: 3px;
  background: rgba(6, 16, 36, 0.65);
}
.assist-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.assist-title { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--text-0); }
.assist-title :deep(svg) { color: var(--cyan); }
.dim-tag { font-size: 11.5px; color: var(--text-2); font-family: var(--font-num); }
.err-line { font-size: 12.5px; color: #ff8a95; }
.assist-empty, .assist-foot { font-size: 12px; color: var(--text-2); line-height: 1.65; }
.assist-empty code, .assist-foot code { font-family: var(--font-num); font-size: 11.5px; color: var(--cyan); background: rgba(34, 228, 255, 0.08); padding: 1px 5px; border-radius: 2px; }

.cand-list { display: flex; flex-direction: column; gap: 8px; }
.cand-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(3, 8, 20, 0.6);
}
.cand-row.active { border-color: rgba(43, 255, 154, 0.45); background: rgba(43, 255, 154, 0.05); }
.cand-meta { display: flex; flex-direction: column; gap: 4px; min-width: 0; flex: 1; }
.cand-tags { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.cand-path {
  font-family: var(--font-num);
  font-size: 11.5px;
  color: var(--text-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.compact { padding: 8px 12px; font-size: 12.5px; }
.sub-hint { margin-top: 3px; font-size: 12px; color: var(--text-1); font-weight: 400; }
.models-picker { display: flex; flex-direction: column; gap: 10px; }
.picker-bar { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.35fr); gap: 8px; }
.filter-wrap { position: relative; display: flex; align-items: center; }
.filter-wrap .fi { position: absolute; left: 9px; color: var(--text-2); pointer-events: none; }
.sm-in { padding-left: 28px; height: 32px; font-size: 12.5px; }
.model-select { height: 32px; font-size: 12.5px; font-family: var(--font-num); }
.model-chips { display: flex; flex-wrap: wrap; gap: 6px; max-height: 116px; overflow-y: auto; padding-right: 2px; }
.mchip {
  padding: 3px 9px;
  border: 1px solid var(--line);
  border-radius: 2px;
  background: rgba(3, 8, 20, 0.65);
  color: var(--text-1);
  font-size: 11.5px;
  cursor: pointer;
  transition: border-color var(--t-fast), color var(--t-fast), background var(--t-fast);
}
.mchip:hover { border-color: var(--cyan); color: var(--text-0); }
.mchip.on { border-color: var(--cyan); background: rgba(34, 228, 255, 0.14); color: var(--cyan); font-weight: 600; }
.mono-id { font-family: var(--font-num); }
.more-tip { align-self: center; font-size: 11.5px; color: var(--text-2); padding-left: 4px; }

.res { display: flex; flex-wrap: wrap; gap: 10px; align-items: baseline; padding: 10px 12px; font-size: 13px; border: 1px solid var(--line); background: rgba(4, 12, 28, 0.5); }
.res.ok { border-color: rgba(43, 255, 154, 0.35); }
.res.ok b { color: var(--green); }
.res.bad { border-color: rgba(255, 77, 94, 0.4); }
.res.bad b { color: var(--red); }
.res .dt { flex-basis: 100%; color: var(--text-1); font-size: 12.5px; }
</style>
