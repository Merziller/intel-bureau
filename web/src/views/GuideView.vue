<script setup lang="ts">
/** 内置新手教程（/guide）：左侧目录锚点 + 搜索过滤 + 步骤折叠 + 一键直达对应配置页 */
import { computed, ref } from 'vue'
import { GUIDE_SECTIONS, QUICK_START_STEPS, type GuideSection, type GuideTopic } from '@/data/guideContent'
import HudPanel from '@/components/hud/HudPanel.vue'
import Icon from '@/components/Icon.vue'

const query = ref('')
const activeSection = ref(GUIDE_SECTIONS[0]?.id ?? 'quickstart')
const collapsed = ref<Record<string, boolean>>({})
const copiedKey = ref('')

function allTablesOf(t: GuideTopic) {
  return [...(t.table ? [t.table] : []), ...(t.tables ?? [])]
}

function allCalloutsOf(t: GuideTopic) {
  return [...(t.callout ? [t.callout] : []), ...(t.callouts ?? [])]
}

function topicMatches(t: GuideTopic, q: string): boolean {
  if (!q) return true
  const tables = allTablesOf(t)
  const callouts = allCalloutsOf(t)
  const hay = [
    t.title,
    t.shortLabel ?? '',
    t.badge ?? '',
    t.summary,
    ...(t.steps ?? []),
    ...(t.bullets ?? []),
    ...callouts.flatMap((c) => [c.title, c.text]),
    ...tables.flatMap((tb) => [tb.title ?? '', ...tb.headers, ...tb.rows.flat()]),
    ...(t.snippets ? t.snippets.flatMap((s) => [s.title, s.code]) : []),
    ...(t.faqs ? t.faqs.flatMap((f) => [f.q, f.a]) : []),
  ].join(' ').toLowerCase()
  return hay.includes(q)
}

const filteredSections = computed<GuideSection[]>(() => {
  const q = query.value.trim().toLowerCase()
  if (!q) return GUIDE_SECTIONS
  return GUIDE_SECTIONS.map((sec) => {
    const secHit = `${sec.title} ${sec.subtitle} ${sec.code}`.toLowerCase().includes(q)
    const topics = secHit ? sec.topics : sec.topics.filter((t) => topicMatches(t, q))
    return { ...sec, topics }
  }).filter((sec) => sec.topics.length > 0)
})

const totalMatchedTopics = computed(() =>
  filteredSections.value.reduce((sum, s) => sum + s.topics.length, 0))

function isCollapsed(topicId: string): boolean {
  if (query.value.trim()) return false
  return !!collapsed.value[topicId]
}

function toggleTopic(topicId: string): void {
  collapsed.value = { ...collapsed.value, [topicId]: !collapsed.value[topicId] }
}

function expandAll(): void {
  collapsed.value = {}
}

function collapseAll(): void {
  const next: Record<string, boolean> = {}
  for (const s of GUIDE_SECTIONS) {
    for (const t of s.topics) next[t.id] = true
  }
  collapsed.value = next
}

function jumpTo(sectionId: string): void {
  activeSection.value = sectionId
  const sec = GUIDE_SECTIONS.find((s) => s.id === sectionId)
  if (sec) {
    const next = { ...collapsed.value }
    for (const t of sec.topics) next[t.id] = false
    collapsed.value = next
  }
  const el = document.getElementById(`guide-sec-${sectionId}`)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

function jumpToTopic(sectionId: string, topicId: string): void {
  activeSection.value = sectionId
  if (collapsed.value[topicId]) {
    collapsed.value = { ...collapsed.value, [topicId]: false }
  }
  const el = document.getElementById(`guide-topic-${topicId}`)
  if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
}

async function copySnippet(key: string, code: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(code)
    copiedKey.value = key
    setTimeout(() => {
      if (copiedKey.value === key) copiedKey.value = ''
    }, 1800)
  } catch {
    /* 剪贴板不可用时静默降级 */
  }
}
</script>

