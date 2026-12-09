<script setup lang="ts">
/** 系统（UI_DESIGN §5 /system）：体检、日志、链接拓展与可选连接器、隐私、演示数据、特效强度 */
import { computed, onMounted, ref, watch } from 'vue'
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

const settings = ref<SettingsDTO | null>(null)
const seeding = ref(false)
const lastSeed = ref<string>('')
onMounted(async () => { try { settings.value = await api.settings(); live.settings = settings.value } catch { /* toast */ } })
function onSaved(s: SettingsDTO): void { settings.value = s; live.settings = s }
const fxLabel = computed(() => FX_LEVELS.find((o) => o.key === fx.level)?.label ?? '')

// ── 链接拓展与可选连接器（M3） ──
const ghTokenInput = ref('')
const ghTokenMask = ref('')
const revealGhToken = ref(false)
const clearGhToken = ref(false)

const allowTunFakeIp = ref(false)
const proxyUrlInput = ref('')
const proxyUrlMask = ref('')
const clearProxyUrl = ref(false)

const autoBatchPolicy = ref<AutoBatchPolicy>('free_only')
const freeAllowlist = ref<string[]>(['offline', 'ollama/*', 'gptfree-pool/*', 'free/*'])
const maxAiItemsPerDay = ref(25)
const maxTokensPerDay = ref(60000)

const connectorExpanded = ref(false)
const panEnabled = ref(false)
const panBaseUrl = ref('http://127.0.0.1:43120')
const panTokenInput = ref('')
const panTokenMask = ref('')
const revealPanToken = ref(false)
const clearPanToken = ref(false)

const savedPanEnabled = ref(false)
const savedPanBaseUrl = ref('http://127.0.0.1:43120')

const savingLinkEnrich = ref(false)
const probingConnector = ref(false)
const connectorProbe = ref<PanWorkbenchStatusDTO | null>(null)

