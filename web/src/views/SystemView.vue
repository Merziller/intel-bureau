<script setup lang="ts">
/** 系统（UI_DESIGN §5 /system）：云盘工坊连接器、GitHub Token 引导、体检、日志、高级网络与免费模型限额、隐私、演示数据、特效强度 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import type { AutoBatchPolicy, PanWorkbenchStatusDTO, SettingsDTO, SettingsPatch } from '@/api/types'
import { request } from '@/api/client'
import { api } from '@/api/endpoints'
import { SP, patchAt } from '@/api/settingsPaths'
import { app } from '@/stores/app'
import { fx, FX_LEVELS, setFxLevel, type FxLevel } from '@/stores/fx'
import { live, refreshOverview } from '@/stores/live'
import { notify } from '@/stores/toast'
import HudPanel from '@/components/hud/HudPanel.vue'
import HudSwitch from '@/components/ui/HudSwitch.vue'
import DoctorPanel from '@/components/system/DoctorPanel.vue'
import LogPanel from '@/components/system/LogPanel.vue'
import PrivacyPanel from '@/components/system/PrivacyPanel.vue'
import Icon from '@/components/Icon.vue'
import { confirm } from '@/components/ui/confirm'

const route = useRoute()
const settings = ref<SettingsDTO | null>(null)
const seeding = ref(false)
const lastSeed = ref<string>('')
const connectorCardEl = ref<HTMLElement | null>(null)

// ── 对接云盘工坊（顶部显著独立卡片） ──
const panEnabled = ref(false)
const panBaseUrl = ref('http://127.0.0.1:43120')
const panTokenInput = ref('')
const panTokenMask = ref('')
const revealPanToken = ref(false)
const clearPanToken = ref(false)
const savedPanEnabled = ref(false)
const savedPanBaseUrl = ref('http://127.0.0.1:43120')

const savingConnector = ref(false)
const probingConnector = ref(false)
const connectorProbe = ref<PanWorkbenchStatusDTO | null>(null)

// ── 高级网络与免费模型限额设置（默认折叠） ──
const advancedExpanded = ref(false)
const allowTunFakeIp = ref(false)
const proxyUrlInput = ref('')
const proxyUrlMask = ref('')
const clearProxyUrl = ref(false)
const autoBatchPolicy = ref<AutoBatchPolicy>('free_only')
const freeAllowlist = ref<string[]>(['offline', 'ollama/*', 'gptfree-pool/*', 'free/*', 'codex_cli', 'codex_cli/*'])
const maxAiItemsPerDay = ref(25)
const maxTokensPerDay = ref(60000)
const savingAdvanced = ref(false)

function onSaved(s: SettingsDTO): void {
  settings.value = s
  live.settings = s
}

watch(settings, (s) => {
  if (!s) return
  const r = (s.research ?? {}) as Record<string, unknown>
  allowTunFakeIp.value = r.allow_tun_fake_ip === true
  const rawProxy = String(r.proxy_url ?? '').trim()
  if (rawProxy.startsWith('••')) {
    proxyUrlMask.value = rawProxy
    proxyUrlInput.value = ''
  } else {
    proxyUrlMask.value = ''
    proxyUrlInput.value = rawProxy
  }
  clearProxyUrl.value = false

  const llm = (s.llm ?? {}) as Record<string, unknown>
  autoBatchPolicy.value = llm.auto_batch_policy === 'budget_capped' ? 'budget_capped' : 'free_only'
  if (Array.isArray(llm.free_model_allowlist) && llm.free_model_allowlist.length) {
    freeAllowlist.value = llm.free_model_allowlist.map(String).filter(Boolean)
  }

  const le = (s.link_enrich ?? {}) as Record<string, unknown>
  const aiItems = Number(le.max_ai_items_per_day)
  maxAiItemsPerDay.value = Number.isFinite(aiItems) && aiItems >= 0 ? Math.round(aiItems) : 25
  const aiTokens = Number(le.max_tokens_per_day)
  maxTokensPerDay.value = Number.isFinite(aiTokens) && aiTokens >= 0 ? Math.round(aiTokens) : 60000

  const conns = (s.connectors ?? {}) as Record<string, unknown>
  const pw = (conns.pan_workbench ?? {}) as Record<string, unknown>
  const en = pw.enabled === true
  const bu = typeof pw.base_url === 'string' && pw.base_url.trim() ? pw.base_url.trim() : 'http://127.0.0.1:43120'
  panEnabled.value = en
  panBaseUrl.value = bu
  savedPanEnabled.value = en
  savedPanBaseUrl.value = bu
  panTokenMask.value = String(pw.pan_access_token ?? r.pan_access_token ?? '').trim()
  panTokenInput.value = ''
  clearPanToken.value = false
}, { immediate: true })

const panConnectorDirty = computed(() =>
  panEnabled.value !== savedPanEnabled.value
  || (panBaseUrl.value.trim() || 'http://127.0.0.1:43120').replace(/\/+$/, '') !== savedPanBaseUrl.value.replace(/\/+$/, '')
  || panTokenInput.value.trim().length > 0
  || clearPanToken.value,
)

const connectorStatusPill = computed<{ cls: string; text: string }>(() => {
  if (!panEnabled.value) return { cls: 'grey', text: '未开启（可选）' }
  if (probingConnector.value) return { cls: 'cyan', text: '正在检测连接…' }
  if (connectorProbe.value) {
    if (connectorProbe.value.online) {
      return {
        cls: 'green',
        text: `在线${connectorProbe.value.version ? ` · v${connectorProbe.value.version}` : ''}`,
      }
    }
    return { cls: 'amber', text: '未启动（请先打开云盘工坊）' }
  }
  return { cls: 'cyan', text: '已开启' }
})

async function probeConnectorStatus(silent = false): Promise<void> {
  if (probingConnector.value) return
  probingConnector.value = true
  try {
    const res = await request<PanWorkbenchStatusDTO>('GET', '/links/connectors/pan-workbench/status', { silent: true })
    connectorProbe.value = res
    if (!silent) {
      if (!res.enabled) {
        notify.info('云盘工坊连接器当前未开启')
      } else if (res.online) {
        notify.ok('已连通《禾杨云盘工坊》', { detail: `${res.base_url}${res.version ? ` · v${res.version}` : ''}` })
      } else {
        notify.warn('暂未检测到本机《禾杨云盘工坊》运行', { detail: res.detail || `请确认已在 ${res.base_url} 启动云盘工坊` })
      }
    }
  } catch (e) {
    const msg = e instanceof Error ? e.message : '连接检测失败'
    connectorProbe.value = {
      ok: false,
      enabled: panEnabled.value,
      online: false,
      base_url: panBaseUrl.value.trim() || 'http://127.0.0.1:43120',
      detail: msg,
    }
    if (!silent) notify.warn('连接检测失败', { detail: msg })
  } finally {
    probingConnector.value = false
  }
}

async function persistPanConnector(andProbe: boolean): Promise<boolean> {
  const baseUrl = (panBaseUrl.value.trim() || 'http://127.0.0.1:43120').replace(/\/+$/, '')
  if (!/^https?:\/\/\S+/i.test(baseUrl)) {
    notify.warn('连接器地址格式不正确', { detail: '请填写合法的 http:// 或 https:// 地址，默认 http://127.0.0.1:43120' })
    return false
  }
  const panPatch: Record<string, unknown> = {
    enabled: panEnabled.value,
    base_url: baseUrl,
  }
  if (panTokenInput.value.trim()) {
    panPatch.pan_access_token = panTokenInput.value.trim()
  } else if (clearPanToken.value) {
    panPatch.pan_access_token = null
  }
  savingConnector.value = true
  try {
    const saved = await api.updateSettings({ connectors: { pan_workbench: panPatch } })
    onSaved(saved)
    if (!panEnabled.value) {
      connectorProbe.value = { ok: true, enabled: false, online: false, base_url: baseUrl }
      notify.ok('已关闭云盘工坊连接器')
      return true
    }
    if (andProbe) {
      await probeConnectorStatus(false)
    } else {
      notify.ok('云盘工坊连接器配置已保存')
    }
    return true
  } catch {
    return false
  } finally {
    savingConnector.value = false
  }
}

async function onTogglePanSwitch(nextVal: boolean): Promise<void> {
  panEnabled.value = nextVal
  await persistPanConnector(nextVal)
}

async function testConnectorNow(): Promise<void> {
  if (probingConnector.value || savingConnector.value) return
  const baseUrl = (panBaseUrl.value.trim() || 'http://127.0.0.1:43120').replace(/\/+$/, '')
  if (!/^https?:\/\/\S+/i.test(baseUrl)) {
    notify.warn('连接器地址格式不正确', { detail: '请填写合法的 http:// 或 https:// 地址，默认 http://127.0.0.1:43120' })
    return
  }
  const nextEnabled = true
  panEnabled.value = nextEnabled
  const body: Record<string, unknown> = {
    enabled: nextEnabled,
    base_url: baseUrl,
    save: true,
  }
  if (panTokenInput.value.trim()) {
    body.pan_access_token = panTokenInput.value.trim()
  } else if (clearPanToken.value) {
    body.pan_access_token = null
  }
  probingConnector.value = true
  try {
    const res = await request<PanWorkbenchStatusDTO>('POST', '/links/connectors/pan-workbench/test', { body, silent: true })
    connectorProbe.value = res
    try { onSaved(await api.settings({ silent: true })) } catch { /* ignore */ }
    if (res.online) {
      notify.ok('已连通《禾杨云盘工坊》', { detail: `${res.base_url}${res.version ? ` · v${res.version}` : ''}` })
    } else {
      notify.warn('已开启连接器，但暂未检测到本机《禾杨云盘工坊》运行', {
        detail: res.error || res.detail || `请确认已在 ${res.base_url} 启动云盘工坊`,
      })
    }
  } catch (e) {
    const msg = e instanceof Error ? e.message : '连接检测失败'
    connectorProbe.value = {
      ok: false,
      enabled: panEnabled.value,
      online: false,
      base_url: baseUrl,
      detail: msg,
    }
    notify.warn('连接检测失败', { detail: msg })
  } finally {
    probingConnector.value = false
  }
}

