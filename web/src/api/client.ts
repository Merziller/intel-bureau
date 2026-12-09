/**
 * REST 客户端：取 session token → 自动带 X-Bureau-Token → 错误转中文 toast。
 * 令牌只放内存（模块变量），不写 localStorage / sessionStorage / cookie。
 */
import { notify } from '@/stores/toast'
import type { ApiErrorBody, AuthLoginResult, SessionDTO } from './types'

export type Query = Record<string, string | number | boolean | undefined | null>

export interface MockRequest { method: string; path: string; query: URLSearchParams; body: unknown }
export interface MockTransport {
  handle(req: MockRequest): Promise<{ status: number; body: unknown; filename?: string; contentType?: string }>
  openEvents(): EventSourceLike
}
/** EventSource 与 mock 事件源的共同子集 */
export interface EventSourceLike {
  addEventListener(type: string, fn: (ev: MessageEvent) => void): void
  close(): void
  onerror: ((ev: Event) => void) | null
  readonly readyState: number
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public hint?: string,
    public retryAfter?: number,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

let mock: MockTransport | null = null
let token: string | null = null
let tokenPromise: Promise<string> | null = null
let session: SessionDTO | null = null
let authPromptPromise: Promise<SessionDTO | null> | null = null

export function installMock(t: MockTransport): void { mock = t; token = null; tokenPromise = null; session = null }
export function mockTransport(): MockTransport | null { return mock }
export function currentSession(): SessionDTO | null { return session }
/** 当前令牌（同步读取；拼 <img src> 这类不能带请求头的地址时用）。Cookie 鉴权模式下返回 null。 */
export function currentToken(): string | null { return token }

const STATUS_TEXT: Record<number, string> = {
  0: '无法连接后端服务', 400: '请求参数有误', 401: '访问令牌已失效', 403: '没有权限执行此操作',
  404: '请求的资源不存在', 409: '操作冲突', 413: '上传内容过大', 422: '提交的数据未通过校验',
  429: '请求过于频繁，请稍后再试', 500: '后端内部错误', 502: '后端服务不可达', 503: '后端服务暂不可用', 504: '后端响应超时',
}

function parseError(status: number, body: unknown, retryAfterHeader?: string | null): ApiError {
  const e = (body as ApiErrorBody | null)?.error
  const hdrRetry = retryAfterHeader ? Number(retryAfterHeader) : NaN
  const retryAfter = typeof e?.retry_after === 'number' && Number.isFinite(e.retry_after)
    ? e.retry_after
    : Number.isFinite(hdrRetry) && hdrRetry > 0
      ? hdrRetry
      : undefined
  if (e && typeof e.message === 'string') return new ApiError(status, e.code || String(status), e.message, e.hint, retryAfter)
  // FastAPI 默认校验错误 {detail:[{loc,msg}]} 或 {detail:"..."}
  const detail = (body as { detail?: unknown } | null)?.detail
  if (typeof detail === 'string') return new ApiError(status, String(status), detail, undefined, retryAfter)
  if (Array.isArray(detail) && detail.length) {
    const d = detail[0] as { loc?: unknown[]; msg?: string }
    const loc = Array.isArray(d.loc) ? d.loc.filter((x) => x !== 'body').join('.') : ''
    return new ApiError(status, 'validation', `${STATUS_TEXT[422]}：${loc ? loc + ' ' : ''}${d.msg ?? ''}`.trim(), undefined, retryAfter)
  }
  return new ApiError(status, String(status), STATUS_TEXT[status] ?? `请求失败（HTTP ${status}）`, undefined, retryAfter)
}

async function readBody(res: Response): Promise<unknown> {
  const text = await res.text()
  if (!text) return null
  try { return JSON.parse(text) } catch { return text }
}

function normalizeSession(raw: Partial<SessionDTO> | null | undefined): SessionDTO {
  const tok = typeof raw?.token === 'string' ? raw.token : ''
  return {
    ...(raw ?? {}),
    token: tok,
    version: typeof raw?.version === 'string' && raw.version ? raw.version : '2.2.0',
    mode: raw?.mode === 'demo' ? 'demo' : 'live',
    auth_required: raw?.auth_required === true,
    authenticated: raw?.authenticated ?? Boolean(tok),
  }
}

function formatRetryWait(sec?: number): string {
  if (!sec || !Number.isFinite(sec) || sec <= 0) return '请稍后再试'
  if (sec >= 60) {
    const mins = Math.ceil(sec / 60)
    return `请在 ${mins} 分钟后重试`
  }
  return `请在 ${Math.ceil(sec)} 秒后重试`
}

/** 使用访问口令登录（签发同源 HttpOnly Cookie） */
export async function login(password: string): Promise<SessionDTO> {
  if (mock) {
    const res = await mock.handle({ method: 'POST', path: '/auth/login', query: new URLSearchParams(), body: { password } })
    if (res.status >= 400) throw parseError(res.status, res.body)
    const sRes = await mock.handle({ method: 'GET', path: '/session', query: new URLSearchParams(), body: undefined })
    const s = normalizeSession(sRes.body as Partial<SessionDTO>)
    session = s
    token = s.token || null
    return s
  }
  const res = await fetch('/api/auth/login', {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
    credentials: 'same-origin',
  })
  const body = await readBody(res)
  if (!res.ok) throw parseError(res.status, body, res.headers.get('retry-after'))
  const loginRes = body as Partial<AuthLoginResult> | null
  if (loginRes && loginRes.ok === false) {
    throw new ApiError(401, 'invalid_password', '访问口令验证失败')
  }
  const sRes = await fetch('/api/session', {
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
  })
  const sBody = await readBody(sRes)
  if (!sRes.ok || !sBody || typeof sBody !== 'object') throw parseError(sRes.status, sBody)
  const norm = normalizeSession(sBody as Partial<SessionDTO>)
  if (norm.auth_required && !norm.authenticated) {
    throw new ApiError(401, 'unauthorized', '登录状态未生效，请检查浏览器是否允许保存本地 Cookie')
  }
  session = norm
  token = norm.token || null
  return norm
}

export async function logout(): Promise<void> {
  if (mock) {
    await mock.handle({ method: 'POST', path: '/auth/logout', query: new URLSearchParams(), body: undefined })
  } else {
    await fetch('/api/auth/logout', { method: 'POST', headers: { Accept: 'application/json' }, credentials: 'same-origin' })
  }
  token = null
  if (session) session = { ...session, token: '', authenticated: false }
}

function promptPasswordLogin(): Promise<SessionDTO | null> {
  if (typeof document === 'undefined') return Promise.resolve(null)
  if (authPromptPromise) return authPromptPromise

  authPromptPromise = new Promise<SessionDTO | null>((resolve) => {
    const mask = document.createElement('div')
    mask.setAttribute('role', 'dialog')
    mask.setAttribute('aria-modal', 'true')
    mask.setAttribute('aria-label', '远程访问口令验证')
    mask.style.cssText = [
      'position:fixed', 'inset:0', 'z-index:1100', 'display:flex', 'align-items:center', 'justify-content:center',
      'padding:16px', 'background:rgba(2,5,12,0.78)', 'backdrop-filter:blur(6px)',
    ].join(';')

    const card = document.createElement('form')
    card.style.cssText = [
      'width:420px', 'max-width:100%', 'display:flex', 'flex-direction:column', 'gap:14px', 'padding:18px 20px',
      'background:linear-gradient(180deg, rgba(14,30,62,0.97), rgba(8,18,40,0.98))',
      'border:1px solid var(--line-strong, rgba(80,220,255,0.45))', 'border-radius:4px',
      'box-shadow:0 18px 48px rgba(0,0,0,0.65), 0 0 36px rgba(34,228,255,0.14)',
      'color:var(--text-0, #eaf6ff)',
    ].join(';')

    const head = document.createElement('div')
    head.style.cssText = 'display:flex;align-items:center;gap:8px;padding-bottom:10px;border-bottom:1px solid var(--line, rgba(80,200,255,0.18))'
    const sq = document.createElement('span')
    sq.style.cssText = 'width:6px;height:6px;background:var(--cyan, #22e4ff);box-shadow:0 0 8px var(--cyan, #22e4ff);flex:none'
    const iconSvg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
    iconSvg.setAttribute('viewBox', '0 0 24 24')
    iconSvg.setAttribute('width', '16')
    iconSvg.setAttribute('height', '16')
    iconSvg.setAttribute('fill', 'none')
    iconSvg.setAttribute('stroke', 'var(--cyan, #22e4ff)')
    iconSvg.setAttribute('stroke-width', '1.8')
    iconSvg.setAttribute('stroke-linecap', 'round')
    iconSvg.setAttribute('stroke-linejoin', 'round')
    iconSvg.setAttribute('aria-hidden', 'true')
    const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect')
    rect.setAttribute('x', '5'); rect.setAttribute('y', '11'); rect.setAttribute('width', '14'); rect.setAttribute('height', '10'); rect.setAttribute('rx', '2')
    const arc = document.createElementNS('http://www.w3.org/2000/svg', 'path')
    arc.setAttribute('d', 'M8 11V7.5a4 4 0 0 1 8 0V11')
    iconSvg.append(rect, arc)
    const ttl = document.createElement('h3')
    ttl.textContent = '远程访问口令验证'
    ttl.style.cssText = 'margin:0;font-size:15px;font-weight:600;color:var(--text-0, #eaf6ff)'
    const code = document.createElement('span')
    code.textContent = 'REMOTE AUTH'
    code.style.cssText = 'margin-left:auto;font-family:var(--font-display, sans-serif);font-size:10px;letter-spacing:2px;color:var(--text-2, #6c86a3)'
    head.append(sq, iconSvg, ttl, code)

    const desc = document.createElement('p')
    desc.textContent = '当前工作台已启用远程访问保护，请输入访问口令后继续查看数据。'
    desc.style.cssText = 'margin:0;font-size:13px;line-height:1.65;color:var(--text-1, #a9c4dd)'

    const inputRow = document.createElement('div')
    inputRow.style.cssText = 'display:flex;gap:8px;align-items:center'
    const input = document.createElement('input')
    input.type = 'password'
    input.className = 'input mono'
    input.placeholder = '请输入访问口令（至少 10 位）'
    input.autocomplete = 'current-password'
    input.setAttribute('aria-label', '远程访问口令')

    const toggleBtn = document.createElement('button')
    toggleBtn.type = 'button'
    toggleBtn.className = 'btn sm ghost'
    toggleBtn.textContent = '显示'
    toggleBtn.onclick = () => {
      const show = input.type === 'password'
      input.type = show ? 'text' : 'password'
      toggleBtn.textContent = show ? '隐藏' : '显示'
    }
    inputRow.append(input, toggleBtn)

    const errBox = document.createElement('div')
    errBox.style.cssText = 'display:none;padding:8px 10px;border-left:2px solid var(--red, #ff4d5e);background:rgba(255,77,94,0.08);font-size:12.5px;line-height:1.5;color:#ff9aa3'

    const foot = document.createElement('div')
    foot.style.cssText = 'display:flex;justify-content:flex-end;gap:10px;padding-top:4px'
    const cancelBtn = document.createElement('button')
    cancelBtn.type = 'button'
    cancelBtn.className = 'btn'
    cancelBtn.textContent = '取消'
    const submitBtn = document.createElement('button')
    submitBtn.type = 'submit'
    submitBtn.className = 'btn primary'
    submitBtn.textContent = '验证并进入'
    foot.append(cancelBtn, submitBtn)

    card.append(head, desc, inputRow, errBox, foot)
    mask.append(card)
    document.body.append(mask)

    let busy = false
    const closeWith = (val: SessionDTO | null) => {
      document.removeEventListener('keydown', onKey)
      mask.remove()
      resolve(val)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) closeWith(null)
    }
    document.addEventListener('keydown', onKey)
    cancelBtn.onclick = () => { if (!busy) closeWith(null) }

    const showErr = (msg: string) => {
      errBox.textContent = msg
      errBox.style.display = 'block'
      input.classList.add('invalid')
    }

    card.onsubmit = async (e) => {
      e.preventDefault()
      if (busy) return
      const pw = input.value
      if (!pw) {
        showErr('请先输入访问口令')
        input.focus()
        return
      }
      busy = true
      submitBtn.disabled = true
      cancelBtn.disabled = true
      submitBtn.textContent = '验证中…'
      errBox.style.display = 'none'
      input.classList.remove('invalid')
      try {
        const s = await login(pw)
        closeWith(s)
      } catch (err) {
        const apiErr = toApiError(err)
        const waitTip = apiErr.status === 429 ? `（${formatRetryWait(apiErr.retryAfter)}）` : ''
        showErr(`${apiErr.message}${waitTip}`)
        input.focus()
        input.select()
      } finally {
        busy = false
        submitBtn.disabled = false
        cancelBtn.disabled = false
        submitBtn.textContent = '验证并进入'
      }
    }

    setTimeout(() => input.focus(), 0)
  }).finally(() => {
    authPromptPromise = null
  })

