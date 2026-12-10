/** mock 路由（二）：报告、情报、通道、设置、模型、提示词、日志、体检、演示数据 */
import type { ChannelDTO, ConnectorsSettings, ContextMsg, DeliverySettings, LinkEnrichSettings, LogDTO, RemoteSettings, ReportDTO, SettingsDTO } from '@/api/types'
import { deepMerge } from '@/api/settingsPaths'
import { DEFAULT_OPENAI_COMPAT_PRESETS, isProviderConfigCloud } from '@/components/agents/llmMeta'
import { escapeHtml } from '@/utils/markdown'
import { SPEAKERS } from './data/groups'
import { DOCTOR } from './fixtures/misc'
import { CHANNEL_KINDS, S } from './state'
import { clone, err, maskSecret, mergeConfig, ok, type Route } from './routes'
import { iso, pick, rng } from './util'

const summary = (r: ReportDTO) => ({ id: r.id, run_id: r.run_id, title: r.title, date_label: r.date_label, window_label: r.window_label,
  created_at: r.created_at, items_total: r.items_total, headlines: r.headlines, deliveries: r.deliveries })

const CHATTER = ['有人试过吗', '我晚上回去试一下', '这个靠谱', '收藏了', '有链接吗', '同问', '我们组也在用', '确实，昨天刚踩坑', '先 mark', '细说', '这个思路不错', '价格多少']
const SECRET_KEY = /(key|token|secret|password|sendkey|spt)$/i

const DEFAULT_DELIVERY: DeliverySettings = {
  hide_loopback_links: true,
  feishu_doc_fallback: 'single',
  mobile_html: { enabled: true, max_size_kb: 1536 },
  qq_style: 'image_brief',
  embed_top_netdisk: 10,
}

const DEFAULT_REMOTE: RemoteSettings = {
  mode: 'local_only',
  public_base_url: '',
  share_link_ttl_hours: 72,
  allow_confidential_remote: false,
  has_password: false,
  access_password: '',
  share_signing_key: '••••7d2a',
  confidential_key: '••••9f1c',
}

const DEFAULT_LINK_ENRICH: LinkEnrichSettings = {
  enabled: true,
  max_ai_items_per_day: 25,
  max_tokens_per_day: 60000,
}

const DEFAULT_CONNECTORS: ConnectorsSettings = {
  pan_workbench: {
    enabled: false,
    base_url: 'http://127.0.0.1:43120',
    pan_access_token: '',
    timeout_sec: 20,
  },
}

function ensureMobileSettings(s: SettingsDTO): void {
  s.delivery = deepMerge(structuredClone(DEFAULT_DELIVERY) as unknown as Record<string, unknown>, (s.delivery ?? {}) as Record<string, unknown>) as Partial<DeliverySettings>
  s.remote = deepMerge(structuredClone(DEFAULT_REMOTE) as unknown as Record<string, unknown>, (s.remote ?? {}) as Record<string, unknown>) as Partial<RemoteSettings>
  s.research = deepMerge({
    allow_tun_fake_ip: false,
    proxy_url: '',
    llm_override_enabled: false,
    llm_override: { provider: 'openai_compat', preset: 'magpie', base_url: '', model: '', api_key: '', cli_command: '' },
  }, (s.research ?? {}) as Record<string, unknown>)
  s.media = deepMerge({
    vision_mode: 'follow_llm',
    vision_llm: { provider: 'openai_compat', preset: 'magpie', base_url: '', model: '', api_key: '', cli_command: '' },
  }, (s.media ?? {}) as Record<string, unknown>)
  s.llm = deepMerge({}, (s.llm ?? {}) as Record<string, unknown>)
  s.link_enrich = deepMerge(structuredClone(DEFAULT_LINK_ENRICH) as unknown as Record<string, unknown>, (s.link_enrich ?? {}) as Record<string, unknown>) as Partial<LinkEnrichSettings>
  s.connectors = deepMerge(structuredClone(DEFAULT_CONNECTORS) as unknown as Record<string, unknown>, (s.connectors ?? {}) as Record<string, unknown>) as Partial<ConnectorsSettings>
  if (!s.openai_compat_presets) {
    s.openai_compat_presets = structuredClone(DEFAULT_OPENAI_COMPAT_PRESETS)
  }
}