async function saveAdvancedSettings(): Promise<void> {
  const proxy = proxyUrlInput.value.trim()
  if (proxy && !/^(https?|socks5h?):\/\/\S+/i.test(proxy)) {
    notify.warn('本地代理格式不正确', { detail: '请使用 http://、https://、socks5:// 或 socks5h:// 开头，例如 http://127.0.0.1:10809' })
    return
  }
  const baseUrl = (panBaseUrl.value.trim() || 'http://127.0.0.1:43120').replace(/\/+$/, '')
  if (!/^https?:\/\/\S+/i.test(baseUrl)) {
    notify.warn('连接器地址格式不正确', { detail: '请填写合法的 http:// 或 https:// 地址，默认 http://127.0.0.1:43120' })
    return
  }
  const itemsLimit = Number.isFinite(maxAiItemsPerDay.value) ? Math.max(0, Math.min(5000, Math.round(maxAiItemsPerDay.value))) : 25
  const tokensLimit = Number.isFinite(maxTokensPerDay.value) ? Math.max(0, Math.min(50_000_000, Math.round(maxTokensPerDay.value))) : 60000
  maxAiItemsPerDay.value = itemsLimit
  maxTokensPerDay.value = tokensLimit

  const researchPatch: Record<string, unknown> = {
    allow_tun_fake_ip: allowTunFakeIp.value,
  }
  if (clearProxyUrl.value) {
    researchPatch.proxy_url = ''
  } else if (proxy) {
    researchPatch.proxy_url = proxy
  } else if (!proxyUrlMask.value) {
    researchPatch.proxy_url = ''
  }

  const panPatch: Record<string, unknown> = {
    enabled: panEnabled.value,
    base_url: baseUrl,
  }
  if (panTokenInput.value.trim()) {
    panPatch.pan_access_token = panTokenInput.value.trim()
  } else if (clearPanToken.value) {
    panPatch.pan_access_token = null
  }

  const patch: SettingsPatch = {
    research: researchPatch,
    llm: {
      auto_batch_policy: autoBatchPolicy.value,
    },
    link_enrich: {
      max_ai_items_per_day: itemsLimit,
      max_tokens_per_day: tokensLimit,
    },
    connectors: {
      pan_workbench: panPatch,
    },
  }

  savingAdvanced.value = true
  try {
    const saved = await api.updateSettings(patch)
    onSaved(saved)
    notify.ok('高级网络与免费模型限额设置已保存')
  } catch { /* toast handled by client */ } finally {
    savingAdvanced.value = false
  }
}