  return authPromptPromise
}

export async function ensureAuthenticated(): Promise<SessionDTO | null> {
  return promptPasswordLogin()
}

/** 取访问令牌或确认同源 Cookie 会话就绪（并发调用共用同一个请求） */
export async function getToken(force = false): Promise<string> {
  if (!force) {
    if (token) return token
    if (session?.auth_required && session.authenticated) return ''
  }
  if (!tokenPromise || force) {
    tokenPromise = (async () => {
      const raw = await request<SessionDTO>('GET', '/session', { auth: false, silent: true })
      const s = normalizeSession(raw)
      session = s
      if (s.token) {
        token = s.token
        return s.token
      }
      if (s.auth_required && s.authenticated) {
        token = null
        return ''
      }
      if (s.auth_required && !s.authenticated) {
        token = null
        const authed = await ensureAuthenticated()
        if (!authed) throw new ApiError(401, 'unauthorized', '需要输入远程访问口令后才能继续')
        return token ?? ''
      }
      token = null
      return ''
    })().finally(() => { tokenPromise = null })
  }
  return tokenPromise
}

export interface RequestOptions {
  query?: Query
  body?: unknown
  form?: FormData
  /** 出错时不弹 toast（调用方自己处理） */
  silent?: boolean
  auth?: boolean
  signal?: AbortSignal
  timeoutMs?: number
}

