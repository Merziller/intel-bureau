<script setup lang="ts">
/** 专题与联网研究（V2_KNOWLEDGE §6）：默认免费内置通用抓取 + 跟随主模型/CLI，支持自由覆盖任意模型或 CLI */
import { computed, ref, watch } from 'vue'
import type { ConfigField, LlmOverrideConfig, SettingsDTO } from '@/api/types'
import { api } from '@/api/endpoints'
import { MAX_FEATURES, RESEARCH_DEFAULTS, RESEARCH_SECRET_KEYS, RUN_GUARDRAILS, SP, getAt, mergePatch, patchAt, readFirst, researchPath } from '@/api/settingsPaths'
import { notify } from '@/stores/toast'
import HudPanel from '../hud/HudPanel.vue'
import HudSwitch from '../ui/HudSwitch.vue'
import SchemaForm from '../ui/SchemaForm.vue'
import Icon from '../Icon.vue'
import OverrideLlmForm from './OverrideLlmForm.vue'
import { initForm, serializeForm } from '../ui/schemaForm'
import {
  CLI_PROVIDERS,
  formatActiveMainLlm,
  formatLlmTargetLabel,
  normalizeOverrideConfig,
} from './llmMeta'

const props = defineProps<{ settings: SettingsDTO }>()
const emit = defineEmits<{ saved: [s: SettingsDTO] }>()
const D = RESEARCH_DEFAULTS

const CORE_FIELDS: ConfigField[] = [
  { key: 'max_features', label: '每天专题篇数（0=不限）', type: 'number', default: MAX_FEATURES.def, help: `0 表示不硬限篇数，按话题质量密度自动成篇；可设 ${MAX_FEATURES.min}~${MAX_FEATURES.max}` },
  { key: 'max_tokens_per_run', label: '单轮 Token 护栏（0=不限）', type: 'number', default: RUN_GUARDRAILS.max_tokens_per_run, help: '防止长尾话题过多导致单轮消耗失控，默认 500000' },
  { key: 'max_duration_sec', label: '单轮最长耗时秒（0=不限）', type: 'number', default: RUN_GUARDRAILS.max_duration_sec, help: '超过该秒数自动降级离线收尾，默认 1800 秒' },
  { key: 'provider', label: '网页搜索引擎', type: 'select', default: D.provider, options: [
    { value: 'follow_llm', label: '免费内置通用抓取（默认，绝不暗自按次扣费）' },
    { value: 'magpie', label: '本机 Magpie 网关搜索（:3425）' },
    { value: 'deepseek', label: 'DeepSeek Search API（官方按次计费 $0.75/千次，需独立密钥）' },
    { value: 'none', label: '不联网（专题不写「扩展研究」）' },
  ] },
  { key: 'enabled', label: '启用联网研究', type: 'bool', default: D.enabled },
  { key: 'per_article_queries', label: '每篇检索词数', type: 'number', default: D.per_article_queries, help: '为每篇专题生成的检索词个数，默认 2' },
  { key: 'max_searches', label: '每次运行最多搜索', type: 'number', default: D.max_searches, help: '达到后其余专题不再联网，默认 30' },
  { key: 'max_fetches', label: '每次运行最多读网页', type: 'number', default: D.max_fetches, help: '读取搜索结果正文的次数上限，默认 30' },
]

const ALL_FIELDS: ConfigField[] = [
  ...CORE_FIELDS,
  { key: 'github_enrich', label: 'GitHub 链接补全星数、语言、简介', type: 'bool', default: D.github_enrich },
  { key: 'x_enrich', label: 'X 链接补全作者、点赞、转发', type: 'bool', default: D.x_enrich },
  { key: 'github_token', label: 'GitHub Token（可选）', type: 'secret' },
  { key: 'deepseek_api_key', label: '独立 DeepSeek Search Key（可选）', type: 'secret' },
]

const NUM_RANGE: Record<string, [number, number]> = {
  max_features: [MAX_FEATURES.min, MAX_FEATURES.max],
  max_tokens_per_run: [0, 50_000_000],
  max_duration_sec: [0, 86400],
  per_article_queries: [1, 3], max_searches: [0, 500], max_fetches: [0, 500],
}