onMounted(async () => {
  try {
    settings.value = await api.settings()
    live.settings = settings.value
    if (panEnabled.value) {
      void probeConnectorStatus(true)
    }
    if (route.query.focus === 'pan-connector' && connectorCardEl.value) {
      connectorCardEl.value.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  } catch { /* toast */ }
})

const fxLabel = computed(() => FX_LEVELS.find((o) => o.key === fx.level)?.label ?? '')
async function pickFx(v: FxLevel): Promise<void> {
  setFxLevel(v)
  try { onSaved(await api.updateSettings(patchAt(SP.effects[0], v), { silent: true })) } catch { /* ignore */ }
}
async function seed(reset: boolean): Promise<void> {
  if (reset && !await confirm({ title: '重置演示数据', message: '会先清除已有的演示群、消息和报告，再重新写入。', detail: '真实平台的数据不受影响。', okText: '重置并写入', danger: true })) return
  seeding.value = true
  try {
    const r = await api.demoSeed(reset)
    lastSeed.value = `已写入 ${r.groups} 个演示群、${r.messages.toLocaleString('en-US')} 条消息`
    notify.ok('演示数据已写入', { detail: lastSeed.value + '。现在可以到大屏点「立即出报」。' })
    refreshOverview()
  } catch { /* toast */ } finally { seeding.value = false }
}
async function clear(): Promise<void> {
  if (!await confirm({ title: '清除演示数据', message: '删除所有演示群及其消息、报告。', detail: '此操作不可撤销；真实平台的数据不受影响。', okText: '清除', danger: true })) return
  try { await api.demoClear(); lastSeed.value = '演示数据已清除'; notify.ok('演示数据已清除'); refreshOverview() } catch { /* toast */ }
}
</script>

<template>
  <div class="page">
    <!-- 顶部显著独立卡片：对接云盘工坊（本地跨盘转存连接器，可选） -->
    <div ref="connectorCardEl" class="top-connector-wrap" :class="{ focus: route.query.focus === 'pan-connector' }">
      <HudPanel lite title="对接云盘工坊（本地跨盘转存连接器，可选）" code="PAN WORKBENCH CONNECTOR">
        <template #actions>
          <span class="badge" :class="connectorStatusPill.cls">
            <i class="st-dot" />
            {{ connectorStatusPill.text }}
          </span>
        </template>

        <div class="pan-top-card">
          <p class="pan-lead">
            开启后，可在「资源金库」页一键把群里收集的网盘链接直接推送到本机《禾杨云盘工坊》测活、转存并换链。开源版本默认关闭，不开启也可正常导出所有资料。
          </p>

          <div class="pan-bar">
            <div class="pan-switch-cell">
              <HudSwitch
                :model-value="panEnabled"
                :disabled="savingConnector"
                @update:model-value="onTogglePanSwitch"
              >
                <b>{{ panEnabled ? '已开启对接' : '开启对接云盘工坊' }}</b>
              </HudSwitch>
            </div>

            <label class="pan-url-field">
              <span class="lbl-inline">本机服务地址</span>
              <input
                v-model="panBaseUrl"
                class="input mono"
                type="url"
                placeholder="http://127.0.0.1:43120"
              />
            </label>

            <div class="pan-acts">
              <button
                v-if="panConnectorDirty"
                type="button"
                class="btn"
                :disabled="savingConnector"
                @click="persistPanConnector(false)"
              >
                <Icon name="check" :size="14" />
                {{ savingConnector ? '保存中…' : '保存地址' }}
              </button>
              <button
                type="button"
                class="btn primary"
                :disabled="probingConnector || savingConnector"
                @click="testConnectorNow"
              >
                <Icon name="pulse" :size="14" :class="{ spin: probingConnector }" />
                {{ probingConnector ? '测试中…' : (panConnectorDirty || !panEnabled ? '开启并测试连接' : '一键测试连接') }}
              </button>
            </div>
          </div>

          <div v-if="connectorProbe?.detail" class="pan-probe-note">
            <Icon :name="connectorProbe.online ? 'check' : 'info'" :size="13" />
            <span>{{ connectorProbe.detail }}</span>
          </div>

          <!-- 一行清晰 GitHub Token 引导（彻底移除重复输入框） -->
          <div class="gh-redirect-strip">
            <Icon name="link" :size="14" class="gh-ico" />
            <span class="gh-txt">
              GitHub 免费访问令牌（PAT）统一在 <b>智能体与研学配置</b> 页管理（未填令牌约 45–60 次/小时，填入免费只读 PAT 提升至 5,000 次/小时）
            </span>
            <RouterLink to="/agents" class="btn sm">
              前往配置 <Icon name="chevronRight" :size="12" />
            </RouterLink>
          </div>

          <!-- 默认折叠：高级网络与免费模型限额设置 -->
          <div class="adv-box">
            <button
              type="button"
              class="adv-toggle"
              :aria-expanded="advancedExpanded"
              @click="advancedExpanded = !advancedExpanded"
            >
              <Icon :name="advancedExpanded ? 'chevronDown' : 'chevronRight'" :size="14" />
              <b>高级网络与免费模型限额设置</b>
              <span class="badge" :class="autoBatchPolicy === 'free_only' ? 'green' : 'amber'">
                {{ autoBatchPolicy === 'free_only' ? '免费白名单守护（不扣费）' : '按日预算上限放行' }}
              </span>
              <span class="spacer" />
              <span class="adv-hint">{{ advancedExpanded ? '收起' : '展开代理、免费模型白名单与每日限额' }}</span>
            </button>

            <div v-if="advancedExpanded && settings" class="adv-body">
              <div class="adv-grid">
                <section class="adv-card">
                  <div class="adv-card-head">
                    <Icon name="globe" :size="14" />
                    <h4>网络代理与连接器鉴权</h4>
                  </div>

                  <div class="field">
                    <HudSwitch v-model="allowTunFakeIp">TUN 代理 DoH 安全验真（allow_tun_fake_ip）</HudSwitch>
                    <span class="help">
                      默认关闭。仅当本机开启 TUN 虚拟网卡且遇到 Fake-IP（198.18.0.0/15）时建议开启，通过公共 DoH 验真公网解析记录以拦截本地 SSRF。
                    </span>
                  </div>

                  <div class="field">
                    <div class="lbl-row">
                      <label class="lbl" for="sys-proxy-url">6 域白名单本地代理（research.proxy_url）</label>
                      <button
                        v-if="proxyUrlMask && !clearProxyUrl"
                        type="button"
                        class="btn ghost sm"
                        @click="clearProxyUrl = true; proxyUrlInput = ''"
                      >清除加密代理</button>
                    </div>
                    <input
                      id="sys-proxy-url"
                      v-model="proxyUrlInput"
                      class="input mono"
                      type="text"
                      spellcheck="false"
                      :placeholder="clearProxyUrl ? '保存后将清空已存代理' : (proxyUrlMask ? `已设置加密代理 ${proxyUrlMask}（留空保持不变）` : 'http://127.0.0.1:10809')"
                      @input="clearProxyUrl = false"
                    />
                    <span class="help">仅服务 GitHub / X 等 6 个白名单域名防 SSRF，其余域名直连；含账密时自动存进 secrets.yaml。</span>
                  </div>

                  <div class="field">
                    <div class="lbl-row">
                      <label class="lbl" for="sys-pan-token">云盘工坊访问令牌（pan_access_token，可选）</label>
                      <button
                        v-if="panTokenMask && !clearPanToken"
                        type="button"
                        class="btn ghost sm"
                        @click="clearPanToken = true; panTokenInput = ''"
                      >清除令牌</button>
                    </div>
                    <div class="secret-row">
                      <input
                        id="sys-pan-token"
                        v-model="panTokenInput"
                        class="input mono"
                        :type="revealPanToken ? 'text' : 'password'"
                        autocomplete="new-password"
                        spellcheck="false"
                        :placeholder="clearPanToken ? '保存后将清空连接器令牌' : (panTokenMask ? `已设置 ${panTokenMask}（留空保持不变）` : '本机默认免密，若开启鉴权再填写')"
                        @input="clearPanToken = false"
                      />
                      <button type="button" class="btn sm ghost" @click="revealPanToken = !revealPanToken">
                        {{ revealPanToken ? '隐藏' : '显示' }}
                      </button>
                    </div>
                  </div>
                </section>

                <section class="adv-card">
                  <div class="adv-card-head">
                    <Icon name="shield" :size="14" />
                    <h4>免费模型守护与每日限额</h4>
                  </div>

                  <div class="policy-radios" role="radiogroup" aria-label="批量 AI 费用策略">
                    <button
                      type="button"
                      role="radio"
                      class="policy-btn"
                      :class="{ on: autoBatchPolicy === 'free_only' }"
                      :aria-checked="autoBatchPolicy === 'free_only'"
                      @click="autoBatchPolicy = 'free_only'"
                    >
                      <div class="pb-top">
                        <b>仅限免费白名单模型（free_only）</b>
                        <span class="badge green">推荐 · 严禁自动扣费</span>
                      </div>
                      <span>仅放行离线规则、Ollama、免费池或免费 CLI，严禁后台自动调用付费 API。</span>
                    </button>

                    <button
                      type="button"
                      role="radio"
                      class="policy-btn"
                      :class="{ on: autoBatchPolicy === 'budget_capped' }"
                      :aria-checked="autoBatchPolicy === 'budget_capped'"
                      @click="autoBatchPolicy = 'budget_capped'"
                    >
                      <div class="pb-top">
                        <b>按日预算上限放行（budget_capped）</b>
                        <span class="badge amber">受日上限约束</span>
                      </div>
                      <span>允许在下方每日条数与 Token 上限内调用已配置模型补全中文简介。</span>
                    </button>
                  </div>

                  <div class="grid-2">
                    <label class="field">
                      <span class="lbl">每日 AI 增强上限（条）</span>
                      <input v-model.number="maxAiItemsPerDay" class="input num" type="number" min="0" max="5000" />
                      <span class="help"><code>max_ai_items_per_day</code>（默认 25）</span>
                    </label>
                    <label class="field">
                      <span class="lbl">每日 Token 上限</span>
                      <input v-model.number="maxTokensPerDay" class="input num" type="number" min="0" max="50000000" step="1000" />
                      <span class="help"><code>max_tokens_per_day</code>（默认 60000）</span>
                    </label>
                  </div>

                  <div class="allowlist-box">
                    <span class="help">免费白名单模型（<code>free_model_allowlist</code>）：</span>
                    <div class="al-chips">
                      <span v-for="m in freeAllowlist" :key="m" class="chip num">{{ m }}</span>
                    </div>
                  </div>
                </section>
              </div>

              <div class="row">
                <span class="spacer" />
                <button type="button" class="btn primary" :disabled="savingAdvanced" @click="saveAdvancedSettings">
                  <Icon name="check" :size="14" />
                  {{ savingAdvanced ? '保存中…' : '保存高级设置' }}
                </button>
              </div>
            </div>
          </div>
        </div>
      </HudPanel>
    </div>

    <div class="two">
      <DoctorPanel />
      <div class="col">
        <HudPanel lite title="特效强度" code="EFFECTS">
          <div class="fx">
            <div class="opts">
              <button v-for="o in FX_LEVELS" :key="o.key" class="op" :class="{ on: fx.chosen === o.key }" :aria-pressed="fx.chosen === o.key" @click="pickFx(o.key)">
                <b>{{ o.label }}</b><span>{{ o.desc }}</span>
              </button>
            </div>
            <div v-if="fx.reducedMotion" class="callout warn">系统开启了「减少动态效果」（prefers-reduced-motion），当前按「关」处理。</div>
            <p class="hint-box">偏好保存在本机浏览器。当前生效：<b class="c-cyan">{{ fxLabel }}</b> · 粒子 <b class="num">{{ fx.particles }}</b> 颗</p>
          </div>
        </HudPanel>
        <HudPanel lite title="演示数据" code="DEMO DATA" accent="var(--demo)">
          <div class="demo">
            <p class="hint-box">写入 9 个演示群（微信 4、QQ 3、飞书 2）× 7 天合成消息，含噪声、跨群转发和一个上升话题，固定随机种子。没有任何外部服务时也能完整跑通出报流程。</p>
            <div v-if="app.mock" class="callout">当前页面本身就在使用前端演示数据（MOCK）：{{ app.mockReason }}</div>
            <div class="row wrap">
              <button class="btn primary" :disabled="seeding" @click="seed(false)"><Icon name="database" />{{ seeding ? '写入中…' : '写入演示数据' }}</button>
              <button class="btn" :disabled="seeding" @click="seed(true)"><Icon name="refresh" />重置并写入</button>
              <button class="btn danger" @click="clear"><Icon name="trash" />清除演示数据</button>
            </div>
            <div v-if="lastSeed" class="dim">{{ lastSeed }}</div>
          </div>
        </HudPanel>
      </div>
    </div>

    <div class="two">
      <PrivacyPanel v-if="settings" :settings="settings" @saved="onSaved" />
      <LogPanel />
    </div>
  </div>
</template>

<style scoped>
.two { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 18px; align-items: start; }
.col { display: flex; flex-direction: column; gap: 18px; }
.fx, .demo { display: flex; flex-direction: column; gap: 12px; padding-top: 4px; }
.opts { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
.op { display: flex; flex-direction: column; gap: 4px; padding: 12px; text-align: left; border: 1px solid var(--line); border-radius: 3px; }
.op b { font-size: 18px; color: var(--text-0); }
.op span { font-size: 11.5px; color: var(--text-2); line-height: 1.5; }
.op.on { border-color: var(--cyan); background: rgba(34, 228, 255, 0.08); box-shadow: inset 0 0 0 1px rgba(34, 228, 255, 0.2), 0 0 14px rgba(34, 228, 255, 0.12); }
.op.on b { color: var(--cyan); }
.hint-box { margin: 0; }
.hint-box b { font-weight: 600; }

.top-connector-wrap.focus :deep(.hud) {
  border-color: var(--cyan);
  box-shadow: 0 0 24px rgba(34, 228, 255, 0.2);
}
.st-dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.pan-top-card { display: flex; flex-direction: column; gap: 12px; padding-top: 4px; }
.pan-lead { margin: 0; font-size: 13px; color: var(--text-1); line-height: 1.65; }
.pan-bar {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.56);
}
.pan-switch-cell { flex: none; }
.pan-switch-cell b { color: var(--text-0); font-weight: 600; }
.pan-url-field {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 260px;
}
.lbl-inline { font-size: 12.5px; color: var(--text-1); white-space: nowrap; }
.pan-acts { display: flex; align-items: center; gap: 8px; flex: none; }
.pan-probe-note {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 12.5px;
  color: var(--text-1);
}
.pan-probe-note :deep(svg) { color: var(--cyan); flex: none; }

.gh-redirect-strip {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 9px 12px;
  border: 1px solid rgba(80, 200, 255, 0.22);
  border-radius: 3px;
  background: rgba(34, 228, 255, 0.045);
  font-size: 12.5px;
  color: var(--text-1);
}
.gh-ico { color: var(--cyan); flex: none; }
.gh-txt { flex: 1; min-width: 240px; line-height: 1.5; }
.gh-txt b { color: var(--text-0); }

.adv-box { border: 1px dashed rgba(80, 200, 255, 0.26); border-radius: 3px; background: rgba(4, 10, 24, 0.45); }
.adv-toggle {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  font-size: 13px;
  color: var(--text-0);
  text-align: left;
}
.adv-toggle:hover { background: rgba(34, 228, 255, 0.04); }
.adv-hint { font-size: 12px; color: var(--text-1); }
.adv-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 14px;
  border-top: 1px solid rgba(80, 200, 255, 0.14);
}
.adv-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; align-items: start; }
.adv-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.56);
}
.adv-card-head { display: flex; align-items: center; gap: 8px; }
.adv-card-head :deep(svg) { color: var(--cyan); }
.adv-card-head h4 { margin: 0; font-size: 13.5px; font-weight: 600; color: var(--text-0); }
.lbl-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.secret-row { display: flex; gap: 6px; }

.policy-radios { display: flex; flex-direction: column; gap: 8px; }
.policy-btn {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 10px 12px;
  text-align: left;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(3, 8, 20, 0.55);
  transition: border-color var(--t-fast), background var(--t-fast);
}
.policy-btn:hover { border-color: rgba(80, 220, 255, 0.35); }
.policy-btn.on {
  border-color: var(--cyan);
  background: rgba(34, 228, 255, 0.08);
  box-shadow: inset 0 0 0 1px rgba(34, 228, 255, 0.16);
}
.pb-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.pb-top b { font-size: 13px; color: var(--text-0); }
.policy-btn > span { font-size: 12px; color: var(--text-1); line-height: 1.55; }

.allowlist-box { display: flex; flex-direction: column; gap: 6px; font-size: 12px; }
.al-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.spacer { flex: 1; }

@media (max-width: 980px) {
  .two, .adv-grid { grid-template-columns: 1fr; }
}
</style>