function buildQuery(q?: Query): URLSearchParams {
  const p = new URLSearchParams()
  if (q) for (const [k, v] of Object.entries(q)) if (v !== undefined && v !== null && v !== '') p.set(k, String(v))
  return p
}

async function rawFetch(method: string, path: string, opt: RequestOptions, retried = false): Promise<Response> {
  const qs = buildQuery(opt.query).toString()
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (opt.auth !== false) {
    const t = await getToken()
    if (t) headers['X-Bureau-Token'] = t
  }
  let body: BodyInit | undefined
  if (opt.form) body = opt.form
  else if (opt.body !== undefined) { body = JSON.stringify(opt.body); headers['Content-Type'] = 'application/json' }
  const ctrl = new AbortController()
  const tm = setTimeout(() => ctrl.abort(), opt.timeoutMs ?? 30000)
  opt.signal?.addEventListener('abort', () => ctrl.abort(), { once: true })
  try {
    const res = await fetch(`/api${path}${qs ? '?' + qs : ''}`, { method, headers, body, signal: ctrl.signal, credentials: 'same-origin' })
    if (res.status === 401 && opt.auth !== false && !retried) {
      await getToken(true)
      return rawFetch(method, path, opt, true)
    }
    return res
  } finally { clearTimeout(tm) }
}
function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err
  if (err instanceof DOMException && err.name === 'AbortError') return new ApiError(0, 'timeout', '请求超时，后端没有及时响应')
  return new ApiError(0, 'network', STATUS_TEXT[0]!, '确认后端已启动：.venv\\Scripts\\python.exe -m bureau serve')
}

