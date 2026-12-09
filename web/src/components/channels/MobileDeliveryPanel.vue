<script setup lang="ts">
/**
 * 手机阅读模式配置面板（嵌入 /channels 顶部）：
 * - 卡片 1（默认选中）：开箱即用 · 零服务器手机直读（推荐）
 * - 卡片 2（进阶折叠，默认收起）：远程打开电脑工作台（可选）
 * - 存在涉密 NDA 群时常驻红色保护提示条
 */
import { computed, ref, watch } from 'vue'
import { request } from '@/api/client'
import { api } from '@/api/endpoints'
import type {
  DeliverySettings,
  FeishuDocFallback,
  QqStyle,
  RemoteDetectResult,
  RemoteMode,
  RemoteSettings,
  SettingsDTO,
} from '@/api/types'
import { notify } from '@/stores/toast'
import HudPanel from '@/components/hud/HudPanel.vue'
import HudSwitch from '@/components/ui/HudSwitch.vue'
import Icon from '@/components/Icon.vue'

const props = withDefaults(defineProps<{
  settings: SettingsDTO
  confidentialCount?: number
}>(), {
  confidentialCount: 0,
})

const emit = defineEmits<{ saved: [s: SettingsDTO] }>()

const QQ_STYLE_OPTIONS: { value: QqStyle; label: string; badge?: string; desc: string }[] = [
  { value: 'image_brief', label: '竖版高清长图', badge: '推荐', desc: '防吞链防风控，手机长按图片可直接提取文字复制' },
  { value: 'html_file', label: '离线网页文件', desc: '发送单页手机 HTML 文件，微信和系统浏览器点开即读' },
  { value: 'compact_text', label: '精简文字', desc: '仅发核心要点与网盘提取码，不带多余外部链接' },
]

const REMOTE_MODE_OPTIONS: { value: RemoteMode; label: string; badge?: string; desc: string }[] = [
  { value: 'local_only', label: '仅本机', badge: '默认', desc: '只在这台电脑打开工作台，免口令直连，不对外开放' },
  { value: 'lan', label: '家里同一 Wi-Fi 看', desc: '手机和电脑连着同一个路由器时，用局域网地址直接在手机打开' },
  { value: 'tailnet', label: 'Tailscale 异地直连', desc: '电脑和手机登录同一 Tailscale 账号后，出门在外也能加密直连' },
  { value: 'public_tunnel', label: '自有公网域名或隧道', desc: '填写你自己配置好的 HTTPS 公网访问地址' },
]

// ── 卡片 1：delivery.* ──
const hideLoopback = ref(true)
const feishuDocFallback = ref<FeishuDocFallback>('single')
const mobileHtmlEnabled = ref(true)
const mobileHtmlMaxKb = ref(1536)
const qqStyle = ref<QqStyle>('image_brief')
const embedTopNetdisk = ref(10)

// ── 卡片 2：remote.*（默认折叠，防止新手被进阶网络选项吓退） ──
const remoteExpanded = ref(false)
const remoteMode = ref<RemoteMode>('local_only')
const publicBaseUrl = ref('')
const shareLinkTtlHours = ref(72)
const hasPassword = ref(false)
const accessPassword = ref('')
const clearExistingPassword = ref(false)
const revealPassword = ref(false)

// ── 局域网/异地地址探测状态 ──
const detecting = ref(false)
const detectedNet = ref<RemoteDetectResult | null>(null)
const detectNote = ref('')
const busy = ref(false)

function isLoopbackAddress(raw: string): boolean {
  const s = raw.trim()
  if (!s) return false
  try {
    const h = new URL(s).hostname.toLowerCase().replace(/^\[|\]$/g, '')
    return h === 'localhost' || h === '::1' || h === '0.0.0.0' || h.startsWith('127.')
  } catch {
    return /^https?:\/\/(localhost|0\.0\.0\.0|\[::1\]|127\.\d+\.\d+\.\d+)(?::\d+)?(\/|$)/i.test(s)
  }
}