const values = ref<Record<string, unknown>>({})
const masks = ref<Record<string, string>>({})
const form = ref<InstanceType<typeof SchemaForm> | null>(null)
const busy = ref(false)
const revealGh = ref(false)
const clearGhToken = ref(false)
const revealDs = ref(false)
const clearDsKey = ref(false)
const showGhGuide = ref(false)
const showOverride = ref(false)

// ── 研究专用模型 / CLI 覆盖（自由任选任意提供方） ──
const llmOverrideEnabled = ref(false)
const llmOverride = ref<LlmOverrideConfig>({
  provider: 'openai_compat',
  preset: 'magpie',
  base_url: '',
  model: '',
  api_key: '',
  cli_command: '',
})
const overrideKeyMask = ref('')
const clearOverrideKey = ref(false)

const consent = computed(() => readFirst<boolean>(props.settings, SP.cloudConsent, false) === true)
const on = computed(() => values.value.enabled !== false && values.value.provider !== 'none')
const isDeepSeekMode = computed(() => values.value.provider === 'deepseek')
const activeMainLlmLabel = computed(() => formatActiveMainLlm(props.settings))
const overrideSummaryLabel = computed(() =>
  formatLlmTargetLabel(String(llmOverride.value.provider || 'openai_compat'), llmOverride.value),
)

watch(() => props.settings, (s) => {
  const resSec = (getAt(s, researchPath) ?? {}) as Record<string, unknown>
  const cur = {
    ...D,
    ...resSec,
    max_features: readFirst(s, SP.maxFeatures, MAX_FEATURES.def),
    max_tokens_per_run: readFirst(s, SP.maxTokensPerRun, RUN_GUARDRAILS.max_tokens_per_run),
    max_duration_sec: readFirst(s, SP.maxDurationSec, RUN_GUARDRAILS.max_duration_sec),
  }
  const f = initForm(ALL_FIELDS, cur)
  values.value = f.values
  masks.value = f.masks
  clearGhToken.value = false
  clearDsKey.value = false

  llmOverrideEnabled.value = resSec.llm_override_enabled === true
  const norm = normalizeOverrideConfig(resSec.llm_override)
  llmOverride.value = norm.config
  overrideKeyMask.value = norm.apiKeyMask
  clearOverrideKey.value = false
  if (llmOverrideEnabled.value) showOverride.value = true
}, { immediate: true })

watch(llmOverrideEnabled, (enabled) => {
  if (enabled) showOverride.value = true
})

function setVal(key: string, v: unknown): void {
  values.value = { ...values.value, [key]: v }
}

async function save(): Promise<void> {
  if (form.value && !form.value.validate()) return

  const oProv = String(llmOverride.value.provider || 'openai_compat').trim()
  if (llmOverrideEnabled.value) {
    if ((oProv === 'openai_compat' || oProv === 'anthropic') && !String(llmOverride.value.model ?? '').trim()) {
      notify.warn('请填写研究专用覆盖模型名', { detail: '或取消勾选「单独指定研究模型 / CLI」以跟随上方主模型' })
      return
    }
    if (oProv === 'openai_compat' && llmOverride.value.preset === 'custom' && !String(llmOverride.value.base_url ?? '').trim()) {
      notify.warn('自定义网关请填写研究覆盖接口地址（Base URL）')
      return
    }
  }

  const out = serializeForm(ALL_FIELDS, values.value)
  for (const [k, [lo, hi]] of Object.entries(NUM_RANGE)) {
    const v = out[k]
    const def = k === 'max_features' ? MAX_FEATURES.def
      : k === 'max_tokens_per_run' ? RUN_GUARDRAILS.max_tokens_per_run
        : k === 'max_duration_sec' ? RUN_GUARDRAILS.max_duration_sec
          : (D as Record<string, unknown>)[k]
    out[k] = typeof v === 'number' && Number.isFinite(v) ? Math.min(hi, Math.max(lo, Math.round(v))) : def
  }
  const { max_features: mf, max_tokens_per_run: mt, max_duration_sec: md, ...research } = out
  for (const k of RESEARCH_SECRET_KEYS) if (!research[k]) delete research[k]

  const enteredGh = String(values.value.github_token ?? '').trim()
  if (clearGhToken.value && !enteredGh) {
    research.github_token = null
    research.clear_github_token = true
  }
  const enteredDs = String(values.value.deepseek_api_key ?? '').trim()
  if (clearDsKey.value && !enteredDs) {
    research.deepseek_api_key = null
    research.clear_deepseek_api_key = true
  }

  const ovPayload: Record<string, unknown> = {
    provider: oProv,
    preset: oProv === 'openai_compat' ? String(llmOverride.value.preset || 'magpie').trim() : '',
    base_url: oProv === 'openai_compat' || oProv === 'anthropic' ? String(llmOverride.value.base_url ?? '').trim() : '',
    model: String(llmOverride.value.model ?? '').trim(),
    cli_command: CLI_PROVIDERS.has(oProv) ? String(llmOverride.value.cli_command ?? '').trim() : '',
  }
  const enteredOvKey = String(llmOverride.value.api_key ?? '').trim()
  if (clearOverrideKey.value && !enteredOvKey) {
    ovPayload.api_key = null
    research.clear_override_api_key = true
  } else if (enteredOvKey) {
    ovPayload.api_key = enteredOvKey
  }
  research.llm_override_enabled = llmOverrideEnabled.value
  research.llm_override = ovPayload

  busy.value = true
  try {
    const s = await api.updateSettings(mergePatch(
      patchAt(researchPath, research),
      patchAt(SP.maxFeatures[0], mf),
      patchAt(SP.maxTokensPerRun[0], mt),
      patchAt(SP.maxDurationSec[0], md),
    ))
    clearGhToken.value = false
    clearDsKey.value = false
    clearOverrideKey.value = false
    emit('saved', s)
    notify.ok('联网研究设置已保存', { detail: '下一次运行开始生效' })
  } catch { /* toast */ } finally { busy.value = false }
}
</script>