function refreshMockLlmStatus(s: SettingsDTO): void {
  const llm = (s.llm ?? {}) as Record<string, unknown>
  const req = String(llm.provider ?? 'offline').trim() || 'offline'
  const consent = (s.privacy as { cloud_llm_consent?: boolean } | undefined)?.cloud_llm_consent === true
  if (req === 'auto') {
    s.llm_status = {
      provider: 'offline',
      model: null,
      ready: false,
      cloud_consent: consent,
      requested: 'auto',
      reason: '旧版自动选择已升级为严格锁模，请前往智能体页明确选定一个模型提供方',
      offline_mode: true,
      blocked_by_consent: false,
      legacy_auto: true,
    }
    return
  }
  const sub = (llm[req] ?? {}) as Record<string, unknown>
  const mod = String(sub.model ?? '').trim() || null
  const cloud = isProviderConfigCloud(req, sub)
  const blocked = cloud && !consent
  s.llm_status = {
    provider: blocked ? 'offline' : req,
    model: blocked ? null : mod,
    ready: req === 'offline' || (!blocked && ((req !== 'openai_compat' && req !== 'anthropic') || Boolean(mod))),
    cloud_consent: consent,
    requested: req,
    reason: blocked ? '未同意使用云端模型，已停留在离线规则' : '已就绪',
    offline_mode: blocked || req === 'offline',
    blocked_by_consent: blocked,
    legacy_auto: false,
  }
}

function maskDeep(cur: Record<string, unknown>, next: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(next)) {
    if (v && typeof v === 'object' && !Array.isArray(v)) out[k] = maskDeep((cur[k] ?? {}) as Record<string, unknown>, v as Record<string, unknown>)
    else if (SECRET_KEY.test(k)) {
      if (v === null) out[k] = ''
      else if (typeof v === 'string' && v && !v.startsWith('••')) out[k] = maskSecret(v)
    }
    else out[k] = v
  }
  return out
}