watch(() => props.settings, (s) => {
  const d = (s.delivery ?? {}) as Partial<DeliverySettings>
  hideLoopback.value = d.hide_loopback_links !== false
  feishuDocFallback.value = d.feishu_doc_fallback === 'none' ? 'none' : 'single'
  mobileHtmlEnabled.value = d.mobile_html?.enabled !== false
  mobileHtmlMaxKb.value = typeof d.mobile_html?.max_size_kb === 'number' && Number.isFinite(d.mobile_html.max_size_kb)
    ? d.mobile_html.max_size_kb
    : 1536
  qqStyle.value = d.qq_style === 'html_file' || d.qq_style === 'compact_text' ? d.qq_style : 'image_brief'
  embedTopNetdisk.value = typeof d.embed_top_netdisk === 'number' && Number.isFinite(d.embed_top_netdisk)
    ? Math.max(0, Math.min(30, Math.round(d.embed_top_netdisk)))
    : 10

  const r = (s.remote ?? {}) as Partial<RemoteSettings>
  const m = r.mode
  remoteMode.value = m === 'lan' || m === 'tailnet' || m === 'public_tunnel' ? m : 'local_only'
  publicBaseUrl.value = typeof r.public_base_url === 'string' ? r.public_base_url : ''
  shareLinkTtlHours.value = typeof r.share_link_ttl_hours === 'number' && Number.isFinite(r.share_link_ttl_hours)
    ? Math.max(1, Math.min(720, Math.round(r.share_link_ttl_hours)))
    : 72
  hasPassword.value = Boolean(r.has_password) || (typeof r.access_password === 'string' && r.access_password.startsWith('••'))
  accessPassword.value = ''
  clearExistingPassword.value = false
}, { immediate: true })

const feishuFallbackOn = computed({
  get: () => feishuDocFallback.value === 'single',
  set: (v: boolean) => { feishuDocFallback.value = v ? 'single' : 'none' },
})

const isRemoteActive = computed(() => remoteMode.value !== 'local_only')

const currentRemoteModeLabel = computed(() => {
  return REMOTE_MODE_OPTIONS.find((o) => o.value === remoteMode.value)?.label ?? '仅本机'
})

const qqPreviewLabel = computed(() => {
  if (qqStyle.value === 'html_file') return '离线网页文件'
  if (qqStyle.value === 'compact_text') return '精简文字摘要'
  return '防封竖版长图'
})

const feishuPreviewLabel = computed(() => (
  feishuDocFallback.value === 'single' ? '折叠卡片 + 云文档' : '折叠卡片 + 云文档（不降级）'
))

const emailPreviewLabel = computed(() => (
  mobileHtmlEnabled.value ? '手机内联排版' : '手机内联排版（纯邮件）'
))

const urlPlaceholder = computed(() => {
  if (remoteMode.value === 'lan') return 'http://192.168.1.88:8765（可点上方按钮自动探测）'
  if (remoteMode.value === 'tailnet') return 'http://100.x.x.x:8765（可点上方按钮探测 Tailscale 地址）'
  return 'https://your-domain.example.com'
})

const urlValidation = computed<{ ok: boolean; msg: string }>(() => {
  if (!isRemoteActive.value) return { ok: true, msg: '' }
  const val = publicBaseUrl.value.trim()
  if (!val) return { ok: false, msg: '请填写手机可访问的地址，或先点击上方探测按钮自动填入。' }
  try {
    const parsed = new URL(val)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return { ok: false, msg: '访问地址必须以 http:// 或 https:// 开头。' }
    }
    if (!parsed.hostname) {
      return { ok: false, msg: '请输入有效的手机访问地址。' }
    }
  } catch {
    return { ok: false, msg: '访问地址格式有误，必须以 http:// 或 https:// 开头。' }
  }
  if (isLoopbackAddress(val)) {
    return { ok: false, msg: '不能填 127.0.0.1 / localhost 等本机地址，否则手机上依然打不开。' }
  }
  return { ok: true, msg: '' }
})

