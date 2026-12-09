<script setup lang="ts">
/** 「立即出报」（§4.1）：霓虹描边、悬停扫光；运行中显示能量进度（完成阶段数 / 12），再次点击可取消；右侧附带自定义回溯窗口（72h 补采）触发钮。 */
import { computed, ref } from 'vue'
import { cancelRun, live, progress, runNow, running } from '@/stores/live'
import { STAGE_LABEL } from '@/utils/meta'
import { confirm } from '../ui/confirm'
import ManualRunModal from '../schedules/ManualRunModal.vue'
import Icon from '../Icon.vue'

const busy = ref(false)
const optOpen = ref(false)
const done = computed(() => Math.round(progress.value * 12))
const stageNow = computed(() => live.run?.stages.find((s) => s.status === 'running'))

async function click(): Promise<void> {
  if (busy.value) return
  busy.value = true
  try {
    if (running.value) {
      const ok = await confirm({ title: '取消本次运行', message: '确定要取消正在进行的出报吗？', detail: '已经完成的阶段不会回滚；未投递的通道不会收到报告。', okText: '取消运行', danger: true })
      if (ok) await cancelRun()
    } else {
      await runNow()
    }
  } catch { /* 错误已由 client 弹出 toast */ } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="run-wrap">
    <button class="run" :class="{ on: running, busy }" :disabled="busy" :aria-label="running ? '取消本次运行' : '立即出报'" @click="click">
      <svg class="frame" viewBox="0 0 136 44" aria-hidden="true">
        <polygon points="12.5,0.5 135.5,0.5 135.5,43.5 0.5,43.5 0.5,12.5" fill="none" stroke="currentColor" stroke-width="1" />
        <polyline points="0.5,20 0.5,12.5 12.5,0.5 34,0.5" fill="none" stroke="currentColor" stroke-width="2.4" />
      </svg>
      <span class="sweep fx-loop" aria-hidden="true" />
      <span class="body">
        <Icon :name="running ? 'stop' : 'play'" :size="14" />
        <span v-if="!running" class="lbl">立即出报</span>
        <span v-else class="lbl2">
          <b>{{ stageNow ? STAGE_LABEL[stageNow.name] : '准备' }}中 <i class="num">{{ done }}/12</i></b>
          <small>再次点击取消</small>
        </span>
      </span>
      <span class="energy" aria-hidden="true">
        <i :style="{ transform: `scaleX(${running ? Math.max(0.02, progress) : 0})` }" />
        <em v-for="k in 11" :key="k" :style="{ left: (k / 12) * 100 + '%' }" />
      </span>
    </button>
    <button
      type="button"
      class="run-opt"
      :class="{ on: running }"
      :disabled="busy"
      aria-label="手动补采 / 指定回溯窗口"
      title="手动补采 / 指定回溯窗口（默认 72 小时，不走游标）"
      data-testid="btn-manual-run-options"
      @click="optOpen = true"
    >
      <svg class="frame" viewBox="0 0 64 44" aria-hidden="true">
        <polygon points="0.5,0.5 63.5,0.5 63.5,31.5 51.5,43.5 0.5,43.5" fill="none" stroke="currentColor" stroke-width="1" />
        <polyline points="42,43.5 51.5,43.5 63.5,31.5 63.5,22" fill="none" stroke="currentColor" stroke-width="2.4" />
      </svg>
      <span class="opt-txt">补采</span>
      <Icon name="chevronDown" :size="12" />
    </button>
    <ManualRunModal :open="optOpen" default-preset="72" @close="optOpen = false" />
  </div>
</template>

<style scoped>
.run-wrap {
  display: inline-flex;
  align-items: stretch;
  gap: 2px;
  flex: none;
}
.run {
  position: relative;
  width: 136px;
  height: 44px;
  flex: none;
  color: var(--cyan);
  overflow: hidden;
  clip-path: polygon(12px 0, 100% 0, 100% 100%, 0 100%, 0 12px);
  background: linear-gradient(180deg, rgba(34, 228, 255, 0.16), rgba(34, 228, 255, 0.04));
  transition: transform var(--t-fast);
}
.run:active { transform: translateY(1px); }
.run-opt {
  position: relative;
  width: 64px;
  height: 44px;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  padding-right: 4px;
  color: var(--cyan);
  overflow: hidden;
  clip-path: polygon(0 0, 100% 0, 100% calc(100% - 12px), calc(100% - 12px) 100%, 0 100%);
  background: linear-gradient(180deg, rgba(34, 228, 255, 0.14), rgba(34, 228, 255, 0.04));
  transition: background var(--t-fast), transform var(--t-fast), opacity var(--t-fast);
}
.opt-txt { position: relative; z-index: 1; font-size: 12.5px; font-weight: 600; letter-spacing: 0.5px; color: var(--text-0); }
.run-opt:hover:not(:disabled) { background: linear-gradient(180deg, rgba(34, 228, 255, 0.28), rgba(34, 228, 255, 0.1)); }
.run-opt:active:not(:disabled) { transform: translateY(1px); }
.run-opt:disabled { opacity: 0.45; cursor: not-allowed; }
.run-opt.on { color: var(--amber); background: linear-gradient(180deg, rgba(255, 176, 32, 0.12), rgba(255, 176, 32, 0.03)); }
.run-opt.on .opt-txt { color: var(--amber); }
.frame {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  filter: drop-shadow(0 0 4px currentColor);
  pointer-events: none;
}
.sweep {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: 40%;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.28), transparent);
  transform: translateX(-120%) skewX(-20deg);
  opacity: 0;
}
.run:hover:not(.on) .sweep { opacity: 1; animation: kf-sweep 1.1s var(--ease-out) infinite; }
.body { position: relative; z-index: 1; display: flex; align-items: center; justify-content: center; gap: 6px; height: 100%; padding: 0 8px 4px; }
.lbl { font-size: 14.5px; font-weight: 700; letter-spacing: 2px; color: var(--text-0); text-shadow: 0 0 10px rgba(34, 228, 255, 0.8); }
.lbl2 { display: flex; flex-direction: column; align-items: flex-start; line-height: 1.15; }
.lbl2 b { font-size: 12px; color: var(--text-0); font-weight: 600; white-space: nowrap; }
.lbl2 b i { font-style: normal; color: var(--cyan); margin-left: 2px; }
.lbl2 small { font-size: 10px; color: var(--text-2); }
.energy { position: absolute; left: 10px; right: 10px; bottom: 6px; height: 3px; background: rgba(34, 228, 255, 0.12); }
.energy i { position: absolute; inset: 0; transform-origin: left; background: linear-gradient(90deg, var(--cyan), var(--violet)); box-shadow: 0 0 8px var(--cyan); transition: transform 0.5s var(--ease-out-expo); }
.energy em { position: absolute; top: 0; bottom: 0; width: 1px; background: rgba(3, 6, 15, 0.9); }
.run::before { content: ''; position: absolute; inset: 0; box-shadow: inset 0 0 18px rgba(34, 228, 255, 0.22); pointer-events: none; }
.run.on { color: var(--amber); background: linear-gradient(180deg, rgba(255, 176, 32, 0.14), rgba(255, 176, 32, 0.03)); }
.run.on::before { box-shadow: inset 0 0 18px rgba(255, 176, 32, 0.2); }
.run.on .lbl2 b i { color: var(--amber); }
.run:disabled { cursor: progress; }
</style>
