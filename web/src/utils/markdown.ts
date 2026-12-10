/**
 * 安全渲染 Markdown（ARCHITECTURE §14）：
 * markdown-it（html:false，原始 HTML 一律当文本）→ DOMPurify 白名单消毒。
 * 链接只允许 http/https，统一 target=_blank + rel="noopener noreferrer"；其它协议的链接只保留文字。
 * 图片默认不渲染外链，仅在传入同源安全解析器且解析为 /api/、data:image/ 或 blob: 时就地渲染为 <figure>。
 */
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'

const HTTP_RE = /^https?:\/\//i
const SAFE_IMG_RE = /^(?:\/api\/|data:image\/|blob:)/i
const SAFE_VIDEO_RE = /^(?:\/api\/|blob:)/i
const VIDEO_EXT_RE = /\.(?:mp4|webm|mov|m4v)(?:[?#]|$)/i

export interface RenderMarkdownOptions {
  resolveImage?: (rawSrc: string) => string | null
}

export function safeUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  const s = raw.trim()
  if (!HTTP_RE.test(s)) return null
  try {
    const u = new URL(s)
    return u.protocol === 'http:' || u.protocol === 'https:' ? u.href : null
  } catch {
    return null
  }
}

const md = new MarkdownIt({ html: false, linkify: true, typographer: false, breaks: true })
md.linkify.set({ fuzzyLink: false, fuzzyEmail: false })
md.validateLink = (url: string) => {
  const s = url.trim()
  return HTTP_RE.test(s) || s.startsWith('#') || s.startsWith('/api/') || !/^[a-z][a-z0-9+.-]*:/i.test(s)
}

md.renderer.rules.image = (tokens, idx, _options, env) => {
  const t = tokens[idx]!
  const altRaw = String(t.content || t.attrGet('alt') || '图片').trim()
  const alt = md.utils.escapeHtml(altRaw || '图片')
  const rawSrc = String(t.attrGet('src') ?? '').trim()
  const resolver = (env as RenderMarkdownOptions | undefined)?.resolveImage
  const [baseRaw, posterRaw] = rawSrc.includes('#poster=') ? rawSrc.split('#poster=', 2) : [rawSrc, '']
  const safeSrc = resolver && baseRaw ? resolver(baseRaw) : null
  if (safeSrc && (VIDEO_EXT_RE.test(baseRaw ?? '') || VIDEO_EXT_RE.test(safeSrc))) {
    if (SAFE_VIDEO_RE.test(safeSrc)) {
      const srcEsc = md.utils.escapeHtml(safeSrc)
      const safePoster = resolver && posterRaw ? resolver(posterRaw) : null
      const posterAttr = safePoster && SAFE_IMG_RE.test(safePoster) ? ` poster="${md.utils.escapeHtml(safePoster)}"` : ''
      return `<figure class="md-fig md-vid"><video controls preload="metadata"${posterAttr} src="${srcEsc}"></video><figcaption>${alt}</figcaption></figure>`
    }
    return `<span class="md-img">[视频：${alt}]</span>`
  }
  if (safeSrc && SAFE_IMG_RE.test(safeSrc)) {
    const srcEsc = md.utils.escapeHtml(safeSrc)
    return `<figure class="md-fig"><img src="${srcEsc}" alt="${alt}" loading="lazy" /><figcaption>${alt}</figcaption></figure>`
  }
  return `<span class="md-img">[图片：${alt}]</span>`
}
const defaultLinkOpen = md.renderer.rules.link_open ?? ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))
md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  const t = tokens[idx]!
  const href = String(t.attrGet('href') ?? '')
  if (HTTP_RE.test(href)) {
    t.attrSet('target', '_blank')
    t.attrSet('rel', 'noopener noreferrer')
  }
  return defaultLinkOpen(tokens, idx, options, env, self)
}
md.renderer.rules.table_open = () => '<div class="md-table"><table>'
md.renderer.rules.table_close = () => '</table></div>'

let hooked = false
function ensureHook(): void {
  if (hooked) return
  hooked = true
  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    const el = node as Element
    if (node.nodeName === 'A') {
      const href = el.getAttribute('href') ?? ''
      if (HTTP_RE.test(href)) {
        el.setAttribute('target', '_blank')
        el.setAttribute('rel', 'noopener noreferrer')
      } else if (!href.startsWith('#')) {
        el.removeAttribute('href')
        el.removeAttribute('target')
        el.setAttribute('class', 'link-blocked')
      }
      return
    }
    if (node.nodeName === 'IMG') {
      const src = el.getAttribute('src') ?? ''
      if (!SAFE_IMG_RE.test(src)) {
        el.removeAttribute('src')
        el.setAttribute('class', 'img-blocked')
      } else {
        el.setAttribute('loading', 'lazy')
      }
      return
    }
    if (node.nodeName === 'VIDEO' || node.nodeName === 'SOURCE') {
      const src = el.getAttribute('src') ?? ''
      if (!SAFE_VIDEO_RE.test(src)) {
        el.removeAttribute('src')
        el.setAttribute('class', 'vid-blocked')
      }
      if (node.nodeName === 'VIDEO') {
        const poster = el.getAttribute('poster') ?? ''
        if (poster && !SAFE_IMG_RE.test(poster)) el.removeAttribute('poster')
        el.setAttribute('controls', '')
        el.setAttribute('preload', 'metadata')
      }
    }
  })
}

const PURIFY_CFG = {
  ALLOWED_TAGS: ['h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'p', 'br', 'hr', 'strong', 'em', 'del', 's', 'code', 'pre',
    'blockquote', 'ul', 'ol', 'li', 'a', 'table', 'thead', 'tbody', 'tr', 'th', 'td', 'span', 'div', 'sup', 'sub',
    'figure', 'figcaption', 'img', 'video', 'source'],
  ALLOWED_ATTR: ['href', 'target', 'rel', 'class', 'start', 'colspan', 'rowspan', 'align', 'src', 'alt', 'loading',
    'controls', 'preload', 'poster'],
  ALLOWED_URI_REGEXP: /^(?:https?:|#|\/api\/|data:image\/|blob:)/i,
  ALLOW_DATA_ATTR: false,
}

export function renderMarkdown(src: string | null | undefined, opt?: RenderMarkdownOptions): string {
  if (!src) return ''
  ensureHook()
  const html = md.render(src, { ...(opt ?? {}) })
  return DOMPurify.sanitize(html, PURIFY_CFG) as unknown as string
}

/** 给 ECharts tooltip 等 innerHTML 场景转义 */
export function escapeHtml(s: unknown): string {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!)
}