const passwordValidation = computed<{ ok: boolean; level: 'ok' | 'warn' | 'err'; msg: string }>(() => {
  const pw = accessPassword.value
  if (pw.length > 0 && pw.length < 10) {
    return {
      ok: false,
      level: 'err',
      msg: `口令至少需要 10 位才允许保存开启，当前 ${pw.length} 位，还差 ${10 - pw.length} 位。`,
    }
  }
  if (pw.length >= 10) {
    return {
      ok: true,
      level: 'ok',
      msg: `新口令长度合格（${pw.length} 位），保存后将启用。`,
    }
  }
  if (isRemoteActive.value) {
    if (hasPassword.value && !clearExistingPassword.value) {
      return {
        ok: true,
        level: 'ok',
        msg: '已设置访问口令（留空保持原口令不变；如需更换请输入至少 10 位新口令）。',
      }
    }
    return {
      ok: false,
      level: 'warn',
      msg: '安全要求：开启远程打开工作台时，必须设置至少 10 位的访问口令才允许保存。',
    }
  }
  if (hasPassword.value && !clearExistingPassword.value) {
    return {
      ok: true,
      level: 'ok',
      msg: '本机模式免密直连；系统仍保留已设口令，切回远程时可直接复用。',
    }
  }
  return {
    ok: true,
    level: 'ok',
    msg: '仅本机使用无需设置口令。',
  }
})

const canSave = computed(() => urlValidation.value.ok && passwordValidation.value.ok)

function selectRemoteMode(mode: RemoteMode): void {
  remoteMode.value = mode
  if (mode !== 'local_only') {
    clearExistingPassword.value = false
  }
}

async function detectNetwork(): Promise<void> {
  detecting.value = true
  detectNote.value = ''
  try {
    const res = await request<RemoteDetectResult>('GET', '/config/remote/detect-network')
    const port = Number(res.port) > 0 ? Number(res.port) : 8765
    const lanUrl = res.lan_url || (res.lan_ip ? `http://${res.lan_ip}:${port}` : null)
    const tailnetUrl = res.tailnet_url || (res.tailnet_ip ? `http://${res.tailnet_ip}:${port}` : null)
    detectedNet.value = { ...res, lan_url: lanUrl, tailnet_url: tailnetUrl }
    if (remoteMode.value === 'lan') {
      if (lanUrl) {
        publicBaseUrl.value = lanUrl
        detectNote.value = `已自动填入局域网地址：${lanUrl}`
        notify.ok('已探测到局域网地址', { detail: lanUrl })
      } else {
        detectNote.value = '未探测到可用的物理局域网地址，请确认电脑已连接 Wi-Fi 或网线后重试。'
        notify.warn('未探测到局域网地址')
      }
    } else if (remoteMode.value === 'tailnet') {
      if (tailnetUrl) {
        publicBaseUrl.value = tailnetUrl
        detectNote.value = `已自动填入 Tailscale 地址：${tailnetUrl}`
        notify.ok('已探测到 Tailscale 地址', { detail: tailnetUrl })
      } else {
        detectNote.value = '未探测到 Tailscale 网卡地址，请确认本机已登录并启动 Tailscale。'
        notify.warn('未探测到 Tailscale 地址')
      }
    }
  } catch { /* request() 已处理错误提示 */ } finally {
    detecting.value = false
  }
}

function applyDetectedUrl(url: string | null): void {
  if (!url) return
  publicBaseUrl.value = url
  detectNote.value = `已填入：${url}`
}

function scheduleClearPassword(): void {
  accessPassword.value = ''
  clearExistingPassword.value = true
}