<template>
  <div class="page guide-page">
    <!-- 顶部英雄引导区 + 5 分钟极速路线图 -->
    <HudPanel lite title="新手使用教程 · 战术操作手册" code="FIELD MANUAL · V2.2" accent="var(--cyan)">
      <template #actions>
        <div class="top-acts">
          <div class="search-box">
            <Icon name="search" :size="14" class="si" />
            <input v-model="query" class="input search-in" type="search" data-testid="guide-search"
              placeholder="搜索教程关键词（如 OneBot Token / 72小时补采 / 飞书 / 钉钉 / SMTP / codex）" />
          </div>
          <button type="button" class="btn sm" data-testid="btn-guide-expand-all" @click="expandAll">全部展开</button>
          <button type="button" class="btn sm ghost" data-testid="btn-guide-collapse-all" @click="collapseAll">全部折叠</button>
        </div>
      </template>

      <div class="hero-intro">
        <p>
          欢迎使用<b>禾杨情报局工作台</b>。本手册严格对照真实表单与后端配置逐项编写，提供<b>五大情报源（微信 / 飞书 / QQ OneBot / 企业微信 / 钉钉）</b>保姆级接入、<b>72 小时手动补采（不走游标）</b>、<b>十大推送通道</b>密钥与 ID 查找、本机独立 CLI 自动探测与排错 FAQ；每节均配备<b>一键直达配置页</b>按钮。
        </p>
        <div class="quick-grid">
          <div v-for="s in QUICK_START_STEPS" :key="s.step" class="qcard">
            <div class="qhead">
              <span class="disp qstep">{{ s.step }}</span>
              <Icon :name="s.icon" :size="15" class="qico" />
            </div>
            <b>{{ s.title }}</b>
            <p>{{ s.desc }}</p>
            <RouterLink :to="s.to" class="btn sm primary qbtn">
              <span>{{ s.action }}</span>
              <Icon name="chevronRight" :size="12" />
            </RouterLink>
          </div>
        </div>
      </div>
    </HudPanel>

    <!-- 主体：左侧粘性目录 TOC + 右侧六大板块内容 -->
    <div class="guide-layout">
      <aside class="toc-col" aria-label="教程目录">
        <HudPanel lite title="手册目录" code="TABLE OF CONTENTS">
          <nav class="toc-list">
            <button v-for="sec in GUIDE_SECTIONS" :key="sec.id" type="button" class="toc-item"
              :class="{ on: activeSection === sec.id, muted: !filteredSections.some((x) => x.id === sec.id) }"
              :data-testid="`toc-${sec.id}`"
              @click="jumpTo(sec.id)">
              <span class="toc-num num">{{ sec.num }}</span>
              <div class="toc-txt">
                <b>{{ sec.title }}</b>
                <span>{{ sec.topics.length }} 节详解</span>
              </div>
              <Icon name="chevronRight" :size="13" class="toc-arr" />
            </button>
          </nav>
          <div class="toc-foot">
            <div class="tf-line">
              <Icon name="info" :size="13" />
              <span>当前匹配 <b class="num">{{ totalMatchedTopics }}</b> 个章节</span>
            </div>
            <div class="tf-shortcuts">
              <RouterLink to="/sources" class="sc-link">情报源</RouterLink>
              <RouterLink to="/schedules" class="sc-link">调度中心</RouterLink>
              <RouterLink to="/channels" class="sc-link">推送通道</RouterLink>
              <RouterLink to="/agents" class="sc-link">智能体</RouterLink>
              <RouterLink to="/system" class="sc-link">系统体检</RouterLink>
            </div>
          </div>
        </HudPanel>
      </aside>

      <main class="sections-col">
        <div v-if="!filteredSections.length" class="empty">
          <span class="code">NO MATCH</span>
          没有找到包含「{{ query }}」的教程段落，请尝试更换关键词（如 <code>OneBot</code>、<code>72 小时</code>、<code>飞书</code>、<code>SMTP</code>、<code>codex</code>）。
        </div>

        <section v-for="sec in filteredSections" :id="`guide-sec-${sec.id}`" :key="sec.id" class="sec-wrap"
          :data-testid="`guide-section-${sec.id}`">
          <HudPanel lite :title="`${sec.num} · ${sec.title}`" :code="sec.code" :accent="sec.accent">
            <template #actions>
              <div class="sec-links">
                <RouterLink v-for="lk in sec.links" :key="lk.to + lk.label" :to="lk.to" class="btn sm" :class="{ primary: lk.primary }">
                  <Icon v-if="lk.icon" :name="lk.icon" :size="13" />
                  <span>{{ lk.label }}</span>
                </RouterLink>
              </div>
            </template>

            <div class="sec-sub">{{ sec.subtitle }}</div>

            <div v-if="sec.topics.length >= 3" class="topic-pills" aria-label="本节快速跳转">
              <button v-for="t in sec.topics" :key="t.id" type="button" class="tpill"
                @click="jumpToTopic(sec.id, t.id)">
                <Icon v-if="t.icon" :name="t.icon" :size="12" />
                <span>{{ t.shortLabel ?? t.title }}</span>
              </button>
            </div>

            <div class="topics">
              <article v-for="t in sec.topics" :id="`guide-topic-${t.id}`" :key="t.id" class="topic" :class="{ folded: isCollapsed(t.id) }">
                <button type="button" class="topic-head" :aria-expanded="!isCollapsed(t.id)" :data-testid="`topic-toggle-${t.id}`"
                  @click="toggleTopic(t.id)">
                  <Icon :name="isCollapsed(t.id) ? 'chevronRight' : 'chevronDown'" :size="15" class="t-arr" />
                  <Icon v-if="t.icon" :name="t.icon" :size="14" class="t-ico" />
                  <h3>{{ t.title }}</h3>
                  <span v-if="t.badge" class="badge cyan">{{ t.badge }}</span>
                </button>

                <div v-show="!isCollapsed(t.id)" class="topic-body">
                  <p class="t-sum">{{ t.summary }}</p>

                  <ol v-if="t.steps?.length" class="t-steps">
                    <li v-for="(st, i) in t.steps" :key="i">
                      <span class="st-idx num">{{ String(i + 1).padStart(2, '0') }}</span>
                      <span class="st-txt">{{ st }}</span>
                    </li>
                  </ol>

                  <ul v-if="t.bullets?.length" class="t-bullets list-reset">
                    <li v-for="(bl, i) in t.bullets" :key="i">
                      <i class="b-dot" />
                      <span class="st-txt">{{ bl }}</span>
                    </li>
                  </ul>

                  <div v-for="(tbl, ti) in allTablesOf(t)" :key="ti" class="tbl-block">
                    <div v-if="tbl.title" class="tbl-title">{{ tbl.title }}</div>
                    <div class="tbl-wrap">
                      <table class="tbl g-tbl">
                        <thead>
                          <tr><th v-for="h in tbl.headers" :key="h">{{ h }}</th></tr>
                        </thead>
                        <tbody>
                          <tr v-for="(row, ri) in tbl.rows" :key="ri">
                            <td v-for="(cell, ci) in row" :key="ci" :class="{ 'cell-key': ci === 0 }">{{ cell }}</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                  </div>

                  <div v-for="(sn, si) in t.snippets ?? []" :key="si" class="snip-box">
                    <div class="snip-head">
                      <span>{{ sn.title }}</span>
                      <button type="button" class="btn sm ghost snip-copy" @click="copySnippet(`${t.id}-${si}`, sn.code)">
                        <Icon :name="copiedKey === `${t.id}-${si}` ? 'check' : 'copy'" :size="12" />
                        <span>{{ copiedKey === `${t.id}-${si}` ? '已复制' : '复制' }}</span>
                      </button>
                    </div>
                    <pre class="snip-code"><code>{{ sn.code }}</code></pre>
                  </div>

                  <div v-for="(co, ci) in allCalloutsOf(t)" :key="ci" class="callout" :class="co.kind === 'warn' ? 'warn' : co.kind === 'ok' ? 'ok' : ''">
                    <b>{{ co.title }}：</b>{{ co.text }}
                  </div>

                  <div v-if="t.faqs?.length" class="faq-list">
                    <div v-for="(fq, fi) in t.faqs" :key="fi" class="faq-item">
                      <div class="fq-q">
                        <span class="badge amber num">Q{{ String(fi + 1).padStart(2, '0') }}</span>
                        <b>{{ fq.q }}</b>
                      </div>
                      <p class="fq-a">{{ fq.a }}</p>
                      <RouterLink v-if="fq.to" :to="fq.to" class="fq-go">
                        <span>{{ fq.toLabel ?? '前往处理' }}</span>
                        <Icon name="chevronRight" :size="12" />
                      </RouterLink>
                    </div>
                  </div>

                  <div v-if="t.links?.length" class="t-links">
                    <RouterLink v-for="lk in t.links" :key="lk.to + lk.label" :to="lk.to" class="btn sm" :class="{ primary: lk.primary }">
                      <Icon v-if="lk.icon" :name="lk.icon" :size="13" />
                      <span>{{ lk.label }}</span>
                    </RouterLink>
                  </div>
                </div>
              </article>
            </div>
          </HudPanel>
        </section>
      </main>
    </div>
  </div>
