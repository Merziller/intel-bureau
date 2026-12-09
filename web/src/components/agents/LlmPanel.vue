<script setup lang="ts">
/** 模型提供方：选择与配置、CLI 自动探测、OpenAI 实时拉取模型列表、测试调用、并发与预算 */
import { computed, ref, watch } from 'vue'
import type { CliDetectItemDTO, LlmModelItemDTO, LlmTestResult, SettingsDTO } from '@/api/types'
import { api } from '@/api/endpoints'
import { SP, mergePatch, patchAt, providerConfigPaths, readFirst } from '@/api/settingsPaths'
import { notify } from '@/stores/toast'
import HudPanel from '../hud/HudPanel.vue'
import SchemaForm from '../ui/SchemaForm.vue'
import Icon from '../Icon.vue'
import { initForm, serializeForm } from '../ui/schemaForm'

const props = defineProps<{ settings: SettingsDTO }>()
const emit = defineEmits<{ saved: [s: SettingsDTO] }>()
const provider = ref('')
const values = ref<Record<string, unknown>>({})
const masks = ref<Record<string, string>>({})
const concurrency = ref(3)
const maxChunks = ref(40)
const budget = ref(5)
const form = ref<InstanceType<typeof SchemaForm> | null>(null)
const busy = ref(false)
const testing = ref(false)
const result = ref<LlmTestResult | null>(null)

// ── 本机 CLI 自动探测（codex_cli / agy_cli / claude_code） ──
const CLI_PROVIDERS = new Set(['codex_cli', 'agy_cli', 'claude_code'])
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

const providers = computed(() => props.settings.llm_providers ?? [])
const schema = computed(() => providers.value.find((p) => p.key === provider.value)?.config_schema ?? [])
const consent = computed(() => readFirst(props.settings, SP.cloudConsent, false))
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

function isLoopbackUrl(raw: unknown): boolean {
  const s = String(raw ?? '').trim()
  if (!s) return false
  try {
    const h = new URL(s).hostname.toLowerCase()
    return h === '127.0.0.1' || h === 'localhost' || h === '::1' || h === '[::1]'
  } catch {
    return /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(\/|$)/i.test(s)
  }
}
const isLocalOpenAICompat = computed(() => {
  const cfg = provider.value === 'openai_compat'
    ? values.value
    : readFirst<Record<string, unknown>>(props.settings, providerConfigPaths('openai_compat'), {})
  const baseUrl = String(cfg?.base_url ?? '').trim()
  if (baseUrl) return isLoopbackUrl(baseUrl)
  const preset = String(cfg?.preset || 'magpie').trim().toLowerCase()
  return preset === 'magpie' || preset === 'ollama'
})
const isCloud = computed(() => {
  if (provider.value === 'offline') return false
  if (provider.value === 'openai_compat') return !isLocalOpenAICompat.value
  if (provider.value === 'auto') return !isLocalOpenAICompat.value
  return true
})
const DESC: Record<string, string> = {
  auto: '优先已配置密钥的 API（含本机 Magpie/Ollama），其次本机 CLI，最后离线规则',
  openai_compat: '置顶 Magpie (:3425) 与禾杨算力，支持实时拉取模型列表；兼容 DeepSeek、通义、Kimi、智谱、硅基流动、OpenRouter、Ollama',
  anthropic: 'Anthropic Messages API（base_url 可改）',
  claude_code: '调用本机 claude CLI（自动探测系统 PATH / 注册表最新 PATH / npm 目录），提示词经 stdin 传入',
  codex_cli: '调用本机 codex CLI（只读沙盒模式，自动探测系统 PATH / 注册表最新 PATH 与独立安装目录）',
  agy_cli: '调用本机 Antigravity CLI（自动探测系统 PATH / 注册表最新 PATH + 强制独立隔离沙盒，绝不污染 ~/.gemini/）',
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
  const cfg = readFirst<Record<string, unknown>>(props.settings, providerConfigPaths(key), {})
  const f = initForm(providers.value.find((p) => p.key === key)?.config_schema ?? [], cfg)
  values.value = f.values
  masks.value = f.masks
  if (!keepModels) resetModelFetch()
  if (CLI_PROVIDERS.has(key) && !cliDetectMap.value[key]) {
    void detectClis(true)
  }
}