<template>
  <HudPanel lite title="专题与联网研究" code="RESEARCH" :accent="on ? 'var(--cyan)' : 'var(--text-2)'">
    <div class="rp">
      <!-- 醒目胶囊：当前跟随主模型 / CLI + 免费通用抓取说明 -->
      <div class="follow-banner" data-testid="research-follow-banner">
        <div class="fb-head">
          <Icon name="globe" :size="15" />
          <b>{{ llmOverrideEnabled ? '研究大模型：已单独覆盖指定' : '当前跟随上方主模型 / CLI' }}</b>
          <span class="badge" :class="llmOverrideEnabled ? 'green' : 'cyan'">
            {{ llmOverrideEnabled ? overrideSummaryLabel : activeMainLlmLabel }}
          </span>
        </div>
        <p class="fb-desc">
          <b>网页检索与正文抓取默认走免费内置通用抓取（绝不暗自按次扣费）</b>；检索词生成、网页要点提炼默认使用上方主模型 / CLI，也可在下方按需自由指定任意其他模型或 CLI。
        </p>
      </div>

      <div v-if="on && !consent" class="callout warn">尚未开启「云端同意」：联网研究会自动跳过（日志里会说明），专题照常生成，只是没有「扩展研究」一节。</div>

      <!-- 核心研究与预算字段 -->
      <SchemaForm ref="form" v-model="values" :fields="CORE_FIELDS" :masks="masks" />

      <!-- 显式选择 DeepSeek Search 时的计费提醒与独立密钥 -->
      <div v-if="isDeepSeekMode" class="ds-search-box" data-testid="deepseek-search-key-box">
        <div class="callout warn compact">
          <b>DeepSeek Search API 按次计费说明：</b>官方按成功请求计费（$0.75 / 千次），仅在你主动选择本搜索引擎并填写下方独立密钥时才会调用，绝不暗自扣费；切回「免费内置通用抓取」即可完全免费。
        </div>
        <div class="field">
          <div class="lbl-row">
            <label class="lbl" for="rp-ds-key">独立 DeepSeek Search API Key（必填）<span class="badge grey">密钥</span></label>
            <button
              v-if="masks.deepseek_api_key && !clearDsKey"
              type="button"
              class="btn sm danger"
              data-testid="btn-clear-ds-key"
              @click="clearDsKey = true; setVal('deepseek_api_key', '')"
            >清除已存密钥</button>
            <button
              v-else-if="clearDsKey"
              type="button"
              class="btn sm ghost"
              @click="clearDsKey = false"
            >撤销清除</button>
          </div>
          <div class="secret-row">
            <input id="rp-ds-key" class="input mono" :type="revealDs ? 'text' : 'password'" autocomplete="new-password" spellcheck="false"
              :placeholder="clearDsKey ? '保存后将清空已存 DeepSeek Search Key' : (masks.deepseek_api_key ? `已设置 ${masks.deepseek_api_key}（留空保持不变）` : '请填写独立 DeepSeek API Key（sk-...）')"
              :value="String(values.deepseek_api_key ?? '')" @input="clearDsKey = false; setVal('deepseek_api_key', ($event.target as HTMLInputElement).value)" />
            <button type="button" class="btn sm ghost" @click="revealDs = !revealDs">{{ revealDs ? '隐藏' : '显示' }}</button>
          </div>
        </div>
      </div>

      <!-- 高级覆盖：单独指定研究模型 / CLI（支持任意提供方 + 密钥清除） -->
      <div class="override-box" data-testid="research-llm-override-box">
        <div class="override-head">
          <HudSwitch v-model="llmOverrideEnabled" data-testid="switch-research-override">
            <b>高级覆盖：单独指定研究模型 / CLI</b>
          </HudSwitch>
          <button type="button" class="override-expand-btn" data-testid="btn-research-override-toggle" @click="showOverride = !showOverride">
            <span class="ov-tag">{{ llmOverrideEnabled ? overrideSummaryLabel : '默认跟随主模型' }}</span>
            <Icon :name="showOverride ? 'chevronDown' : 'chevronRight'" :size="14" />
          </button>
        </div>

        <div v-if="showOverride || llmOverrideEnabled" class="override-body">
          <p class="help">
            {{ llmOverrideEnabled
              ? '已开启覆盖：联网研究的检索词生成与网页提炼将严格改用下方指定通道；取消上方开关即可恢复跟随主模型。'
              : '未开启时默认跟随上方主模型 / CLI；如需让联网研究专门使用另一款模型或 CLI，打开上方开关后在下方任选通道即可。' }}
          </p>
          <OverrideLlmForm
            v-if="llmOverrideEnabled"
            v-model="llmOverride"
            v-model:clear-api-key="clearOverrideKey"
            :settings="props.settings"
            :api-key-mask="overrideKeyMask"
            secret-scope="research_override"
            test-id-prefix="research-override"
            model-placeholder="必填具体模型名，如 deepseek-chat / claude-sonnet-4-5"
          />
        </div>
      </div>

      <!-- 链接元数据补全专区（与独立研究模型彻底分区） -->
      <div class="sub-card" data-testid="github-enrich-section">
        <div class="sub-head">
          <Icon name="link" :size="14" />
          <b>链接元数据补全（GitHub / X）</b>
          <span class="badge green">直连公开 API · 免费</span>
        </div>
        <div class="switches-grid">
          <div class="sw-item">
            <HudSwitch :model-value="!!values.github_enrich" @update:model-value="setVal('github_enrich', $event)">
              GitHub 链接补全星数、语言、简介
            </HudSwitch>
            <div class="help">
              直连 <code>api.github.com</code> 公开接口获取星数、主语言与简介；未填令牌约 45–60 次/小时，填入免费只读 PAT 后提升至 <b>5,000 次/小时</b>。
            </div>
          </div>
          <div class="sw-item">
            <HudSwitch :model-value="!!values.x_enrich" @update:model-value="setVal('x_enrich', $event)">
              X 链接补全作者、点赞、转发
            </HudSwitch>
            <div class="help">
              通过公开 FxTwitter 接口补全推文正文与互动数据，无需 X API Key。
            </div>
          </div>
        </div>

        <div class="field">
          <div class="lbl-row">
            <label class="lbl" for="rp-gh-token">
              GitHub Token（免费只读 PAT，可选）
              <span class="badge grey">密钥</span>
            </label>
            <div class="gh-actions">
              <button
                v-if="masks.github_token && !clearGhToken"
                type="button"
                class="btn sm danger"
                data-testid="btn-clear-gh-token"
                @click="clearGhToken = true; setVal('github_token', '')"
              >清除已存令牌</button>
              <button
                v-else-if="clearGhToken"
                type="button"
                class="btn sm ghost"
                @click="clearGhToken = false"
              >撤销清除</button>
              <button type="button" class="guide-toggle" data-testid="btn-github-token-guide" @click="showGhGuide = !showGhGuide">
                <Icon :name="showGhGuide ? 'chevronDown' : 'chevronRight'" :size="13" />
                如何获取 GitHub Token？
              </button>
            </div>
          </div>
          <div class="secret-row">
            <input id="rp-gh-token" class="input mono" :type="revealGh ? 'text' : 'password'" autocomplete="new-password" spellcheck="false"
              :placeholder="clearGhToken ? '保存后将清空已存 GitHub Token（点击右侧「撤销清除」可恢复）' : (masks.github_token ? `已设置 ${masks.github_token}（留空保持不变）` : '未填令牌约 45–60 次/小时；填入免费只读 ghp_ / github_pat_ 提升至 5,000 次/小时')"
              :value="String(values.github_token ?? '')" @input="clearGhToken = false; setVal('github_token', ($event.target as HTMLInputElement).value)" />
            <button type="button" class="btn sm ghost" @click="revealGh = !revealGh">{{ revealGh ? '隐藏' : '显示' }}</button>
          </div>
          <span class="help">
            未填令牌约 45–60 次/小时，填入免费只读 PAT 提升至 5,000 次/小时（仅需 Public Repositories 只读权限，切勿勾选写权限）。
          </span>
        </div>

        <!-- 可展开：GitHub Token 获取直达教程 -->
        <div v-if="showGhGuide" class="gh-guide" data-testid="github-token-guide-panel">
          <div class="gh-links">
            <a class="btn sm primary" href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener noreferrer">
              <Icon name="external" :size="12" />直达：Fine-grained Token（推荐）
            </a>
            <a class="btn sm" href="https://github.com/settings/tokens" target="_blank" rel="noopener noreferrer">
              <Icon name="external" :size="12" />直达：Classic Token 页面
            </a>
          </div>
          <div class="gh-note">
            <Icon name="shield" :size="13" />
            <span><b>安全最小权限原则：</b>仅用于读取公开仓库的星数 / 语言 / 简介，<b>不需要勾选任何高危写权限</b>（切勿勾选 <code>repo</code> / <code>delete_repo</code> / <code>admin</code>）。</span>
          </div>
          <div class="gh-steps-grid">
            <div class="gh-col">
              <h4>方式 A：Fine-grained Token（推荐）</h4>
              <ol>
                <li>登录 GitHub，打开上方 <b>Fine-grained Token</b> 链接（或 Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token）。</li>
                <li>Token name 填 <code>intel-bureau</code>，选择合适有效期（如 90 天）。</li>
                <li><b>Repository access</b> 保持默认的 <b>Public Repositories (read-only)</b>。</li>
                <li><b>Permissions 全部保持默认（无需勾选任何写权限）</b>，拉到底部点 <b>Generate token</b>。</li>
                <li>复制生成的 <code>github_pat_...</code>，粘贴到上方输入框后点右下角「保存」。</li>
              </ol>
            </div>
            <div class="gh-col">
              <h4>方式 B：Classic Token（最简）</h4>
              <ol>
                <li>打开 <a href="https://github.com/settings/tokens" target="_blank" rel="noopener noreferrer">github.com/settings/tokens</a> → 点 <b>Generate new token (classic)</b>。</li>
                <li>Note 填 <code>intel-bureau</code>，Expiration 选有效期。</li>
                <li><b>Select scopes 保持全部不勾选</b>（公开仓库元数据无需任何权限勾选项）。</li>
                <li>点击底部 <b>Generate token</b>，复制生成的 <code>ghp_...</code> 字符串。</li>
                <li>粘贴到上方「GitHub Token」输入框并点「保存」（仅保存在本机 <code>config/secrets.yaml</code>）。</li>
              </ol>
            </div>
          </div>
        </div>
      </div>

      <ul class="list-reset pts">
        <li><Icon name="shield" :size="14" />检索词只用话题、工具名、项目名，<b>不会</b>带群名、发言人昵称和手机号</li>
        <li><Icon name="link" :size="14" />提示词原文、提取码、链接由程序从群消息原文复制，不交给模型改写</li>
      </ul>
      <div class="row"><span class="spacer" /><button class="btn primary" :disabled="busy" data-testid="btn-save-research" @click="save"><Icon name="check" />{{ busy ? '保存中…' : '保存' }}</button></div>
    </div>
  </HudPanel>