</template>

<style scoped>
.guide-page { gap: 18px; }
.top-acts { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.search-box { position: relative; display: flex; align-items: center; }
.search-box .si { position: absolute; left: 10px; color: var(--text-2); pointer-events: none; }
.search-in { width: 380px; height: 28px; padding-left: 30px; font-size: 12.5px; }

.hero-intro { display: flex; flex-direction: column; gap: 14px; padding-top: 2px; }
.hero-intro > p { margin: 0; font-size: 13px; color: var(--text-1); line-height: 1.75; }
.hero-intro b { color: var(--text-0); }

.quick-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.qcard {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: linear-gradient(180deg, rgba(10, 24, 52, 0.72), rgba(4, 10, 24, 0.72));
}
.qhead { display: flex; align-items: center; justify-content: space-between; }
.qstep { font-size: 10px; letter-spacing: 2px; color: var(--cyan); }
.qico { color: var(--cyan); opacity: 0.85; }
.qcard b { font-size: 13.5px; color: var(--text-0); }
.qcard p { margin: 0; font-size: 12px; color: var(--text-2); line-height: 1.6; flex: 1; }
.qbtn { align-self: flex-start; text-decoration: none; }

.guide-layout { display: grid; grid-template-columns: 270px minmax(0, 1fr); gap: 18px; align-items: start; }
.toc-col { position: sticky; top: 14px; }
.toc-list { display: flex; flex-direction: column; gap: 6px; padding-top: 2px; }
.toc-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 10px;
  text-align: left;
  border: 1px solid transparent;
  border-radius: 3px;
  background: rgba(4, 11, 26, 0.45);
  color: var(--text-1);
  cursor: pointer;
  transition: border-color var(--t-fast), background var(--t-fast), color var(--t-fast);
}
.toc-item:hover { border-color: var(--line-strong); color: var(--text-0); background: rgba(34, 228, 255, 0.06); }
.toc-item.on { border-color: var(--cyan); background: rgba(34, 228, 255, 0.1); color: var(--text-0); }
.toc-item.muted { opacity: 0.38; }
.toc-num { font-size: 12px; font-weight: 600; color: var(--cyan); width: 22px; flex: none; }
.toc-txt { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.toc-txt b { font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.toc-txt span { font-size: 11px; color: var(--text-2); }
.toc-arr { color: var(--text-2); flex: none; }
.toc-item.on .toc-arr { color: var(--cyan); }

.toc-foot {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.tf-line { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--text-2); }
.tf-line :deep(svg) { color: var(--cyan); }
.tf-line b { color: var(--cyan); }
.tf-shortcuts { display: flex; flex-wrap: wrap; gap: 6px; }
.sc-link {
  font-size: 11.5px;
  color: var(--text-1);
  padding: 3px 8px;
  border: 1px solid var(--line);
  border-radius: 2px;
  text-decoration: none;
  background: rgba(3, 8, 20, 0.55);
}
.sc-link:hover { border-color: var(--cyan); color: var(--cyan); text-decoration: none; }

.sections-col { display: flex; flex-direction: column; gap: 18px; min-width: 0; }
.sec-wrap { scroll-margin-top: 16px; }
.sec-links { display: flex; gap: 6px; flex-wrap: wrap; }
.sec-links a { text-decoration: none; }
.sec-sub { font-size: 12.5px; color: var(--text-2); margin-bottom: 10px; }

.topic-pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
.tpill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  font-size: 12px;
  color: var(--text-1);
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 12, 28, 0.65);
  cursor: pointer;
  transition: border-color var(--t-fast), color var(--t-fast), background var(--t-fast);
}
.tpill :deep(svg) { color: var(--cyan); opacity: 0.85; }
.tpill:hover { border-color: var(--cyan); color: var(--text-0); background: rgba(34, 228, 255, 0.1); }