async function save(): Promise<void> {
  if (!urlValidation.value.ok) {
    remoteExpanded.value = true
    notify.warn(urlValidation.value.msg)
    return
  }
  if (!passwordValidation.value.ok) {
    remoteExpanded.value = true
    notify.warn(passwordValidation.value.msg)
    return
  }

  const netdiskCount = Number.isFinite(embedTopNetdisk.value)
    ? Math.max(0, Math.min(30, Math.round(embedTopNetdisk.value)))
    : 10
  const ttlHours = Number.isFinite(shareLinkTtlHours.value)
    ? Math.max(1, Math.min(720, Math.round(shareLinkTtlHours.value)))
    : 72
  embedTopNetdisk.value = netdiskCount
  shareLinkTtlHours.value = ttlHours

  const deliveryPatch: Record<string, unknown> = {
    hide_loopback_links: hideLoopback.value,
    feishu_doc_fallback: feishuDocFallback.value,
    mobile_html: {
      enabled: mobileHtmlEnabled.value,
      max_size_kb: mobileHtmlMaxKb.value,
    },
    qq_style: qqStyle.value,
    embed_top_netdisk: netdiskCount,
  }

  const remotePatch: Record<string, unknown> = {
    mode: remoteMode.value,
    public_base_url: publicBaseUrl.value.trim(),
    share_link_ttl_hours: ttlHours,
  }
  if (accessPassword.value.length > 0) {
    remotePatch.access_password = accessPassword.value
  } else if (clearExistingPassword.value && remoteMode.value === 'local_only') {
    remotePatch.access_password = null
  }

  busy.value = true
  try {
    const saved = await api.updateSettings({
      delivery: deliveryPatch,
      remote: remotePatch,
    })
    accessPassword.value = ''
    clearExistingPassword.value = false
    emit('saved', saved)
    notify.ok('手机阅读与远程访问设置已保存', {
      detail: remoteMode.value === 'local_only'
        ? '当前保持零服务器手机直读模式'
        : `已启用「${currentRemoteModeLabel.value}」远程访问保护`,
    })
  } catch { /* toast 由 client.ts 统一提示 */ } finally {
    busy.value = false
  }
}
</script>

