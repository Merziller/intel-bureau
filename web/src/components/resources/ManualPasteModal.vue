<script setup lang="ts">
/**
 * 手动贴正文一键挖链弹窗：
 * 粘贴任意公众号文章、网页或群聊长文本 → POST /api/links/manual-paste
 * 实时展示挖出的网盘 + 提取码 + 口令 + GitHub + 精品站，支持一键复制与刷新金库。
 */
import { computed, ref, watch } from 'vue'
import { request } from '@/api/client'
import type { ManualPasteResultDTO, VaultLinkDTO } from '@/api/types'
import { notify } from '@/stores/toast'
import { copyText } from '@/utils/clipboard'
import { safeUrl } from '@/utils/markdown'
import Modal from '../ui/Modal.vue'
import CopyButton from '../ui/CopyButton.vue'
import Icon from '../Icon.vue'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ close: []; extracted: [count: number] }>()

const text = ref('')
const sourceTitle = ref('')
const sourceUrl = ref('')
const busy = ref(false)
const results = ref<VaultLinkDTO[]>([])
const hasSubmitted = ref(false)

const KIND_LABELS: Record<string, string> = {
  netdisk: '网盘资源',
  github: 'GitHub 仓库',
  x: 'X / 推文',
  wechat_article: '公众号文章',
  pan_search: '搜盘导航',
  tool_site: '工具站点',
  tech_site: '技术站点',
  tg_channel: 'TG 频道',
  doc: '在线文档',
  video: '视频',
  web: '网页',
  manual_lead: '疑似线索',
}

const PROVIDER_LABELS: Record<string, string> = {
  quark: '夸克网盘',
  baidu: '百度网盘',
  uc: 'UC 网盘',
  xunlei: '迅雷云盘',
  aliyun: '阿里云盘',
  alipan: '阿里云盘',
  caiyun: '移动云盘',
  google_drive: 'Google Drive',
  '123pan': '123 云盘',
  lanzou: '蓝奏云',
  tianyi: '天翼云盘',
  '115': '115 网盘',
  guangya: '光鸭云盘',
  wukong: '悟空网盘',
  pikpak: 'PikPak',
  other_netdisk: '其他网盘',
}

watch(
  () => props.open,
  (v) => {
    if (v) {
      hasSubmitted.value = false
    }
  },
)

const copyAllSummary = computed(() =>
  results.value
    .map((item) => {
      const code = item.passcode ? ` 提取码：${item.passcode}` : ''
      const tok = item.share_token ? ` 口令：${item.share_token}` : ''
      return `${item.title || item.norm_url}\n${item.norm_url}${code}${tok}`
    })
    .join('\n\n'),
)

async function extractNow(): Promise<void> {
  if (busy.value) return
  if (!text.value.trim()) {
    notify.warn('请先粘贴文章正文或聊天记录')
    return
  }
  busy.value = true
  try {
    const res = await request<ManualPasteResultDTO>('POST', '/links/manual-paste', {
      body: {
        text: text.value,
        source_title: sourceTitle.value.trim() || undefined,
        source_url: sourceUrl.value.trim() || undefined,
      },
    })
    results.value = res.extracted ?? []
    hasSubmitted.value = true
    if (res.count > 0) {
      notify.ok(`成功挖出 ${res.count} 条链接并写入资源金库`)
      emit('extracted', res.count)
    } else {
      notify.info('未在粘贴文本中识别到有效资源链接')
    }
  } catch {
    /* toast */
  } finally {
    busy.value = false
  }
}

async function copyAll(): Promise<void> {
  if (!copyAllSummary.value) return
  const ok = await copyText(copyAllSummary.value)
  if (ok) notify.ok(`已复制全部 ${results.value.length} 条链接与提取码`)
  else notify.warn('复制失败，请手动选中复制')
}

function resetForm(): void {
  text.value = ''
  sourceTitle.value = ''
  sourceUrl.value = ''
  results.value = []
  hasSubmitted.value = false
}
</script>