.topics { display: flex; flex-direction: column; gap: 10px; }
.topic {
  scroll-margin-top: 16px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 11, 26, 0.55);
  overflow: hidden;
}
.topic-head {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 14px;
  text-align: left;
  cursor: pointer;
  background: rgba(8, 20, 44, 0.55);
  color: var(--text-0);
}
.topic-head:hover { background: rgba(34, 228, 255, 0.08); }
.t-arr { color: var(--cyan); flex: none; }
.t-ico { color: var(--cyan); opacity: 0.85; flex: none; }
.topic-head h3 { margin: 0; font-size: 14px; font-weight: 600; flex: 1; }
.topic-body {
  padding: 12px 16px 14px;
  border-top: 1px solid rgba(80, 200, 255, 0.1);
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.t-sum { margin: 0; font-size: 13px; color: var(--text-1); line-height: 1.75; }

.t-steps {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.t-steps li {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  font-size: 13px;
  color: var(--text-1);
  line-height: 1.7;
  padding: 8px 11px;
  border-radius: 3px;
  background: rgba(3, 8, 20, 0.5);
  border-left: 2px solid rgba(34, 228, 255, 0.4);
}
.st-idx { font-size: 11.5px; color: var(--cyan); font-weight: 700; flex: none; padding-top: 2px; }
.st-txt { white-space: pre-line; min-width: 0; flex: 1; }

.t-bullets { display: flex; flex-direction: column; gap: 7px; }
.t-bullets li { display: flex; align-items: flex-start; gap: 9px; font-size: 13px; color: var(--text-1); line-height: 1.7; }
.b-dot { width: 5px; height: 5px; border-radius: 50%; background: var(--cyan); box-shadow: 0 0 6px var(--cyan); margin-top: 9px; flex: none; }

.tbl-block { display: flex; flex-direction: column; gap: 6px; }
.tbl-title { font-size: 12.5px; font-weight: 600; color: var(--text-0); padding-left: 2px; }
.tbl-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 3px; }
.g-tbl { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.g-tbl th { text-align: left; background: rgba(10, 24, 52, 0.8); color: var(--cyan); padding: 8px 10px; font-weight: 600; border-bottom: 1px solid var(--line); }
.g-tbl td { padding: 8px 10px; border-bottom: 1px solid rgba(80, 200, 255, 0.08); color: var(--text-1); line-height: 1.65; vertical-align: top; }
.g-tbl tr:last-child td { border-bottom: none; }
.cell-key { color: var(--text-0) !important; font-weight: 600; min-width: 140px; max-width: 240px; word-break: break-word; }

.snip-box {
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(3, 8, 20, 0.78);
  overflow: hidden;
}
.snip-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 10px;
  border-bottom: 1px solid rgba(80, 200, 255, 0.12);
  background: rgba(10, 24, 52, 0.6);
  font-size: 12px;
  color: var(--text-1);
}
.snip-copy { height: 24px; padding: 0 8px; font-size: 11.5px; }
.snip-code {
  margin: 0;
  padding: 10px 12px;
  overflow-x: auto;
  font-family: var(--font-num);
  font-size: 12px;
  line-height: 1.6;
  color: var(--cyan);
}

.callout.ok { border-color: rgba(43, 255, 154, 0.35); background: rgba(43, 255, 154, 0.06); color: var(--text-1); }
.callout.ok b { color: var(--green); }

.faq-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.faq-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 11px 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(3, 8, 20, 0.62);
}
.fq-q { display: flex; align-items: flex-start; gap: 7px; font-size: 13px; color: var(--text-0); line-height: 1.5; }
.fq-a { margin: 0; font-size: 12.5px; color: var(--text-1); line-height: 1.65; flex: 1; }
.fq-go {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 12px;
  color: var(--cyan);
  text-decoration: none;
}
.fq-go:hover { text-decoration: underline; }

.t-links { display: flex; gap: 8px; flex-wrap: wrap; padding-top: 2px; }
.t-links a { text-decoration: none; }

@media (max-width: 1200px) {
  .quick-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .guide-layout { grid-template-columns: minmax(0, 1fr); }
  .toc-col { position: static; }
  .faq-list { grid-template-columns: minmax(0, 1fr); }
}
</style>