<template>
  <HudPanel lite title="手机阅读模式" code="MOBILE DELIVERY" accent="var(--cyan)">
    <template #actions>
      <span class="badge cyan">
        <svg class="ico-inline" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <rect x="6" y="2.5" width="12" height="19" rx="2.2" />
          <path d="M10.5 5.5h3" />
          <circle cx="12" cy="18" r=".8" fill="currentColor" stroke="none" />
        </svg>
        零死链推送
      </span>
    </template>

    <div class="mp-wrap">
      <!-- 涉密 NDA 群常驻红色保护提示条 -->
      <div v-if="confidentialCount > 0" class="nda-banner" role="alert" data-testid="mobile-nda-banner">
        <Icon name="shield" :size="16" class="nda-ico" />
        <div class="nda-text">
          <b>涉密群内容受独立高熵密钥隔离，永不上云、永不外发至手机或远程页面</b>
          <span class="nda-count">当前已锁定 {{ confidentialCount }} 个涉密 NDA 群</span>
        </div>
      </div>

      <!-- 卡片 1（默认选中）：开箱即用 · 零服务器手机直读（推荐） -->
      <section class="mode-card selected" data-testid="mobile-direct-card">
        <div class="card-top">
          <div class="card-title-row">
            <span class="card-icon-box" aria-hidden="true">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                <rect x="6" y="2.5" width="12" height="19" rx="2.2" />
                <path d="M9.5 9h5" />
                <path d="M9.5 13h3.5" />
                <circle cx="12" cy="18" r=".8" fill="currentColor" stroke="none" />
              </svg>
            </span>
            <div class="card-headings">
              <h3>开箱即用 · 零服务器手机直读（推荐）</h3>
              <p class="card-desc">不用买服务器、不露本机死链，直接把精华情报、网盘提取码和绿灯外链送到手机看。</p>
            </div>
          </div>
          <span class="badge green">默认启用</span>
        </div>

        <div class="opt-grid">
          <div class="opt-box">
            <HudSwitch v-model="hideLoopback">隐藏本机 127.0.0.1 打不开的链接</HudSwitch>
            <p class="opt-help">未配置远程访问地址时，自动隐藏只在电脑本地有效的链接，手机端不出现报错白屏。</p>
          </div>

          <div class="opt-box">
            <HudSwitch v-model="feishuFallbackOn">飞书云文档失败时自动降级单篇模式</HudSwitch>
            <p class="opt-help">知识库权限受限或分篇超时时，自动切为独立云文档继续交付（当前策略：{{ feishuDocFallback }}）。</p>
          </div>

          <div class="opt-box">
            <HudSwitch v-model="mobileHtmlEnabled">同步生成零依赖离线手机单页 HTML</HudSwitch>
            <p class="opt-help">本地归档与邮件附件额外附带手机单页版，断网也能在手机上搜索和一键复制网盘口令。</p>
          </div>

          <div class="opt-box">
            <div class="num-row">
              <label class="opt-lbl" for="mp-netdisk-limit">推送内嵌可复制网盘条数</label>
              <div class="num-ctrl">
                <input
                  id="mp-netdisk-limit"
                  v-model.number="embedTopNetdisk"
                  class="input num"
                  type="number"
                  min="0"
                  max="30"
                />
                <span class="unit">条</span>
              </div>
            </div>
            <p class="opt-help">每次推送直接内嵌前几条公开网盘链接与提取码（默认 10 条，设 0 表示不内嵌）。</p>
          </div>
        </div>

        <div class="qq-block">
          <div class="qq-head">
            <Icon name="qq" :size="15" />
            <span class="opt-lbl">QQ 推送防封形态</span>
          </div>
          <div class="qq-grid" role="radiogroup" aria-label="QQ 推送防封形态">
            <button
              v-for="opt in QQ_STYLE_OPTIONS"
              :key="opt.value"
              type="button"
              role="radio"
              class="choice-btn"
              :class="{ on: qqStyle === opt.value }"
              :aria-checked="qqStyle === opt.value"
              @click="qqStyle = opt.value"
            >
              <div class="choice-top">
                <b>{{ opt.label }}</b>
                <span v-if="opt.badge" class="badge cyan">{{ opt.badge }}</span>
              </div>
              <span>{{ opt.desc }}</span>
            </button>
          </div>
        </div>

        <!-- 底部清爽小胶囊预览当前各通道手机接收形态 -->
        <div class="preview-strip" aria-label="各通道手机接收形态预览">
          <span class="preview-title">
            <Icon name="eye" :size="13" />
            当前手机接收形态：
          </span>
          <div class="preview-pills">
            <span class="pill">
              <Icon name="feishu" :size="13" class="p-feishu" />
              <b>飞书</b>
              <i>{{ feishuPreviewLabel }}</i>
            </span>
            <span class="pill">
              <Icon name="wechat" :size="13" class="p-wechat" />
              <b>微信服务号</b>
              <i>完整图文 + 口令复制框</i>
            </span>
            <span class="pill">
              <Icon name="qq" :size="13" class="p-qq" />
              <b>QQ</b>
              <i>{{ qqPreviewLabel }}</i>
            </span>
            <span class="pill">
              <Icon name="mail" :size="13" class="p-amber" />
              <b>邮箱</b>
              <i>{{ emailPreviewLabel }}</i>
            </span>
          </div>
        </div>
      </section>

      <!-- 卡片 2（进阶折叠，默认收起防吓退新手）：远程打开电脑工作台（可选） -->
      <section class="mode-card remote-card" :class="{ active: isRemoteActive }" data-testid="mobile-remote-card">
        <button
          type="button"
          class="remote-toggle"
          :aria-expanded="remoteExpanded"
          data-testid="btn-toggle-remote"
          @click="remoteExpanded = !remoteExpanded"
        >
          <span class="card-icon-box dim-box" aria-hidden="true">
            <Icon name="globe" :size="17" />
          </span>
          <div class="remote-summary">
            <div class="remote-title-line">
              <h3>远程打开电脑工作台（可选）</h3>
              <span class="badge" :class="isRemoteActive ? 'green' : 'grey'">当前：{{ currentRemoteModeLabel }}</span>
            </div>
            <p class="remote-sub">仅当你想用手机浏览器直接打开电脑上的工作台页面时才需要配置，不影响上面的零服务器手机直读。</p>
          </div>
          <Icon :name="remoteExpanded ? 'chevronDown' : 'chevronRight'" :size="16" class="chev" />
        </button>

        <div v-if="remoteExpanded" class="remote-body">
          <div class="remote-modes" role="radiogroup" aria-label="远程访问方式">
            <button
              v-for="m in REMOTE_MODE_OPTIONS"
              :key="m.value"
              type="button"
              role="radio"
              class="choice-btn"
              :class="{ on: remoteMode === m.value }"
              :aria-checked="remoteMode === m.value"
              @click="selectRemoteMode(m.value)"
            >
              <div class="choice-top">
                <b>{{ m.label }}</b>
                <span v-if="m.badge" class="badge grey">{{ m.badge }}</span>
              </div>
              <span>{{ m.desc }}</span>
            </button>
          </div>

          <template v-if="isRemoteActive">
            <div class="remote-fields">
              <div class="field">
                <div class="lbl-row">
                  <label class="lbl" for="mp-remote-url">
                    手机访问地址<span class="req">*</span>
                  </label>
                  <button
                    v-if="remoteMode === 'lan' || remoteMode === 'tailnet'"
                    type="button"
                    class="btn sm"
                    :disabled="detecting"
                    data-testid="btn-detect-network"
                    @click="detectNetwork"
                  >
                    <Icon name="refresh" :size="13" />
                    {{ detecting ? '探测中…' : remoteMode === 'lan' ? '探测局域网地址' : '探测 Tailscale 地址' }}
                  </button>
                </div>
                <input
                  id="mp-remote-url"
                  v-model="publicBaseUrl"
                  class="input mono"
                  :class="{ invalid: !urlValidation.ok }"
                  type="url"
                  spellcheck="false"
                  :placeholder="urlPlaceholder"
                />
                <div v-if="!urlValidation.ok" class="field-msg err">{{ urlValidation.msg }}</div>
                <div v-else-if="detectNote" class="field-msg ok">{{ detectNote }}</div>
                <div v-if="detectedNet && (detectedNet.lan_url || detectedNet.tailnet_url)" class="detected-chips">
                  <button
                    v-if="detectedNet.lan_url"
                    type="button"
                    class="chip chip-btn"
                    @click="applyDetectedUrl(detectedNet.lan_url)"
                  >
                    局域网：{{ detectedNet.lan_url }}（点击填入）
                  </button>
                  <button
                    v-if="detectedNet.tailnet_url"
                    type="button"
                    class="chip chip-btn"
                    @click="applyDetectedUrl(detectedNet.tailnet_url)"
                  >
                    Tailscale：{{ detectedNet.tailnet_url }}（点击填入）
                  </button>
                </div>
              </div>

              <div class="grid-2">
                <div class="field">
                  <label class="lbl" for="mp-ttl-hours">单篇报告只读短链有效期（小时）</label>
                  <div class="num-ctrl">
                    <input
                      id="mp-ttl-hours"
                      v-model.number="shareLinkTtlHours"
                      class="input num"
                      type="number"
                      min="1"
                      max="720"
                    />
                    <span class="unit">小时</span>
                  </div>
                  <p class="opt-help">推送卡片附带的只读查看链接将在设定小时后过期（默认 72 小时，仅限公开报告）。</p>
                </div>

                <div class="field">
                  <div class="lbl-row">
                    <label class="lbl" for="mp-remote-pw">
                      强制访问口令<span class="req">*</span>
                      <span class="badge amber">至少 10 位</span>
                    </label>
                    <span v-if="hasPassword && !clearExistingPassword" class="badge green">已设置口令</span>
                  </div>
                  <div class="pw-row">
                    <input
                      id="mp-remote-pw"
                      v-model="accessPassword"
                      class="input mono"
                      :class="{ invalid: !passwordValidation.ok }"
                      :type="revealPassword ? 'text' : 'password'"
                      autocomplete="new-password"
                      spellcheck="false"
                      :placeholder="hasPassword && !clearExistingPassword ? '已配置安全口令（留空保持不变）' : '请输入至少 10 位访问口令'"
                    />
                    <button type="button" class="btn sm ghost" @click="revealPassword = !revealPassword">
                      {{ revealPassword ? '隐藏' : '显示' }}
                    </button>
                  </div>
                  <div class="field-msg" :class="passwordValidation.level">{{ passwordValidation.msg }}</div>
                </div>
              </div>
            </div>
          </template>

          <div v-else class="local-note">
            <Icon name="lock" :size="14" />
            <span>当前为「仅本机」模式：工作台只在本地电脑免密访问，不会暴露到局域网或外部网络。</span>
            <button
              v-if="hasPassword && !clearExistingPassword"
              type="button"
              class="btn sm ghost clear-pw"
              @click="scheduleClearPassword"
            >
              保存时清除旧口令
            </button>
            <span v-else-if="clearExistingPassword" class="clear-tip">（将在保存后清除旧口令）</span>
          </div>
        </div>
      </section>

      <div class="panel-foot">
        <span class="foot-hint">保存后立即作用于下一次报告推送与链接生成。</span>
        <span class="spacer" />
        <button
          type="button"
          class="btn primary"
          :disabled="busy || !canSave"
          data-testid="btn-save-mobile-delivery"
          @click="save"
        >
          <Icon name="check" />
          {{ busy ? '保存中…' : '保存手机阅读设置' }}
        </button>
      </div>
    </div>
  </HudPanel>
