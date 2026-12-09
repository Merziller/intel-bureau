<script setup lang="ts">
/**
 * 1 秒原地开启并对接《禾杨云盘工坊》小弹窗：
 * 不用跳到系统设置页，在资料链接页点一下「开启并测试连接」即完成对接。
 */
import { ref, watch } from 'vue'
import { request } from '@/api/client'
import type { PanWorkbenchStatusDTO } from '@/api/types'
import { notify } from '@/stores/toast'
import Modal from '../ui/Modal.vue'
import Icon from '../Icon.vue'

const props = defineProps<{
  open: boolean
  initialUrl?: string
}>()
const emit = defineEmits<{
  close: []
  connected: [status: PanWorkbenchStatusDTO]
}>()

const baseUrl = ref('http://127.0.0.1:43120')
const accessToken = ref('')
const showTokenRow = ref(false)
const busy = ref(false)
const probeResult = ref<PanWorkbenchStatusDTO | null>(null)

watch(
  () => props.open,
  (v) => {
    if (v) {
      baseUrl.value = props.initialUrl?.trim() || 'http://127.0.0.1:43120'
      accessToken.value = ''
      showTokenRow.value = false
      probeResult.value = null
    }
  },
)

async function enableAndTest(): Promise<void> {
  if (busy.value) return
  const cleanUrl = (baseUrl.value.trim() || 'http://127.0.0.1:43120').replace(/\/+$/, '')
  if (!/^https?:\/\/\S+/i.test(cleanUrl)) {
    notify.warn('地址格式不正确', { detail: '请填写 http:// 或 https:// 开头的本机地址，默认 http://127.0.0.1:43120' })
    return
  }
  busy.value = true
  try {
    const body: Record<string, unknown> = {
      enabled: true,
      base_url: cleanUrl,
      save: true,
    }
    if (accessToken.value.trim()) body.pan_access_token = accessToken.value.trim()
    const res = await request<PanWorkbenchStatusDTO>('POST', '/links/connectors/pan-workbench/test', {
      body,
      silent: true,
    })
    probeResult.value = res
    emit('connected', res)
    if (res.online) {
      notify.ok('已连通《禾杨云盘工坊》', { detail: `${res.base_url}${res.version ? ` · v${res.version}` : ''}` })
      emit('close')
    } else {
      notify.warn('已开启连接器，但暂未连上本机云盘工坊', {
        detail: res.error || res.detail || `请先启动《禾杨云盘工坊》（${cleanUrl}）后再试`,
      })
    }
  } catch (e) {
    const msg = e instanceof Error ? e.message : '连接测试失败'
    probeResult.value = { ok: false, enabled: true, online: false, base_url: cleanUrl, detail: msg }
    notify.warn('对接失败', { detail: msg })
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :open="open" title="对接《禾杨云盘工坊》" code="QUICK CONNECT" :width="500" @close="emit('close')">
    <div class="qc">
      <div class="qc-tip">
        <Icon name="cloud" :size="16" class="qc-ico" />
        <div>
          开启后，可直接在当前页面一键把收集到的网盘链接推送到本机《禾杨云盘工坊》自动测活并转存换链。
        </div>
      </div>

      <label class="field">
        <span class="lbl">《禾杨云盘工坊》本机地址</span>
        <input
          v-model="baseUrl"
          class="input mono"
          type="url"
          placeholder="http://127.0.0.1:43120"
        />
        <span class="help">默认保持 <code>http://127.0.0.1:43120</code> 即可，无需修改。</span>
      </label>

      <div class="tok-toggle">
        <button type="button" class="btn ghost sm" @click="showTokenRow = !showTokenRow">
          <Icon :name="showTokenRow ? 'chevronDown' : 'chevronRight'" :size="12" />
          {{ showTokenRow ? '收起访问令牌（本机默认不需要）' : '高级：填写访问令牌（如工坊开启了密码）' }}
        </button>
        <input
          v-if="showTokenRow"
          v-model="accessToken"
          class="input mono"
          type="password"
          autocomplete="new-password"
          placeholder="留空即可；仅当云盘工坊开启鉴权时填写"
        />
      </div>

      <div v-if="probeResult && !probeResult.online" class="callout warn">
        已开启连接器并记住地址，但当前未检测到云盘工坊运行（{{ probeResult.detail || probeResult.base_url }}）。请先启动桌面《禾杨云盘工坊》再点一次「开启并测试连接」。
      </div>
    </div>

    <template #foot>
      <button type="button" class="btn" :disabled="busy" @click="emit('close')">取消</button>
      <button type="button" class="btn primary" :disabled="busy" @click="enableAndTest">
        <Icon name="pulse" :size="14" :class="{ spin: busy }" />
        {{ busy ? '正在测试连接…' : '开启并测试连接' }}
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.qc { display: flex; flex-direction: column; gap: 14px; }
.qc-tip {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 3px;
  border: 1px solid rgba(34, 228, 255, 0.28);
  background: rgba(34, 228, 255, 0.06);
  color: var(--text-0);
  font-size: 13px;
  line-height: 1.6;
}
.qc-ico { color: var(--cyan); flex: none; margin-top: 2px; }
.tok-toggle { display: flex; flex-direction: column; gap: 8px; align-items: flex-start; }
</style>