export function reportError(e: ApiError): void {
  const title = e.status === 401 && !session?.auth_required ? '访问令牌已失效，请刷新页面' : e.message
  const label = STATUS_TEXT[e.status]
  notify.error(title, { detail: label && label !== title ? `${label}${e.status ? `（${e.status}）` : ''}` : undefined, hint: e.hint })
}

export async function request<T>(method: string, path: string, opt: RequestOptions = {}): Promise<T> {
  try {
    if (mock) {
      // 和真实网络一样只传 JSON 值：避免把组件里的响应式对象直接塞进 mock 状态
      const body = opt.form ?? (opt.body === undefined ? undefined : JSON.parse(JSON.stringify(opt.body)))
      const res = await mock.handle({ method, path, query: buildQuery(opt.query), body })
      if (res.status >= 400) throw parseError(res.status, res.body)
      return res.body as T
    }
    const res = await rawFetch(method, path, opt)
    const body = await readBody(res)
    if (!res.ok) throw parseError(res.status, body)
    return body as T
  } catch (err) {
    const e = toApiError(err)
    if (!opt.silent) reportError(e)
    throw e
  }
}

/** 下载文件（导出报告）。需要鉴权头，所以不能直接用 <a href>。 */
export async function download(path: string, query?: Query): Promise<{ blob: Blob; filename: string }> {
  try {
    if (mock) {
      const res = await mock.handle({ method: 'GET', path, query: buildQuery(query), body: undefined })
      if (res.status >= 400) throw parseError(res.status, res.body)
      const text = typeof res.body === 'string' ? res.body : JSON.stringify(res.body, null, 2)
      return { blob: new Blob([text], { type: res.contentType ?? 'text/plain;charset=utf-8' }), filename: res.filename ?? 'download.txt' }
    }
    const res = await rawFetch('GET', path, { query, timeoutMs: 60000 })
    if (!res.ok) throw parseError(res.status, await readBody(res))
    const cd = res.headers.get('content-disposition') ?? ''
    const m = /filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i.exec(cd)
    const filename = m ? decodeURIComponent((m[1] ?? m[2] ?? '').trim()) : path.split('/').pop() || 'download'
    return { blob: await res.blob(), filename }
  } catch (err) {
    const e = toApiError(err)
    reportError(e)
    throw e
  }
}