</template>

<style scoped>
.mp-wrap {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-top: 4px;
}

.ico-inline {
  flex: none;
}

.nda-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border: 1px solid rgba(255, 77, 94, 0.55);
  border-left: 3px solid var(--red);
  border-radius: 3px;
  background: rgba(255, 77, 94, 0.1);
}

.nda-ico {
  color: #ff8e99;
  flex: none;
}

.nda-text {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 12px;
  font-size: 13px;
  line-height: 1.5;
}

.nda-text b {
  color: #ffd9dd;
  font-weight: 600;
}

.nda-count {
  font-size: 12px;
  color: #ffb8c0;
}

.mode-card {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 14px 16px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(5, 13, 30, 0.65);
}

.mode-card.selected {
  border-color: rgba(34, 228, 255, 0.45);
  background: linear-gradient(180deg, rgba(34, 228, 255, 0.06), rgba(5, 13, 30, 0.7));
  box-shadow: inset 0 0 0 1px rgba(34, 228, 255, 0.14);
}

.mode-card.remote-card.active {
  border-color: rgba(43, 255, 154, 0.42);
}

.card-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.card-title-row {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
}

.card-icon-box {
  width: 34px;
  height: 34px;
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px;
  border: 1px solid rgba(34, 228, 255, 0.4);
  background: rgba(34, 228, 255, 0.1);
  color: var(--cyan);
}