</template>

<style scoped>
.rp { display: flex; flex-direction: column; gap: 14px; padding-top: 4px; }

.follow-banner {
  padding: 11px 14px;
  border: 1px solid rgba(34, 228, 255, 0.3);
  border-radius: 3px;
  background: linear-gradient(135deg, rgba(34, 228, 255, 0.08), rgba(139, 92, 255, 0.05));
}
.fb-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 13px; color: var(--text-0); margin-bottom: 5px; }
.fb-head :deep(svg) { color: var(--cyan); }
.fb-desc { margin: 0; font-size: 12px; color: var(--text-1); line-height: 1.65; }
.fb-desc b { color: var(--green); }

.ds-search-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 11px 13px;
  border: 1px solid rgba(255, 176, 32, 0.35);
  border-radius: 3px;
  background: rgba(255, 176, 32, 0.04);
}
.compact { padding: 8px 10px; font-size: 12px; }

.sub-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(5, 13, 30, 0.55);
}
.sub-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 13px; color: var(--text-0); }
.sub-head :deep(svg) { color: var(--cyan); }
.switches-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.sw-item { display: flex; flex-direction: column; gap: 4px; }
.sw-item code { font-family: var(--font-num); font-size: 11.5px; color: var(--cyan); background: rgba(34, 228, 255, 0.08); padding: 1px 4px; border-radius: 2px; }