export type ProbeResult = { ok: true; session: SessionDTO } | { ok: false; reachable: boolean; reason: string }

/** 探测后端：用于决定是否切到演示数据；支持远程口令模式按需触发登录。 */
export async function probeBackend(timeoutMs = 3500): Promise<ProbeResult> {
  const ctrl = new AbortController()
  const tm = setTimeout(() => ctrl.abort(), timeoutMs)
  try {
    const res = await fetch('/api/session', {
      headers: { Accept: 'application/json' },
      signal: ctrl.signal,
      credentials: 'same-origin',
    })
    clearTimeout(tm)
    const body = await readBody(res)
    if (res.ok && body && typeof body === 'object') {
      const raw = body as Partial<SessionDTO>
      const hasToken = typeof raw.token === 'string' && raw.token.length > 0
      const isAuthedCookie = raw.auth_required === true && raw.authenticated === true
      const needsLogin = raw.auth_required === true && raw.authenticated !== true

      if (hasToken || isAuthedCookie) {
        const norm = normalizeSession(raw)
        session = norm
        token = hasToken ? norm.token! : null
        return { ok: true, session: norm }
      }

      if (needsLogin) {
        const norm = normalizeSession(raw)
        // 若已在演示模式后台轮询恢复上线，不弹窗打断用户，待其点「刷新」后走正常登录流程
        if (mock) return { ok: true, session: norm }
        const authed = await ensureAuthenticated()
        if (authed) return { ok: true, session: authed }
        return { ok: false, reachable: true, reason: '需要验证远程访问口令后才能连接真实工作台' }
      }
    }
    const code = (body as ApiErrorBody | null)?.error?.code
    if (code === 'backend_unreachable' || res.status === 502 || res.status === 504) {
      return { ok: false, reachable: false, reason: '后端未启动（127.0.0.1:8765 不可达）' }
    }
    if (typeof body === 'string' || body === null) {
      return { ok: false, reachable: false, reason: '/api 没有返回 JSON（后端未托管或代理未生效）' }
    }
    return { ok: false, reachable: true, reason: `后端返回错误：${parseError(res.status, body).message}` }
  } catch {
    return { ok: false, reachable: false, reason: '无法连接后端服务（127.0.0.1:8765）' }
  } finally {
    clearTimeout(tm)
  }
}

/** 构造 SSE 地址（EventSource 不能带自定义头，桌面令牌走 ?token=；远程 Cookie 模式直接连 /api/events） */
export async function eventsUrl(forceToken = false): Promise<string> {
  const t = await getToken(forceToken)
  return t ? `/api/events?token=${encodeURIComponent(t)}` : '/api/events'
}