.card-icon-box.dim-box {
  border-color: var(--line-strong);
  background: rgba(80, 200, 255, 0.08);
  color: var(--text-1);
}

.card-headings {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.card-headings h3,
.remote-title-line h3 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-0);
}

.card-desc,
.remote-sub {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--text-1);
}

.opt-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 16px;
}

.opt-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  border: 1px solid rgba(80, 200, 255, 0.14);
  border-radius: 3px;
  background: rgba(3, 9, 22, 0.56);
}

.opt-lbl {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-0);
}

.opt-help {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: #9ab8d6;
}

.num-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.num-ctrl {
  display: flex;
  align-items: center;
  gap: 8px;
}

.num-ctrl .input {
  width: 96px;
}

.unit {
  font-size: 12.5px;
  color: var(--text-1);
  white-space: nowrap;
}

.qq-block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.qq-head {
  display: flex;
  align-items: center;
  gap: 7px;
  color: var(--qq);
}

.qq-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.remote-modes {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.choice-btn {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 5px;
  padding: 10px 12px;
  text-align: left;
  border: 1px solid rgba(80, 200, 255, 0.18);
  border-radius: 3px;
  background: rgba(3, 9, 22, 0.6);
  transition: border-color var(--t-fast), background var(--t-fast);
}

.choice-btn:hover {
  border-color: rgba(34, 228, 255, 0.45);
  background: rgba(34, 228, 255, 0.05);
}

.choice-btn.on {
  border-color: var(--cyan);
  background: rgba(34, 228, 255, 0.1);
  box-shadow: inset 0 0 0 1px rgba(34, 228, 255, 0.22);
}

.choice-top {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 100%;
}

.choice-btn b {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-0);
}