export const ROUTES_B: Route[] = [
  ['GET', /^\/reports$/, ({ q }) => {
    const kw = q.get('q')?.trim()
    let xs = S.reports
    if (kw) xs = xs.filter((r) => r.title.includes(kw) || r.items.some((i) => i.title.includes(kw) || i.tags.some((t) => t.includes(kw))))
    const off = Number(q.get('offset') ?? 0), lim = Number(q.get('limit') ?? 20)
    return ok({ items: xs.slice(off, off + lim).map(summary), total: xs.length })
  }],
  ['GET', /^\/reports\/([\w-]+)$/, ({ m }) => {
    const r = S.reports.find((x) => x.id === m[1])
    return r ? ok(clone(r)) : err(404, 'not_found', '报告不存在')
  }],
  ['GET', /^\/reports\/([\w-]+)\/export$/, ({ m, q }) => {
    const r = S.reports.find((x) => x.id === m[1])
    if (!r) return err(404, 'not_found', '报告不存在')
    const fmt = q.get('format') ?? 'md'
    const base = `情报局-每日风向标-${r.id.replace(/^rpt-/, '')}`
    if (fmt === 'json') return { status: 200, body: JSON.stringify(r, null, 2), filename: `${base}.json`, contentType: 'application/json;charset=utf-8' }
    if (fmt === 'html') {
      const html = `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>${escapeHtml(r.title)}</title><body style="background:#03060f;color:#eaf6ff;font:15px/1.8 'Microsoft YaHei',sans-serif;max-width:860px;margin:40px auto"><pre style="white-space:pre-wrap">${escapeHtml(r.full_md)}</pre></body></html>`
      return { status: 200, body: html, filename: `${base}.html`, contentType: 'text/html;charset=utf-8' }
    }
    return { status: 200, body: r.full_md, filename: `${base}.md`, contentType: 'text/markdown;charset=utf-8' }
  }],
  ['POST', /^\/reports\/([\w-]+)\/deliver$/, async ({ m, body }) => {
    const r = S.reports.find((x) => x.id === m[1])
    if (!r) return err(404, 'not_found', '报告不存在')
    const ids = ((body ?? {}) as { channel_ids?: string[] }).channel_ids ?? []
    if (!ids.length) return err(422, 'validation', '请至少选择一个通道')
    await new Promise((res) => setTimeout(res, 900))
    const results = ids.map((id) => {
      const ch = S.channels.find((c) => c.id === id)
      const okk = !!ch && ch.enabled
      const detail = !ch ? '通道不存在' : !ch.enabled ? '通道未启用' : '已重新投递'
      if (ch) ch.last_result = { ok: okk, detail, at: new Date().toISOString() }
      return { channel_id: id, ok: okk, detail }
    })
    return ok({ results })
  }],
  ['GET', /^\/items\/([\w-]+)$/, ({ m }) => {
    for (const r of S.reports) {
      const it = r.items.find((i) => i.id === m[1])
      if (!it) continue
      const rr = rng(it.id.length * 31 + it.rank)
      const t0 = new Date(it.evidence[0]?.sent_at ?? r.created_at).getTime()
      const mk = (d: number): ContextMsg => ({ message_id: `m${Math.floor(rr() * 90000)}`, sender: pick(rr, SPEAKERS), sent_at: iso(t0 + d * 60_000), text: pick(rr, CHATTER), group_name: it.evidence[0]?.group_name })
      return ok({ ...clone(it), context: { before: [-9, -7, -5, -3, -1].map(mk), after: [1, 2, 4, 6, 9].map(mk) } })
    }
    return err(404, 'not_found', '情报不存在')
  }],
  ['GET', /^\/channel-kinds$/, () => ok(clone(CHANNEL_KINDS))],
  ['GET', /^\/channels$/, () => ok(clone(S.channels))],
  ['POST', /^\/channels$/, ({ body }) => {
    const b = (body ?? {}) as Partial<ChannelDTO>
    const kind = CHANNEL_KINDS.find((k) => k.kind === b.kind)
    if (!kind) return err(422, 'validation', '未知的通道类型')
    if (!b.name?.trim()) return err(422, 'validation', '请填写通道名称')
    const miss = kind.config_schema.find((f) => f.required && !(b.config ?? {})[f.key] && (b.config ?? {})[f.key] !== 0)
    if (miss) return err(422, 'validation', `缺少必填项：${miss.label}`)
    const ch: ChannelDTO = { id: `ch-${Date.now().toString(36)}`, kind: kind.kind, name: b.name.trim(), enabled: b.enabled !== false, config: mergeConfig(kind.config_schema, {}, b.config ?? {}) }
    S.channels.push(ch)
    return ok(clone(ch), 201)
  }],
  ['PUT', /^\/channels\/([\w-]+)$/, ({ m, body }) => {
    const ch = S.channels.find((c) => c.id === m[1])
    if (!ch) return err(404, 'not_found', '通道不存在')
    const b = (body ?? {}) as Partial<ChannelDTO>
    const kind = CHANNEL_KINDS.find((k) => k.kind === ch.kind)
    if (typeof b.name === 'string' && b.name.trim()) ch.name = b.name.trim()
    if (typeof b.enabled === 'boolean') ch.enabled = b.enabled
    if (b.config) ch.config = mergeConfig(kind?.config_schema ?? [], ch.config, b.config)
    return ok(clone(ch))
  }],
  ['DELETE', /^\/channels\/([\w-]+)$/, ({ m }) => {
    const i = S.channels.findIndex((c) => c.id === m[1])
    if (i < 0) return err(404, 'not_found', '通道不存在')
    if (S.channels[i]!.kind === 'local_archive') return err(409, 'protected', '本地归档是兜底通道，不能删除', '不需要时可以停用')
    S.channels.splice(i, 1)
    return ok({ ok: true })
  }],
  ['POST', /^\/channels\/([\w-]+)\/test$/, async ({ m }) => {
    const ch = S.channels.find((c) => c.id === m[1])
    if (!ch) return err(404, 'not_found', '通道不存在')
    await new Promise((res) => setTimeout(res, 800))
    const okk = ch.enabled || ch.kind !== 'email_smtp'
    const detail = okk ? '测试消息已发送，请到对应客户端确认' : 'SMTP 登录失败：授权码错误（535）'
    ch.last_result = { ok: okk, detail, at: new Date().toISOString() }
    return ok({ ok: okk, detail })
  }],
  ['GET', /^\/settings$/, () => {
    ensureMobileSettings(S.settings)
    refreshMockLlmStatus(S.settings)
    return ok(clone(S.settings))
  }],
  ['PUT', /^\/settings$/, ({ body }) => {
    ensureMobileSettings(S.settings)
    const rawBody = structuredClone((body ?? {}) as Record<string, unknown>)
    const remotePatch = rawBody.remote && typeof rawBody.remote === 'object' && !Array.isArray(rawBody.remote)
      ? rawBody.remote as Record<string, unknown>
      : null
    let nextHasPw = Boolean((S.settings.remote as RemoteSettings | undefined)?.has_password)
    let clearPw = false
    if (remotePatch) {
      delete remotePatch.has_password
      const curMode = String((S.settings.remote as RemoteSettings | undefined)?.mode ?? 'local_only')
      const nextMode = typeof remotePatch.mode === 'string' ? remotePatch.mode : curMode
      if (!['local_only', 'lan', 'tailnet', 'public_tunnel'].includes(nextMode)) {
        return err(400, 'invalid_settings', `未知的远程模式：${nextMode}`)
      }
      if ('access_password' in remotePatch) {
        const pw = remotePatch.access_password
        if (pw === null) {
          if (nextMode !== 'local_only') return err(400, 'remote_password_required', '非本机模式必须保留访问口令')
          nextHasPw = false
          clearPw = true
        } else if (typeof pw === 'string' && pw !== '' && !pw.startsWith('••')) {
          if (pw.length < 10) {
            return err(400, 'weak_password', '访问口令至少需要 10 位字符', '请使用至少 10 位字母、数字或符号组合')
          }
          nextHasPw = true
        }
      }
      if (nextMode !== 'local_only' && !nextHasPw) {
        return err(400, 'remote_password_required', '开启远程访问前必须设置至少 10 位的访问口令')
      }
    }
    const llmPatch = rawBody.llm && typeof rawBody.llm === 'object' && !Array.isArray(rawBody.llm)
      ? rawBody.llm as Record<string, unknown>
      : null
    if (llmPatch) {
      if ('provider' in llmPatch && llmPatch.provider === 'auto') {
        return err(400, 'legacy_auto_removed', '旧版自动选择已升级为严格锁模，请点选任一具体模型提供方', '不再允许保存 llm.provider=auto')
      }
      delete llmPatch.auto_batch_policy
      delete llmPatch.free_model_allowlist
      for (const pname of ['openai_compat', 'anthropic']) {
        const blk = llmPatch[pname]
        if (blk && typeof blk === 'object' && !Array.isArray(blk)) {
          const rec = blk as Record<string, unknown>
          if (rec.clear_api_key === true) {
            delete rec.clear_api_key
            rec.api_key = null
          } else {
            delete rec.clear_api_key
          }
        }
      }
    }
    const mediaPatch = rawBody.media && typeof rawBody.media === 'object' && !Array.isArray(rawBody.media)
      ? rawBody.media as Record<string, unknown>
      : null
    if (mediaPatch) {
      if (mediaPatch.clear_vision_api_key === true) {
        delete mediaPatch.clear_vision_api_key
        const vllm = (mediaPatch.vision_llm ??= {}) as Record<string, unknown>
        vllm.api_key = null
      } else {
        delete mediaPatch.clear_vision_api_key
      }
    }
    const researchPatch = rawBody.research && typeof rawBody.research === 'object' && !Array.isArray(rawBody.research)
      ? rawBody.research as Record<string, unknown>
      : null
    if (researchPatch) {
      if (researchPatch.clear_github_token === true) {
        delete researchPatch.clear_github_token
        researchPatch.github_token = null
      } else if ('clear_github_token' in researchPatch) {
        delete researchPatch.clear_github_token
      }
      if (researchPatch.clear_deepseek_api_key === true) {
        delete researchPatch.clear_deepseek_api_key
        researchPatch.deepseek_api_key = null
      } else {
        delete researchPatch.clear_deepseek_api_key
      }
      if (researchPatch.clear_override_api_key === true) {
        delete researchPatch.clear_override_api_key
        const ollm = (researchPatch.llm_override ??= {}) as Record<string, unknown>
        ollm.api_key = null
      } else {
        delete researchPatch.clear_override_api_key
      }
    }
    if (researchPatch && 'proxy_url' in researchPatch) {
      const p = researchPatch.proxy_url
      if (p === null || (typeof p === 'string' && !p.trim())) {
        researchPatch.proxy_url = ''
      } else if (typeof p === 'string' && !p.startsWith('••')) {
        if (!/^(https?|socks5h?):\/\/\S+/i.test(p.trim())) {
          return err(400, 'invalid_settings', 'research.proxy_url 必须使用 http / https / socks5 / socks5h 协议')
        }
        researchPatch.proxy_url = p.trim()
      } else if (typeof p === 'string' && p.startsWith('••')) {
        delete researchPatch.proxy_url
      }
    }
    const connPatch = rawBody.connectors && typeof rawBody.connectors === 'object' && !Array.isArray(rawBody.connectors)
      ? rawBody.connectors as Record<string, unknown>
      : null
    if (connPatch?.pan_workbench && typeof connPatch.pan_workbench === 'object' && !Array.isArray(connPatch.pan_workbench)) {
      const pw = connPatch.pan_workbench as Record<string, unknown>
      if ('base_url' in pw) {
        const bu = String(pw.base_url ?? '').trim()
        if (!bu) pw.base_url = 'http://127.0.0.1:43120'
        else if (!/^https?:\/\/\S+/i.test(bu)) {
          return err(400, 'invalid_settings', 'connectors.pan_workbench.base_url 必须是合法的 http:// 或 https:// 地址')
        } else pw.base_url = bu.replace(/\/+$/, '')
      }
    }
    const patch = maskDeep(S.settings as unknown as Record<string, unknown>, rawBody)
    deepMerge(S.settings as unknown as Record<string, unknown>, patch)
    if (S.settings.remote) {
      S.settings.remote.has_password = nextHasPw
      if (clearPw) S.settings.remote.access_password = ''
    }
    ensureMobileSettings(S.settings)
    refreshMockLlmStatus(S.settings)
    return ok(clone(S.settings))
  }],
  ['GET', /^\/config\/remote\/detect-network$/, async () => {
    await new Promise((res) => setTimeout(res, 260))
    return ok({
      ok: true,
      lan_ip: '192.168.1.88',
      tailnet_ip: '100.88.12.34',
      port: 8765,
      lan_url: 'http://192.168.1.88:8765',
      tailnet_url: 'http://100.88.12.34:8765',
    })
  }],
  ['POST', /^\/auth\/login$/, ({ body }) => {
    const pw = String(((body ?? {}) as { password?: unknown }).password ?? '')
    if (pw.length < 10) return err(401, 'invalid_password', '访问口令不正确')
    return ok({ ok: true, authenticated: true, expires_in: 604800 })
  }],
  ['POST', /^\/auth\/logout$/, () => ok({ ok: true, authenticated: false })],
  ['GET', /^\/config\/llm\/detect-cli$/, () => ok({
    ok: true,
    clis: {
      codex_cli: { provider: 'codex_cli', kind: 'codex', configured: 'codex', configured_valid: true, configured_missing: false, found: true, best: 'C:\\Users\\demo\\AppData\\Roaming\\CherryStudio\\Toolchain\\mise\\installs\\codex\\0.173.0\\bin\\codex.exe',
        candidates: [{ path: 'C:\\Users\\demo\\AppData\\Roaming\\CherryStudio\\Toolchain\\mise\\installs\\codex\\0.173.0\\bin\\codex.exe', source: 'Cherry Studio (mise)', version: '0.173.0' }] },
      agy_cli: { provider: 'agy_cli', kind: 'agy', configured: 'agy', configured_valid: true, configured_missing: false, found: true, best: 'C:\\Users\\demo\\AppData\\Roaming\\CherryStudio\\Toolchain\\mise\\installs\\aqua-google-antigravity-antigravity-cli\\1.5.8\\agy.exe',
        candidates: [{ path: 'C:\\Users\\demo\\AppData\\Roaming\\CherryStudio\\Toolchain\\mise\\installs\\aqua-google-antigravity-antigravity-cli\\1.5.8\\agy.exe', source: 'Cherry Studio (mise)', version: '1.5.8' }] },
      claude_code: { provider: 'claude_code', kind: 'claude', configured: 'claude', configured_valid: true, configured_missing: false, found: true, best: 'C:\\Users\\demo\\AppData\\Roaming\\npm\\claude.cmd',
        candidates: [{ path: 'C:\\Users\\demo\\AppData\\Roaming\\npm\\claude.cmd', source: 'npm 全局目录', version: '' }] },
    },
  })],
  ['POST', /^\/config\/llm\/models$/, async ({ body }) => {
    const b = (body ?? {}) as { base_url?: string; preset?: string }
    await new Promise((res) => setTimeout(res, 350))
    const preset = String(b.preset ?? '').trim().toLowerCase()
    const base = b.base_url || DEFAULT_OPENAI_COMPAT_PRESETS[preset]?.base_url || 'http://127.0.0.1:3425/v1'
    const modelsByPreset: Record<string, { id: string; label: string; owned_by: string }[]> = {
      deepseek: [
        { id: 'deepseek-chat', label: 'DeepSeek Chat', owned_by: 'deepseek' },
        { id: 'deepseek-reasoner', label: 'DeepSeek Reasoner', owned_by: 'deepseek' },
      ],
      ollama: [
        { id: 'qwen2.5:7b', label: 'Qwen 2.5 7B (本地)', owned_by: 'ollama' },
        { id: 'llama3.2-vision:11b', label: 'Llama 3.2 Vision 11B', owned_by: 'ollama' },
      ],
    }
    const models = modelsByPreset[preset] ?? [
      { id: 'gptfree-pool/gpt-6-luna', label: 'GPT-6 Luna', owned_by: 'gptfree-pool' },
      { id: 'deepseek-chat', label: 'DeepSeek Chat', owned_by: 'deepseek' },
      { id: 'gpt-5.4', label: 'GPT-5.4', owned_by: 'openai' },
      { id: 'claude-sonnet-4-5', label: 'Claude Sonnet 4.5', owned_by: 'anthropic' },
    ]
    return ok({ ok: true, base_url: base, endpoint: `${base.replace(/\/$/, '')}/models`, count: models.length, models, ids: models.map((m) => m.id) })
  }],
  ['POST', /^\/llm\/test$/, async ({ body }) => {
    const consent = (S.settings.privacy as { cloud_llm_consent?: boolean }).cloud_llm_consent === true
    const reqProv = String(((body ?? {}) as { provider?: string }).provider ?? '').trim()
    const llmSec = (S.settings.llm ?? {}) as Record<string, unknown>
    const provider = reqProv || String(llmSec.provider ?? 'offline')
    await new Promise((res) => setTimeout(res, 650))
    if (provider === 'auto') {
      return ok({ ok: false, provider: 'auto', model: '', latency_ms: 0, detail: '旧版自动选择已升级为严格锁模，请先点选任一具体模型提供方并保存' })
    }
    const cfg = (llmSec[provider] ?? {}) as Record<string, unknown>
    const model = String(cfg.model ?? '').trim()
    if ((provider === 'openai_compat' || provider === 'anthropic') && !model) {
      return ok({ ok: false, provider, model: '', latency_ms: 0, detail: '请先填写具体模型名并保存后再测试调用' })
    }
    if (isProviderConfigCloud(provider, cfg) && !consent) {
      return ok({ ok: false, provider, model, latency_ms: 0, detail: '未开启云端同意，所有 API 与本机 CLI 均严禁外发数据；开启后才会调用' })
    }
    return ok({ ok: true, provider, model: model || 'CLI 默认模型', latency_ms: 780 + Math.round(Math.random() * 200), detail: '最小调用成功，严格按所选模型返回 JSON 校验通过' })
  }],
  ['GET', /^\/prompts$/, () => ok(clone(S.prompts))],
  ['PUT', /^\/prompts\/(\w+)$/, ({ m, body }) => {
    const p = S.prompts.find((x) => x.name === m[1])
    if (!p) return err(404, 'not_found', '提示词模板不存在')
    const content = String(((body ?? {}) as { content?: unknown }).content ?? '')
    if (content.trim().length < 20) return err(422, 'validation', '提示词太短（至少 20 字）')
    p.content = content
    return ok(clone(p))
  }],
  ['GET', /^\/logs$/, ({ q }) => {
    const rank: Record<LogDTO['level'], number> = { debug: 0, info: 1, warn: 2, error: 3 }
    const lv = (q.get('level') ?? 'debug') as LogDTO['level']
    const lim = Number(q.get('limit') ?? 200)
    const xs = S.syslog.filter((l) => rank[l.level] >= (rank[lv] ?? 0))
    return ok(clone(xs.slice(-lim)))
  }],
  ['GET', /^\/doctor$/, async () => {
    await new Promise((res) => setTimeout(res, 600))
    const consent = (S.settings.privacy as { cloud_llm_consent?: boolean }).cloud_llm_consent
    return ok(DOCTOR.map((d) => (d.id === 'consent' && !consent ? { ...d, status: 'unconfigured' as const, detail: '未同意云端模型：大模型阶段改用离线规则提取', hint: '在「智能体」页开启云端同意' } : d)))
  }],
  ['POST', /^\/demo\/seed$/, async () => {
    await new Promise((res) => setTimeout(res, 1200))
    S.demoSeeded = true
    return ok({ groups: 9, messages: 18742 })
  }],
  ['POST', /^\/demo\/clear$/, () => { S.demoSeeded = false; return ok({ ok: true }) }],
]