.lbl-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.gh-actions { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.secret-row { display: flex; gap: 6px; }
.secret-row .input { flex: 1; min-width: 0; }
.guide-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--cyan);
  background: rgba(34, 228, 255, 0.08);
  border: 1px solid rgba(34, 228, 255, 0.3);
  border-radius: 3px;
  padding: 2px 9px;
  cursor: pointer;
}
.guide-toggle:hover { background: rgba(34, 228, 255, 0.16); }

.gh-guide {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border: 1px solid rgba(34, 228, 255, 0.28);
  border-radius: 3px;
  background: rgba(3, 9, 22, 0.85);
}
.gh-links { display: flex; gap: 8px; flex-wrap: wrap; }
.gh-links a { text-decoration: none; }
.gh-note {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 8px 10px;
  border-radius: 3px;
  border: 1px solid rgba(43, 255, 154, 0.28);
  background: rgba(43, 255, 154, 0.05);
  font-size: 12px;
  color: var(--text-1);
  line-height: 1.6;
}
.gh-note :deep(svg) { color: var(--green); flex: none; margin-top: 2px; }
.gh-note b { color: var(--text-0); }
.gh-note code, .gh-col code { font-family: var(--font-num); font-size: 11.5px; color: var(--cyan); background: rgba(34, 228, 255, 0.08); padding: 1px 4px; border-radius: 2px; }
.gh-steps-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.gh-col h4 { margin: 0 0 6px; font-size: 12.5px; color: var(--cyan); }
.gh-col ol { margin: 0; padding-left: 18px; font-size: 12px; color: var(--text-1); line-height: 1.7; display: flex; flex-direction: column; gap: 4px; }
.gh-col a { color: var(--cyan); }

.override-box { border: 1px solid rgba(80, 200, 255, 0.24); border-radius: 3px; background: rgba(4, 10, 24, 0.52); }
.override-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 12px;
  flex-wrap: wrap;
}
.override-head b { font-size: 13px; color: var(--text-0); }
.override-expand-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--text-1);
  cursor: pointer;
}
.override-expand-btn:hover { color: var(--text-0); }
.ov-tag { font-size: 11.5px; color: var(--cyan); }
.override-body { padding: 10px 12px 12px; display: flex; flex-direction: column; gap: 10px; border-top: 1px solid rgba(80, 200, 255, 0.12); }

.pts { display: flex; flex-direction: column; gap: 6px; font-size: 12.5px; color: var(--text-1); line-height: 1.6; }
.pts li { display: flex; gap: 8px; align-items: flex-start; }
.pts li :deep(svg) { color: var(--cyan); margin-top: 3px; flex: none; }
.pts b { color: var(--text-0); }
</style>