.choice-btn.on b {
  color: var(--cyan);
}

.choice-btn > span {
  font-size: 12px;
  line-height: 1.5;
  color: var(--text-1);
}

.preview-strip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  padding: 9px 12px;
  border-top: 1px solid rgba(80, 200, 255, 0.14);
  background: rgba(3, 8, 20, 0.45);
  border-radius: 2px;
}

.preview-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--text-1);
  white-space: nowrap;
}

.preview-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: 12px;
  border: 1px solid rgba(80, 200, 255, 0.22);
  background: rgba(8, 19, 42, 0.78);
  font-size: 12px;
}

.pill b {
  font-weight: 600;
  color: var(--text-0);
}

.pill i {
  font-style: normal;
  color: #b7d2eb;
}

.p-feishu { color: var(--feishu); }
.p-wechat { color: var(--wechat); }
.p-qq { color: var(--qq); }
.p-amber { color: var(--amber); }

.remote-toggle {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  text-align: left;
}

.remote-summary {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.remote-title-line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.chev {
  color: var(--text-1);
  flex: none;
}

.remote-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding-top: 10px;
  border-top: 1px solid rgba(80, 200, 255, 0.14);
}

.remote-fields {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.lbl-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.pw-row {
  display: flex;
  gap: 6px;
}

.field-msg {
  font-size: 12px;
  line-height: 1.5;
}

.field-msg.err { color: #ff98a2; }
.field-msg.warn { color: #ffd176; }
.field-msg.ok { color: #7ef7bd; }

.detected-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 2px;
}

.chip-btn {
  cursor: pointer;
  color: var(--text-0);
  border-color: rgba(34, 228, 255, 0.35);
}

.chip-btn:hover {
  border-color: var(--cyan);
  background: rgba(34, 228, 255, 0.12);
}

.local-note {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 9px 12px;
  border-left: 2px solid var(--cyan);
  background: rgba(34, 228, 255, 0.05);
  font-size: 12.5px;
  color: var(--text-1);
}

.clear-pw {
  color: #ffb8c0;
}

.clear-tip {
  font-size: 12px;
  color: #ffd176;
}

.panel-foot {
  display: flex;
  align-items: center;
  gap: 12px;
  padding-top: 2px;
}

.foot-hint {
  font-size: 12px;
  color: #9ab8d6;
}

@media (max-width: 1100px) {
  .remote-modes {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 820px) {
  .opt-grid,
  .qq-grid,
  .remote-modes {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