watch(() => props.settings, (s, prev) => {
  const nextProv = readFirst(s, SP.llmProvider, 'auto')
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

// 切换 OpenAI 兼容预设时清空上一次拉取的模型候选，防止选错模型
watch(() => values.value.preset, (next, prev) => {
  if (provider.value === 'openai_compat' && prev !== undefined && next !== prev) {
    resetModelFetch()
  }
})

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
    })
    if (res.ok && res.models.length) {
      fetchedModels.value = res.models
      fetchedEndpoint.value = res.endpoint
      notify.ok(`已拉取 ${res.count} 个可用模型`, { detail: `来源：${res.endpoint}` })
    } else {
      fetchedModels.value = []
      fetchedEndpoint.value = ''
      fetchModelsErr.value = res.detail || '未能获取到可用模型列表'
      fetchModelsHint.value = res.hint || '可直接在上方的「模型」输入框手动输入模型名'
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
  values.value = { ...values.value, model: id }
}

async function save(): Promise<void> {
  if (form.value && !form.value.validate()) return
  busy.value = true
  try {
    const cfg = serializeForm(schema.value, values.value)
    const parts = [
      patchAt(SP.llmProvider[0], provider.value),
      patchAt(SP.llmConcurrency[0], concurrency.value),
      patchAt(SP.llmMaxChunks[0], maxChunks.value),
      patchAt(SP.llmBudgetCny[0], budget.value),
    ]
    if (schema.value.length) parts.push(patchAt(providerConfigPaths(provider.value)[0]!, cfg))
    const s = await api.updateSettings(mergePatch(...parts))
    emit('saved', s)
    notify.ok('模型设置已保存')
  } catch { /* toast */ } finally { busy.value = false }
}

async function test(): Promise<void> {
  testing.value = true
  result.value = null
  try { result.value = await api.testLlm(provider.value || undefined) } catch { /* toast */ } finally { testing.value = false }
}
</script>

<template>
  <HudPanel lite title="模型提供方" code="LLM PROVIDER">
    <div class="lp">
      <div class="provs">
        <label v-for="p in providers" :key="p.key" class="pv" :class="{ on: provider === p.key }">
          <input v-model="provider" type="radio" :value="p.key" name="llm-provider" />
          <b>{{ p.label }}</b><span>{{ DESC[p.key] ?? p.key }}</span>
        </label>
      </div>
      <div v-if="isCloud && !consent" class="callout warn">尚未开启「云端同意」：运行时会自动退回离线规则，不会把群聊内容发给云端模型（本机 Claude Code / Codex / AGY CLI 也会将文本送往对应云端模型，同样需要同意）。</div>

      <SchemaForm v-if="schema.length" ref="form" v-model="values" :fields="schema" :masks="masks" />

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
          <div class="sub-hint">例如旧版 Cherry Studio 已卸载或 CLI 已迁移；请点下方「一键填入」或上方「还原默认名」，再点右下角「保存」生效。</div>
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
            即使命令栏保持默认名（<code>{{ currentCliDetect.kind }}</code>），保存与调用时后端也会自动回落使用首位探测路径；点击「一键填入」并保存可锁定特定版本。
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
            拉取源：<code>{{ fetchedEndpoint }}</code>；选中后会同步填入上方「模型」栏，仍可随时手动修改。点右下角「保存」生效。
          </div>
        </div>

        <div v-else-if="!fetchModelsErr" class="assist-foot">
          点击「拉取模型列表」可实时读取本机 Magpie（<code>http://127.0.0.1:3425/v1</code>）、禾杨算力或任意 OpenAI 兼容网关的真实模型清单（留空 API Key 时自动复用已保存密钥）；如目标中转站关闭了 <code>/models</code>，直接在上方「模型」框手打即可。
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