watch(settings, (s) => {
  if (!s) return
  const r = (s.research ?? {}) as Record<string, unknown>
  const rawGh = String(r.github_token ?? '').trim()
  ghTokenMask.value = rawGh
  ghTokenInput.value = ''
  clearGhToken.value = false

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
  || (panBaseUrl.value.trim() || 'http://127.0.0.1:43120') !== savedPanBaseUrl.value
  || panTokenInput.value.trim().length > 0
  || clearPanToken.value,
)

async function saveLinkEnrichSettings(): Promise<void> {
  const proxy = proxyUrlInput.value.trim()
  if (proxy && !/^(https?|socks5h?):\/\/\S+/i.test(proxy)) {
    notify.warn('本地代理格式不正确', { detail: '请使用 http://、https://、socks5:// 或 socks5h:// 开头，例如 http://127.0.0.1:10809' })
    return
  }
  const baseUrl = panBaseUrl.value.trim() || 'http://127.0.0.1:43120'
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
  if (ghTokenInput.value.trim()) {
    researchPatch.github_token = ghTokenInput.value.trim()
  } else if (clearGhToken.value) {
    researchPatch.github_token = null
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
    base_url: baseUrl.replace(/\/+$/, ''),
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

  savingLinkEnrich.value = true
  try {
    const saved = await api.updateSettings(patch)
    onSaved(saved)
    notify.ok('链接拓展与可选连接器配置已保存')
  } catch { /* toast handled by client */ } finally {
    savingLinkEnrich.value = false
  }
}

async function checkConnectorConnection(): Promise<void> {
  if (probingConnector.value) return
  probingConnector.value = true
  try {
    const res = await request<PanWorkbenchStatusDTO>('GET', '/links/connectors/pan-workbench/status', { silent: true })
    connectorProbe.value = res
    if (!res.enabled) {
      notify.info('外部网盘连接器当前未启用', { detail: '请先开启开关并保存配置后再检测在线状态' })
    } else if (res.online) {
      notify.ok('外部网盘连接器在线', { detail: `${res.base_url}${res.version ? ` · v${res.version}` : ''}` })
    } else {
      notify.warn('外部网盘连接器离线或未启动', { detail: res.detail || `无法连通 ${res.base_url}` })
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
    notify.warn('连接器状态检测失败', { detail: msg })
  } finally {
    probingConnector.value = false
  }
}

async function pickFx(v: FxLevel): Promise<void> {
  setFxLevel(v)
  // 偏好以本机 localStorage 为准；同时尽量写回 settings.app.effects，失败不提示
  try { onSaved(await api.updateSettings(patchAt(SP.effects[0], v), { silent: true })) } catch { /* 后端不认这个字段也没关系 */ }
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
    <HudPanel v-if="settings" lite title="链接拓展与可选连接器" code="LINK ENRICH · CONNECTORS">
      <template #actions>
        <span class="badge" :class="autoBatchPolicy === 'free_only' ? 'green' : 'amber'">
          {{ autoBatchPolicy === 'free_only' ? '免费白名单守护' : '日预算上限模式' }}
        </span>
      </template>

      <div class="le-wrap">
        <div class="le-grid">
          <!-- 左栏：GitHub 免费加速与网络代理 -->
          <section class="le-card">
            <div class="le-card-head">
              <Icon name="globe" :size="15" />
              <h3>GitHub 免费加速与网络代理</h3>
            </div>

            <div class="field">
              <div class="lbl-row">
                <label class="lbl" for="sys-gh-token">
                  GitHub Token（只读 PAT，可选）
                  <span class="badge grey">secrets.yaml</span>
                </label>
                <button
                  v-if="ghTokenMask && !clearGhToken"
                  type="button"
                  class="btn ghost sm"
                  @click="clearGhToken = true; ghTokenInput = ''"
                >清除已存令牌</button>
              </div>
              <div class="secret-row">
                <input
                  id="sys-gh-token"
                  v-model="ghTokenInput"
                  class="input mono"
                  :type="revealGhToken ? 'text' : 'password'"
                  autocomplete="new-password"
                  spellcheck="false"
                  :placeholder="clearGhToken ? '保存后将清空已存 GitHub Token' : (ghTokenMask ? `已设置 ${ghTokenMask}（留空保持不变）` : '填入只读 ghp_ / github_pat_ 可选令牌')"
                  @input="clearGhToken = false"
                />
                <button type="button" class="btn sm ghost" @click="revealGhToken = !revealGhToken">
                  {{ revealGhToken ? '隐藏' : '显示' }}
                </button>
              </div>
              <span class="help">不填按 45 次/小时缓速稳跑，填免费 PAT 提速至 5,000 次/小时（仅需 Public Repositories 只读权限）。</span>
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
              <span class="help">仅服务 GitHub / X 等 6 个白名单域名防 SSRF，其余域名直连；含账号密码时自动写入 secrets.yaml。</span>
            </div>
          </section>

          <!-- 右栏：批量 AI 费用策略 -->
          <section class="le-card">
            <div class="le-card-head">
              <Icon name="shield" :size="15" />
              <h3>批量 AI 费用策略</h3>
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
                <span>仅放行白名单免费引擎（绝不因模型单价标 0 而放行收费云端模型），避免后台批量增强产生意外账单。</span>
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
                <span>允许在下方设置的每日条数与 Token 上限内，自动调用已配置模型提炼干货卡与网站功能画像。</span>
              </button>
            </div>

            <div class="grid-2">
              <label class="field">
                <span class="lbl">每日 AI 增强上限（条）</span>
                <input v-model.number="maxAiItemsPerDay" class="input num" type="number" min="0" max="5000" />
                <span class="help"><code>link_enrich.max_ai_items_per_day</code>（默认 25）</span>
              </label>
              <label class="field">
                <span class="lbl">每日 Token 上限</span>
                <input v-model.number="maxTokensPerDay" class="input num" type="number" min="0" max="50000000" step="1000" />
                <span class="help"><code>link_enrich.max_tokens_per_day</code>（默认 60000）</span>
              </label>
            </div>

            <div class="allowlist-box">
              <span class="dim">免费白名单模型（<code>llm.free_model_allowlist</code>）：</span>
              <div class="al-chips">
                <span v-for="m in freeAllowlist" :key="m" class="chip num">{{ m }}</span>
              </div>
            </div>
          </section>
        </div>

        <!-- 折叠区：可选外部网盘连接器（默认关闭折叠） -->
        <div class="conn-box">
          <button
            type="button"
            class="conn-toggle"
            :aria-expanded="connectorExpanded"
            @click="connectorExpanded = !connectorExpanded"
          >
            <Icon :name="connectorExpanded ? 'chevronDown' : 'chevronRight'" :size="14" />
            <b>可选外部网盘连接器（默认关闭）</b>
            <span class="badge" :class="panEnabled ? 'cyan' : 'grey'">
              {{ panEnabled ? '已启用' : '未启用（社区默认隐藏）' }}
            </span>
            <span class="spacer" />
            <span class="dim">{{ connectorExpanded ? '收起配置' : '展开配置与连接检测' }}</span>
          </button>

          <div v-if="connectorExpanded" class="conn-body">
            <p class="hint-box">
              开源版本默认关闭此连接器，不依赖任何外部网盘服务。开启后可在「资源金库」解锁四线测活分流（6 大核心盘自动转存换链 / 7 种扩展盘仅测活归入拼包池）及外部搜盘源扩充。
            </p>

            <div class="conn-top">
              <HudSwitch v-model="panEnabled">启用外部网盘连接器（connectors.pan_workbench.enabled）</HudSwitch>
              <span v-if="connectorProbe" class="badge" :class="!connectorProbe.enabled ? 'grey' : connectorProbe.online ? 'green' : 'red'">
                {{ !connectorProbe.enabled ? '服务端未启用' : connectorProbe.online ? `在线${connectorProbe.version ? ` · v${connectorProbe.version}` : ''}` : '离线' }}
              </span>
            </div>

            <div class="grid-2">
              <label class="field">
                <span class="lbl">连接器服务地址（base_url）</span>
                <input v-model="panBaseUrl" class="input mono" type="url" placeholder="http://127.0.0.1:43120" />
                <span class="help">默认 <code>http://127.0.0.1:43120</code>，由后端代理转发以规避浏览器跨域限制。</span>
              </label>

              <div class="field">
                <div class="lbl-row">
                  <label class="lbl" for="sys-pan-token">
                    访问令牌（pan_access_token）
                    <span class="badge grey">secrets.yaml</span>
                  </label>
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
                    :placeholder="clearPanToken ? '保存后将清空连接器令牌' : (panTokenMask ? `已设置 ${panTokenMask}（留空保持不变）` : '若连接器开启鉴权则填写访问令牌')"
                    @input="clearPanToken = false"
                  />
                  <button type="button" class="btn sm ghost" @click="revealPanToken = !revealPanToken">
                    {{ revealPanToken ? '隐藏' : '显示' }}
                  </button>
                </div>
              </div>
            </div>

            <div class="row wrap">
              <button type="button" class="btn sm" :disabled="probingConnector" @click="checkConnectorConnection">
                <Icon name="pulse" :size="13" :class="{ spin: probingConnector }" />
                {{ probingConnector ? '检测中…' : '检测连接' }}
              </button>
              <span v-if="panConnectorDirty" class="c-amber">连接器配置有未保存修改，建议先点右下角「保存配置」后再检测。</span>
              <span v-else-if="connectorProbe?.detail" class="dim">{{ connectorProbe.detail }}</span>
            </div>
          </div>
        </div>

        <div class="row">
          <span class="spacer" />
          <button type="button" class="btn primary" :disabled="savingLinkEnrich" @click="saveLinkEnrichSettings">
            <Icon name="check" :size="14" />
            {{ savingLinkEnrich ? '保存中…' : '保存配置' }}
          </button>
        </div>
      </div>
    </HudPanel>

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

.le-wrap { display: flex; flex-direction: column; gap: 14px; padding-top: 4px; }
.le-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; align-items: start; }
.le-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.56);
}
.le-card-head { display: flex; align-items: center; gap: 8px; }
.le-card-head :deep(svg) { color: var(--cyan); }
.le-card-head h3 { margin: 0; font-size: 14px; font-weight: 600; color: var(--text-0); }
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

.conn-box { border: 1px dashed rgba(80, 200, 255, 0.28); border-radius: 3px; background: rgba(4, 10, 24, 0.45); }
.conn-toggle {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  font-size: 13px;
  color: var(--text-0);
  text-align: left;
}
.conn-toggle:hover { background: rgba(34, 228, 255, 0.04); }
.conn-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 12px 14px 14px;
  border-top: 1px solid rgba(80, 200, 255, 0.12);
}
.conn-top { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.spacer { flex: 1; }

@media (max-width: 980px) {
  .two, .le-grid { grid-template-columns: 1fr; }
}
</style>
