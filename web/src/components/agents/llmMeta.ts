import type { LlmOverrideConfig, OpenAICompatPresetDTO, SettingsDTO } from '@/api/types'
import { SP, providerConfigPaths, readFirst } from '@/api/settingsPaths'

export const CLI_PROVIDERS = new Set(['codex_cli', 'agy_cli', 'claude_code'])

export const LLM_PROVIDER_NAMES: Record<string, string> = {
  auto: '自动选择（旧版）',
  openai_compat: 'OpenAI 兼容接口',
  anthropic: 'Anthropic API',
  claude_code: 'Claude Code CLI',
  codex_cli: 'Codex CLI',
  agy_cli: 'Antigravity CLI (agy)',
  offline: '离线规则提取',
}

export const OVERRIDE_PROVIDER_OPTIONS: { value: string; label: string; hint: string }[] = [
  { value: 'openai_compat', label: 'OpenAI 兼容接口', hint: 'Magpie / 禾杨算力 / DeepSeek / Ollama / 硅基流动 / 自定义' },
  { value: 'anthropic', label: 'Anthropic API', hint: 'Anthropic Messages API（地址可改）' },
  { value: 'codex_cli', label: 'Codex CLI', hint: '调用本机 codex 命令' },
  { value: 'claude_code', label: 'Claude Code CLI', hint: '调用本机 claude 命令' },
  { value: 'agy_cli', label: 'Antigravity CLI', hint: '调用本机 agy 命令（独立沙盒）' },
]

export const DEFAULT_CLI_COMMANDS: Record<string, string> = {
  codex_cli: 'codex',
  claude_code: 'claude',
  agy_cli: 'agy',
}

export const DEFAULT_OPENAI_COMPAT_PRESETS: Record<string, OpenAICompatPresetDTO> = {
  magpie: { label: 'Magpie（本机网关 · http://127.0.0.1:3425/v1）', base_url: 'http://127.0.0.1:3425/v1' },
  heyang: { label: '禾杨算力（https://api.heyangai.com/v1）', base_url: 'https://api.heyangai.com/v1' },
  deepseek: { label: 'DeepSeek', base_url: 'https://api.deepseek.com' },
  dashscope: { label: '通义千问（DashScope 兼容模式）', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  moonshot: { label: 'Kimi（月之暗面）', base_url: 'https://api.moonshot.cn/v1' },
  zhipu: { label: '智谱 GLM', base_url: 'https://open.bigmodel.cn/api/paas/v4' },
  siliconflow: { label: '硅基流动', base_url: 'https://api.siliconflow.cn/v1' },
  openrouter: { label: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1' },
  ollama: { label: '本地 Ollama', base_url: 'http://127.0.0.1:11434/v1' },
  custom: { label: '自定义', base_url: '' },
}

export function getOpenAICompatPresets(settings?: SettingsDTO | null): Record<string, OpenAICompatPresetDTO> {
  const remote = settings?.openai_compat_presets
  if (remote && typeof remote === 'object' && Object.keys(remote).length > 0) {
    return { ...DEFAULT_OPENAI_COMPAT_PRESETS, ...remote }
  }
  return DEFAULT_OPENAI_COMPAT_PRESETS
}

export function getPresetBaseUrl(settings: SettingsDTO | null | undefined, presetKey: string): string {
  const key = String(presetKey || '').trim()
  if (!key || key === 'custom') return ''
  const map = getOpenAICompatPresets(settings)
  return String(map[key]?.base_url ?? '').trim()
}

export function isLoopbackUrl(raw: unknown): boolean {
  const s = String(raw ?? '').trim()
  if (!s) return false
  try {
    const h = new URL(s).hostname.toLowerCase()
    return h === '127.0.0.1' || h === 'localhost' || h === '::1' || h === '[::1]'
  } catch {
    return /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(\/|$)/i.test(s)
  }
}

export function isProviderConfigCloud(
  provider: string,
  cfg?: Record<string, unknown> | LlmOverrideConfig | null,
): boolean {
  const p = String(provider || '').trim()
  if (!p || p === 'offline' || p === 'auto') return false
  if (p === 'openai_compat') {
    const baseUrl = String(cfg?.base_url ?? '').trim()
    if (baseUrl) return !isLoopbackUrl(baseUrl)
    const preset = String(cfg?.preset || 'magpie').trim().toLowerCase()
    return preset !== 'magpie' && preset !== 'ollama'
  }
  if (p === 'anthropic') {
    const baseUrl = String(cfg?.base_url ?? '').trim()
    if (baseUrl) return !isLoopbackUrl(baseUrl)
    return true
  }
  return true
}

export function isMainLlmCloud(settings: SettingsDTO | null | undefined): boolean {
  if (!settings) return false
  const prov = readFirst<string>(settings, SP.llmProvider, 'offline')
  if (prov === 'auto') return false
  const cfg = readFirst<Record<string, unknown>>(settings, providerConfigPaths(prov), {})
  return isProviderConfigCloud(prov, cfg)
}

export function formatLlmTargetLabel(
  provider: string,
  cfg?: Record<string, unknown> | LlmOverrideConfig | null,
): string {
  const p = String(provider || '').trim()
  if (!p || p === 'offline') return '离线规则提取（不调用模型）'
  if (p === 'auto') return '旧版自动选择（待升级，当前暂退回离线规则）'
  const nm = LLM_PROVIDER_NAMES[p] ?? p
  const model = String(cfg?.model ?? '').trim()
  if (p === 'openai_compat') {
    if (model) return `OpenAI 兼容 · ${model}`
    const preset = String(cfg?.preset ?? '').trim()
    return preset ? `OpenAI 兼容（${preset} · 未填模型名）` : 'OpenAI 兼容（未填模型名）'
  }
  if (p === 'anthropic') {
    return model ? `Anthropic API · ${model}` : 'Anthropic API（未填模型名）'
  }
  return model ? `${nm} · ${model}` : nm
}

export function formatActiveMainLlm(settings: SettingsDTO | null | undefined): string {
  if (!settings) return '未配置'
  const prov = readFirst<string>(settings, SP.llmProvider, 'offline')
  if (prov === 'auto' || settings.llm_status?.legacy_auto) {
    return '旧版自动选择（待升级，当前暂退回离线规则）'
  }
  const cfg = readFirst<Record<string, unknown>>(settings, providerConfigPaths(prov), {})
  return formatLlmTargetLabel(prov, cfg)
}

export function normalizeOverrideConfig(raw: unknown): {
  config: Required<Pick<LlmOverrideConfig, 'provider' | 'preset' | 'base_url' | 'model' | 'cli_command'>> & { api_key: string }
  apiKeyMask: string
} {
  const src = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const provRaw = String(src.provider ?? '').trim()
  const provider = provRaw || 'openai_compat'
  const preset = String(src.preset ?? 'magpie').trim() || 'magpie'
  const base_url = String(src.base_url ?? '').trim()
  const model = String(src.model ?? '').trim()
  const cli_command = String(src.cli_command ?? '').trim()
  const keyRaw = String(src.api_key ?? '').trim()
  const isMask = keyRaw.startsWith('••')
  return {
    config: {
      provider,
      preset,
      base_url,
      model,
      api_key: isMask ? '' : keyRaw,
      cli_command,
    },
    apiKeyMask: isMask ? keyRaw : '',
  }
}