<template>
  <Modal :open="open" title="手动贴正文一键挖链" code="MANUAL EXTRACT" :width="720" @close="emit('close')">
    <div class="mp">
      <div class="mp-tip">
        <Icon name="info" :size="15" class="t-ico" />
        <span>
          遇到微信验证、外链反爬或群友长段转发时，直接粘贴网页/公众号正文文本即可。系统自动识别 14 大网盘、提取码、分享口令、GitHub 与精品站并入库，不消耗模型额度。
        </span>
      </div>

      <div class="grid-2">
        <label class="field">
          <span class="lbl">来源标题（可选）</span>
          <input v-model="sourceTitle" class="input" placeholder="例如：某技术专栏工作流分享" />
        </label>
        <label class="field">
          <span class="lbl">原文链接（可选）</span>
          <input v-model="sourceUrl" class="input mono" placeholder="https://mp.weixin.qq.com/s/..." />
        </label>
      </div>

      <label class="field">
        <span class="lbl">粘贴正文内容 <span class="req">*</span></span>
        <textarea
          v-model="text"
          class="textarea mono"
          rows="7"
          placeholder="把公众号正文、网页文字、评论区口令或长聊天记录整段粘贴到这里……"
        />
      </label>

      <div class="mp-acts">
        <button type="button" class="btn ghost sm" :disabled="busy || (!text && !results.length)" @click="resetForm">清空重填</button>
        <span class="spacer" />
        <button type="button" class="btn primary" :disabled="busy || !text.trim()" @click="extractNow">
          <Icon name="search" :size="14" />
          {{ busy ? '正在深度抽链…' : '立即挖链并入库' }}
        </button>
      </div>

      <div v-if="hasSubmitted" class="res-box">
        <div class="res-head">
          <span class="res-title">识别结果 <b class="num">{{ results.length }}</b> 条</span>
          <span class="spacer" />
          <button v-if="results.length" type="button" class="btn sm" @click="copyAll">
            <Icon name="copy" :size="13" />复制全部链接与提取码
          </button>
        </div>
        <div v-if="!results.length" class="empty sm-empty">
          暂未发现标准网盘链接、分享口令或开源仓库地址。可检查文本是否包含完整域名或口令片段。
        </div>
        <div v-else class="res-list">
          <div v-for="item in results" :key="item.id || item.norm_url" class="res-row">
            <div class="r-top">
              <span class="badge cyan">{{ KIND_LABELS[item.kind] ?? item.kind }}</span>
              <span v-if="item.provider" class="badge green">{{ PROVIDER_LABELS[item.provider] ?? item.provider }}</span>
              <a
                v-if="safeUrl(item.norm_url)"
                :href="safeUrl(item.norm_url)!"
                target="_blank"
                rel="noopener noreferrer"
                class="r-ttl"
              >{{ item.title || item.norm_url }}</a>
              <span v-else class="r-ttl">{{ item.title || item.norm_url }}</span>
            </div>
            <div class="r-url num">{{ item.norm_url }}</div>
            <div class="r-ops">
              <span v-if="item.passcode" class="code-pill">
                提取码 <b class="num">{{ item.passcode }}</b>
                <CopyButton :text="item.passcode" what="提取码" />
              </span>
              <span v-if="item.share_token" class="code-pill">
                口令 <b class="num">{{ item.share_token }}</b>
                <CopyButton :text="item.share_token" what="口令" />
              </span>
              <CopyButton :text="item.norm_url" label="复制链接" what="链接" />
            </div>
          </div>
        </div>
      </div>
    </div>

    <template #foot>
      <button type="button" class="btn" @click="emit('close')">关闭</button>
      <button v-if="results.length" type="button" class="btn primary" @click="emit('extracted', results.length); emit('close')">
        <Icon name="refresh" :size="14" />刷新金库并关闭
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.mp { display: flex; flex-direction: column; gap: 14px; }
.mp-tip {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 12px;
  border-left: 2px solid var(--cyan);
  background: rgba(34, 228, 255, 0.06);
  color: var(--text-1);
  font-size: 12.5px;
  line-height: 1.6;
}
.t-ico { color: var(--cyan); flex: none; margin-top: 2px; }
.mp-acts { display: flex; align-items: center; gap: 10px; }
.spacer { flex: 1; }
.res-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 3px;
  background: rgba(4, 10, 24, 0.72);
}
.res-head { display: flex; align-items: center; gap: 10px; }
.res-title { font-size: 13px; color: var(--text-0); font-weight: 600; }
.res-title b { color: var(--cyan); margin: 0 2px; }
.sm-empty { padding: 14px 8px; }
.res-list { display: flex; flex-direction: column; gap: 8px; max-height: 240px; overflow-y: auto; }
.res-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 9px 10px;
  border: 1px solid rgba(80, 200, 255, 0.16);
  border-radius: 3px;
  background: rgba(10, 22, 46, 0.55);
}
.r-top { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.r-ttl { font-size: 13px; font-weight: 600; color: var(--text-0); }
.r-url { font-size: 11.5px; color: var(--text-1); word-break: break-all; }
.r-ops { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 2px; }
.code-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 8px;
  border: 1px dashed rgba(34, 228, 255, 0.42);
  border-radius: 3px;
  background: rgba(34, 228, 255, 0.06);
  font-size: 12px;
  color: var(--text-1);
}
.code-pill b { color: var(--cyan); font-size: 13px; }
</style>
